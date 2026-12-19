"""Offline receipt recovery: cancellation/rejection never replaces live account."""

import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import httpx
import test_provider_sponsored_route_1340 as sponsored_fixture
from fastapi import FastAPI
from siwc_fixture import Fixture

from sigma import (
    ai_store,
    chatgpt_auth,
    cloud_auth,
    cloud_personal,
    cloud_workspaces,
    login_sessions,
    personal_staged_auth,
    provider_api_key,
    provider_key_draft,
)
from sigma.personal_staged_router import router
from sigma.projects import ProjectError
from sigma.provider_inventory import opaque_connection_id
from sigma.provider_lifecycle import BrowserAuthority
from sigma.provider_openai_authority import credential_fence
from sigma.provider_settings import ProviderSettings


class PersonalStagedRecovery(unittest.TestCase):
    def test_exact_receipt_only_publishes_prepared_grant(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "credentials.json"
            store = ProviderSettings(Path(root) / "settings.sqlite3", explicit_only=True)
            owner, generation = "owner", "generation"
            initial = store.initialize(owner)
            state = ai_store._blank_credentials()
            old = {"subject": "old", "access_token": "old-synthetic"}
            new = {"subject": "new", "access_token": "new-synthetic"}
            state["accounts"]["old"] = old
            state["active"] = "old"

            def prepare(operation):
                state["prepared_personal_selection"] = {
                    "owner": owner,
                    "generation": generation,
                    "operation_id": operation,
                    "binding": "binding",
                    "store_identity": store.identity(),
                    "connection_id": "new-connection",
                    "account_id": "new",
                    "account": new,
                }
                ai_store.write(path, state)

            prepare(str(uuid4()))
            personal_staged_auth.recover_selection(path, state, store)
            self.assertEqual(state["active"], "old")
            self.assertEqual(state["accounts"], {"old": old})
            operation = str(uuid4())
            prepare(operation)
            rejected = store.mutate(
                owner,
                generation,
                operation,
                action="select",
                expected_revision="stale",
                connection_id="new-connection",
                verified_connections={"new-connection": "chatgpt"},
                staged_binding="binding",
            )
            self.assertEqual(rejected["status"], "rejected")
            personal_staged_auth.recover_selection(path, state, store)
            self.assertEqual(state["active"], "old")
            operation = str(uuid4())
            prepare(operation)
            applied = store.mutate(
                owner,
                generation,
                operation,
                action="select",
                expected_revision=initial.revision,
                connection_id="new-connection",
                verified_connections={"new-connection": "chatgpt"},
                staged_binding="binding",
            )
            self.assertEqual(applied["status"], "applied")
            personal_staged_auth.recover_selection(path, state, store)
            self.assertEqual(state["active"], "new")
            self.assertEqual(state["accounts"], {"old": old, "new": new})
            self.assertNotIn("prepared_personal_selection", ai_store.read(path))


class PersonalCallbackDiagnostics(unittest.IsolatedAsyncioTestCase):
    async def request(self, attempt, query, *, method="GET", origin=""):
        reader = asyncio.StreamReader(limit=chatgpt_auth.CALLBACK_HEADER_LIMIT)
        reader.feed_data(
            (
                f"{method} /auth/callback?{query} HTTP/1.1\r\nHost: 127.0.0.1:12345\r\n{origin}\r\n"
            ).encode("latin-1")
        )
        reader.feed_eof()
        writer = Mock()
        writer.drain = AsyncMock()
        await chatgpt_auth.callback(attempt, reader, writer)
        return writer.write.call_args.args[0]

    async def test_browser_headers_do_not_block_authenticated_callback(self):
        attempt = chatgpt_auth.Attempt(redirect_uri="http://127.0.0.1:12345/auth/callback")
        headers = (
            "Cookie: " + "x" * 10000 + "\r\nAccept: text/html\r\n"
            "Accept: application/xhtml+xml\r\nX-Unused: caf\xe9\r\n"
        )
        with patch.object(chatgpt_auth, "http", new=AsyncMock()) as provider:
            response = await self.request(
                attempt, f"state={attempt.state}&error=access_denied", origin=headers
            )
        provider.assert_not_awaited()
        self.assertTrue(attempt.consumed)
        self.assertEqual(attempt.status, "declined")
        self.assertIn(b"ChatGPT declined the authorization", response)

    async def test_duplicate_trusted_or_oversize_headers_do_not_consume_state(self):
        attempt = chatgpt_auth.Attempt(redirect_uri="http://127.0.0.1:12345/auth/callback")
        query = f"state={attempt.state}&code=private-code"
        with patch.object(chatgpt_auth, "http", new=AsyncMock()) as provider:
            for headers in (
                "Host: 127.0.0.1:12345\r\n",
                "Origin: https://auth.openai.com\r\nOrigin: https://untrusted.invalid\r\n",
                "Cookie: " + "x" * chatgpt_auth.CALLBACK_HEADER_LIMIT + "\r\n",
            ):
                response = await self.request(attempt, query, origin=headers)
                self.assertIn(b"400 Bad Request", response)
                self.assertNotIn(b"private-code", response)
                self.assertFalse(attempt.consumed)
                self.assertEqual(attempt.status, "connecting")
        provider.assert_not_awaited()

    async def test_untrusted_callback_does_not_claim_success_or_cancel(self):
        attempt = chatgpt_auth.Attempt(redirect_uri="http://127.0.0.1:12345/auth/callback")
        with patch.object(chatgpt_auth, "http", new=AsyncMock()) as provider:
            response = await self.request(attempt, "state=wrong&code=private-code")
        provider.assert_not_awaited()
        self.assertIn(b"400 Bad Request", response)
        self.assertIn(b"sign-in did not complete", response)
        self.assertIn(b"could not verify the callback state", response)
        self.assertNotIn(b"private-code", response)
        self.assertEqual(attempt.status, "connecting")
        self.assertFalse(attempt.consumed)

    async def test_untrusted_transport_rejection_has_safe_diagnostic(self):
        attempt = chatgpt_auth.Attempt(redirect_uri="http://127.0.0.1:12345/auth/callback")
        query = f"state={attempt.state}&code=private-code"
        with patch.object(chatgpt_auth, "http", new=AsyncMock()) as provider:
            response = await self.request(attempt, query, method="POST")
            self.assertIn(b"unexpected callback HTTP method", response)
            response = await self.request(
                attempt, query, origin="Origin: https://untrusted.invalid\r\n"
            )
            self.assertIn(b"rejected the callback's browser origin", response)
        provider.assert_not_awaited()
        self.assertNotIn(b"private-code", response)
        self.assertNotIn(attempt.state.encode(), response)
        self.assertEqual(attempt.status, "connecting")
        self.assertFalse(attempt.consumed)

    async def test_authenticated_malformed_callback_finishes_without_exchange(self):
        attempt = chatgpt_auth.Attempt(redirect_uri="http://127.0.0.1:12345/auth/callback")
        with patch.object(chatgpt_auth, "http", new=AsyncMock()) as provider:
            response = await self.request(
                attempt, f"state={attempt.state}&code=private-code&code=duplicate"
            )
        provider.assert_not_awaited()
        self.assertIn(b"400 Bad Request", response)
        self.assertNotIn(b"private-code", response)
        self.assertEqual(attempt.status, "failed")
        self.assertEqual(attempt.diagnostic_code, "callback_invalid")
        self.assertTrue(attempt.consumed)
        self.assertIsNone(attempt.staged_record)

    async def test_authenticated_policy_denial_finishes_without_exchange(self):
        attempt = chatgpt_auth.Attempt(redirect_uri="http://127.0.0.1:12345/auth/callback")
        with patch.object(chatgpt_auth, "http", new=AsyncMock()) as provider:
            response = await self.request(
                attempt,
                f"state={attempt.state}&error=3p_delegated_access_policy_denied",
            )
        provider.assert_not_awaited()
        self.assertIn(b"400 Bad Request", response)
        self.assertNotIn(b"3p_delegated_access_policy_denied", response)
        self.assertEqual(attempt.status, "declined")
        self.assertEqual(attempt.diagnostic_code, "organization_policy_denied")
        self.assertIn(b"Your organization does not allow", response)
        self.assertIsNone(attempt.staged_record)


class PersonalStagedHTTP(unittest.IsolatedAsyncioTestCase):
    async def test_callback_cancel_and_receipt_commit(self):
        fixture = sponsored_fixture.SponsoredRouteTests()
        actual_principal = cloud_auth.current_principal
        await fixture.asyncSetUp()
        self.addCleanup(fixture.doCleanups)
        cfg = cloud_auth.config()
        assert cfg.database is not None
        root = cfg.database.parent / "provider-registration"
        root.mkdir(mode=0o700)
        store = ProviderSettings(root / "provider-settings.sqlite3", explicit_only=True)
        store._path.chmod(0o600)
        initial = store.initialize(fixture.owner)
        fixture.registration.store = store
        workspace = cloud_workspaces.current()
        assert workspace is not None
        app = FastAPI()
        from sigma.api import app as original_app

        app.exception_handlers.update(original_app.exception_handlers)
        app.include_router(router)
        app.state.provider_registration_enabled = True
        app.state.provider_registration = fixture.registration
        app.middleware("http")(cloud_auth.middleware)
        oauth = Fixture()

        async def provider_http(method, url, data=None):
            async with httpx.AsyncClient(transport=httpx.MockTransport(oauth.handler)) as client:
                response = await client.request(method, url, data=data)
                return response.status_code, response.json()

        async def complete(client, *, expire_during_exchange=False, during_exchange=None):
            start = await client.post("/api/ai/personal/stage/start", json={})
            self.assertEqual(start.status_code, 200, start.text)
            attempt_id = start.json()["attempt_id"]
            attempt = chatgpt_auth._attempts[attempt_id]
            with self.assertRaises(ProjectError):
                chatgpt_auth.authorization_url(attempt_id)
            with self.assertRaises(ProjectError):
                chatgpt_auth.cancel(attempt_id)
            opened = await client.get(start.json()["authorization_url"])
            self.assertEqual(opened.status_code, 307, opened.text)
            callback_url = urlsplit(oauth.authorize(opened.headers["location"]))
            self.assertIn("code", parse_qs(callback_url.query))
            reader = asyncio.StreamReader()
            reader.feed_data(
                (
                    f"GET {callback_url.path}?{callback_url.query} HTTP/1.1\r\n"
                    f"Host: {callback_url.netloc}\r\n\r\n"
                ).encode("ascii")
            )
            reader.feed_eof()
            writer = Mock()
            writer.drain = AsyncMock()

            async def expire_after_validation(*args, **kwargs):
                record = await original_validate(*args, **kwargs)
                attempt.expires = 0
                return record

            original_validate = chatgpt_auth.validate_tokens
            if expire_during_exchange:
                with patch.object(
                    chatgpt_auth, "validate_tokens", side_effect=expire_after_validation
                ):
                    await asyncio.create_task(chatgpt_auth.callback(attempt, reader, writer))
                self.assertEqual(attempt.status, "cancelled")
                self.assertIsNone(attempt.staged_record)
                return attempt_id

            async def interleave_after_validation(*args, **kwargs):
                record = await original_validate(*args, **kwargs)
                assert during_exchange is not None
                await during_exchange()
                return record

            if during_exchange is None:
                await asyncio.create_task(chatgpt_auth.callback(attempt, reader, writer))
            else:
                with patch.object(
                    chatgpt_auth, "validate_tokens", side_effect=interleave_after_validation
                ):
                    await asyncio.create_task(chatgpt_auth.callback(attempt, reader, writer))
            self.assertIn(b"200 OK", writer.write.call_args.args[0])
            self.assertIn(b"ChatGPT sign-in verified", writer.write.call_args.args[0])
            status = await client.post(
                "/api/ai/personal/stage/status", json={"attempt_id": attempt_id}
            )
            self.assertEqual(status.status_code, 200, status.text)
            self.assertEqual(status.json()["status"], "account_selection")
            self.assertEqual(status.json()["pending_id"], attempt_id)
            timer = attempt.timer
            assert timer is not None
            self.assertFalse(timer.cancelled())
            return attempt_id

        server = Mock()
        socket = Mock()
        socket.getsockname.return_value = ("127.0.0.1", 12345)
        server.sockets = [socket]
        with (
            patch.object(cloud_auth, "current_principal", actual_principal),
            patch.object(cloud_workspaces, "workspace_for_subject", return_value=workspace),
            patch.object(chatgpt_auth, "http", side_effect=provider_http),
            patch.object(chatgpt_auth.asyncio, "start_server", new=AsyncMock(return_value=server)),
            patch.dict(chatgpt_auth._attempts, {}, clear=True),
            patch.dict(chatgpt_auth._urls, {}, clear=True),
        ):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://localhost:9999",
                cookies={"sigma_session": fixture.raw},
                headers={"Origin": "http://localhost:9999"},
            ) as client:
                token = cloud_auth._CURRENT_PRINCIPAL.set(fixture.principal)
                try:
                    async with ai_store.transaction() as state:
                        state["active"] = "old"
                        state["accounts"]["old"] = {
                            "client_id": "old-client",
                            "subject": "old",
                            "access_token": "old-access",
                            "refresh_token": "old-refresh",
                        }
                    credential_path = ai_store.directory() / "credentials.json"
                    before = credential_path.read_bytes()
                    await complete(client, expire_during_exchange=True)
                    self.assertEqual(credential_path.read_bytes(), before)
                    pending = await complete(client)
                    self.assertEqual(credential_path.read_bytes(), before)
                    cancelled = await client.post(
                        "/api/ai/personal/stage/cancel", json={"pending_id": pending}
                    )
                    self.assertEqual(cancelled.status_code, 200, cancelled.text)
                    self.assertIsNone(chatgpt_auth._attempts[pending].staged_record)
                    self.assertEqual(credential_path.read_bytes(), before)
                    pending = await complete(client)
                    other_session = uuid4().hex
                    with cloud_auth._db(cfg) as db:
                        login_sessions.issue(
                            db,
                            other_session,
                            fixture.owner,
                            fixture.email,
                            cloud_auth._now(),
                            persistent=True,
                        )
                    client.cookies.set("sigma_session", other_session)
                    foreign = await client.post(
                        "/api/ai/personal/stage/status", json={"attempt_id": pending}
                    )
                    self.assertGreaterEqual(foreign.status_code, 400)
                    client.cookies.set("sigma_session", fixture.raw)
                    self.assertEqual(credential_path.read_bytes(), before)
                    attempt = chatgpt_auth._attempts[pending]
                    attempt.expires = 0
                    expired = await client.post(
                        "/api/ai/personal/stage/status", json={"attempt_id": pending}
                    )
                    self.assertGreaterEqual(expired.status_code, 400)
                    self.assertIsNone(attempt.staged_record)
                    cancelled = await client.post(
                        "/api/ai/personal/stage/cancel", json={"pending_id": pending}
                    )
                    self.assertEqual(cancelled.status_code, 200, cancelled.text)
                    self.assertEqual(credential_path.read_bytes(), before)
                    pending = await complete(client)
                    selection = {
                        "pending_id": pending,
                        "operation_id": str(uuid4()),
                        "expected_revision": "stale",
                    }
                    rejected = await client.post(
                        "/api/ai/personal/stage/commit-selection", json=selection
                    )
                    self.assertEqual(rejected.status_code, 409, rejected.text)
                    self.assertEqual(credential_path.read_bytes(), before)
                    selection.update(operation_id=str(uuid4()), expected_revision=initial.revision)
                    with patch.object(
                        personal_staged_auth, "_live_policy", return_value=(True, True)
                    ):
                        denied = await client.post(
                            "/api/ai/personal/stage/commit-selection", json=selection
                        )
                    self.assertGreaterEqual(denied.status_code, 400)
                    self.assertEqual(credential_path.read_bytes(), before)
                    self.assertEqual(store.initialize(fixture.owner).revision, initial.revision)
                    selection["operation_id"] = str(uuid4())
                    # Simulate interruption after the durable selection CAS but before
                    # publication of the prepared credential. No new OAuth exchange.
                    with patch.object(
                        personal_staged_auth,
                        "recover_selection",
                        side_effect=ProjectError("Synthetic interruption after CAS."),
                    ):
                        interrupted = await client.post(
                            "/api/ai/personal/stage/commit-selection", json=selection
                        )
                    self.assertGreaterEqual(interrupted.status_code, 400)
                    prepared = ai_store.read(credential_path)
                    self.assertEqual(prepared["active"], "old")
                    self.assertIn("prepared_personal_selection", prepared)
                    applied = store.operation_status(
                        fixture.owner, fixture.browser.generation, selection["operation_id"]
                    )
                    self.assertEqual(applied["status"], "applied")
                    # Actual direct local provider context must recover first,
                    # then discover precisely the committed connection identity.
                    async with credential_fence(fixture.browser, "chatgpt") as context:
                        self.assertEqual(context["status"], "connected")
                        self.assertEqual(
                            opaque_connection_id(fixture.owner, "chatgpt", context["identity"]),
                            applied["connection_id"],
                        )
                    context = await cloud_personal.auth_context(workspace.subject_hash)
                    self.assertEqual(context["status"], "connected")
                    self.assertEqual(
                        opaque_connection_id(fixture.owner, "chatgpt", context["identity"]),
                        applied["connection_id"],
                    )
                    committed = ai_store.read(credential_path)
                    self.assertNotIn("prepared_personal_selection", committed)
                    self.assertNotEqual(committed["active"], "old")
                    self.assertIn("old", committed["accounts"])
                    self.assertEqual(committed["accounts"]["old"]["access_token"], "old-access")
                    replay = await client.post(
                        "/api/ai/personal/stage/commit-selection", json=selection
                    )
                    self.assertEqual(replay.json(), applied)
                    self.assertEqual(ai_store.read(credential_path), committed)

                    # Interleave an actual OAuth callback and private key draft.
                    baseline_selection = store.selection(fixture.owner)
                    key_before = await provider_api_key.key_status(fixture.browser)
                    draft_tasks = []

                    async def stage_during_exchange():
                        task = asyncio.create_task(
                            provider_key_draft.begin_key_draft(
                                fixture.browser,
                                store,
                                slot="secondary",
                                key="synthetic-concurrent-key-never-sent",
                                expected_revision=baseline_selection.revision,
                                expected_key_revision=key_before["revision"],
                            )
                        )
                        draft_tasks.append(task)
                        await asyncio.sleep(0)
                        self.assertFalse(task.done())

                    pending = await complete(client, during_exchange=stage_during_exchange)
                    drafts = await asyncio.gather(*draft_tasks)
                    self.assertEqual(len(drafts), 1)
                    self.assertEqual(store.selection(fixture.owner), baseline_selection)
                    self.assertEqual(await provider_api_key.key_status(fixture.browser), key_before)
                    response = await client.post(
                        "/api/ai/personal/stage/commit-selection",
                        json={
                            "pending_id": pending,
                            "operation_id": str(uuid4()),
                            "expected_revision": baseline_selection.revision,
                        },
                    )
                    self.assertEqual(response.status_code, 200, response.text)
                    self.assertEqual(response.json()["status"], "applied")
                    stale = await provider_key_draft.update_key_draft(
                        fixture.browser, store, drafts[0]["draft_id"]
                    )
                    self.assertEqual(stale["step"], "stale")
                    self.assertFalse(stale["generation_verified"])
                    self.assertEqual(await provider_api_key.key_status(fixture.browser), key_before)

                    # Revoke a real second login, then retire its draft using
                    # the surviving owner session rather than obsolete proof.
                    other_browser = BrowserAuthority.verify(other_session)
                    revision = store.selection(fixture.owner).revision
                    draft = await provider_key_draft.begin_key_draft(
                        other_browser,
                        store,
                        slot="secondary",
                        key="synthetic-revoked-key-never-sent",
                        expected_revision=revision,
                        expected_key_revision=key_before["revision"],
                    )
                    with cloud_auth._db(cfg) as db:
                        login_sessions.revoke(db, other_session, cloud_auth._now())
                    with self.assertRaises(ProjectError):
                        await provider_key_draft.update_key_draft(
                            other_browser, store, draft["draft_id"]
                        )
                    fresh = await provider_key_draft.begin_key_draft(
                        fixture.browser,
                        store,
                        slot="secondary",
                        key="synthetic-expiring-key-never-sent",
                        expected_revision=revision,
                        expected_key_revision=key_before["revision"],
                    )
                    async with ai_store.transaction() as state:
                        records = state[provider_key_draft._DRAFTS]
                        retired = records[draft["draft_id"]]
                        self.assertEqual(retired["step"], "stale")
                        self.assertNotIn("token", retired)
                        self.assertEqual(retired["operation_id"], draft["operation_id"])
                        self.assertNotIn(other_session, repr(records))
                        records[fresh["draft_id"]]["expires"] = 0
                    async with ai_store.transaction() as state:
                        expired = state[provider_key_draft._DRAFTS][fresh["draft_id"]]
                        self.assertEqual(expired["step"], "expired")
                        self.assertNotIn("token", expired)
                        self.assertEqual(expired["operation_id"], fresh["operation_id"])
                    self.assertEqual(store.selection(fixture.owner).revision, revision)
                    self.assertEqual(await provider_api_key.key_status(fixture.browser), key_before)
                finally:
                    cloud_auth._CURRENT_PRINCIPAL.reset(token)
                    for attempt in chatgpt_auth._attempts.values():
                        chatgpt_auth._cancel_attempt(attempt)


if __name__ == "__main__":
    unittest.main()
