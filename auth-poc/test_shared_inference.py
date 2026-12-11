"""Provider-free verification of Personal model routing across two workspaces.

A mock upstream validates the exact Responses endpoint and authorization
header; it never performs an actual OpenAI request or uses real credentials.
This protects the shared-container request boundary, not provider eligibility.
"""

from __future__ import annotations

import asyncio
import gzip
import hashlib
import hmac
import json
import os
import stat
import time
from pathlib import Path
from unittest.mock import patch

import httpx

import model_gateway
import shared_service
from sigma import ai_store, chatgpt_auth
from sigma.model_catalog import CATALOG

A, B = "a" * 32, "b" * 32
ACCOUNT_ID = "shared-fixture-account"
BINDING = hashlib.sha256(ACCOUNT_ID.encode()).hexdigest()
MODEL = next(iter(CATALOG))


def headers(workspace: str) -> dict[str, str]:
    key = hmac.digest(
        bytes.fromhex(os.environ["SIGMA_AUTH_POC_RPC_SEED"]),
        workspace.encode("ascii"),
        "sha256",
    ).hex()
    return {"X-Sigma-Workspace": workspace, "X-Sigma-Worker-Key": key}


def payload() -> dict:
    return {
        "request_id": "e" * 32,
        "expected_binding": BINDING,
        "timeout_seconds": 20,
        "payload": {
            "model": MODEL,
            "store": False,
            "stream": True,
            "input": "SIGMA model transport acceptance",
            "max_output_tokens": 100,
        },
    }


async def verify() -> None:
    account_scopes: list[str] = []
    upstream_calls: list[str] = []
    original_client = httpx.AsyncClient
    rotated = False
    expiry_override = None
    other_authorized = False
    compressed_reply = False
    compression_events: list[str] = []

    class CompressedReply(httpx.AsyncByteStream):
        async def __aiter__(self):
            compression_events.append("read")
            yield gzip.compress(b"x" * 100_000)

        async def aclose(self):
            compression_events.append("closed")

    async def fake_account() -> tuple[dict, str | None]:
        current_workspace = ai_store.directory().name
        account_scopes.append(current_workspace)
        if current_workspace == A or (other_authorized and current_workspace == B):
            async with ai_store.transaction() as state:
                state["active"] = ACCOUNT_ID
                state["accounts"][ACCOUNT_ID] = {
                    "access_token": "synthetic-private-token",
                    "plan_authorized": True,
                    "scopes": sorted(chatgpt_auth.PLAN_SCOPES),
                    "expires_at": (
                        time.time() + 3600 if expiry_override is None else expiry_override
                    ),
                }
            if rotated:
                async with ai_store.transaction() as state:
                    state["accounts"][ACCOUNT_ID]["access_token"] = "rotated-fixture"
            return (
                {
                    "status": "verified",
                    "binding": BINDING,
                    "models": [MODEL],
                    "account_label": "Test account",
                },
                "synthetic-private-token",
            )
        return (
            {
                "status": "disconnected",
                "binding": None,
                "models": [],
                "account_label": None,
            },
            None,
        )

    async def fake_upstream(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == "https://api.openai.com/v1/responses"
        assert request.headers["authorization"] == "Bearer synthetic-private-token"
        assert request.headers["accept"] == "text/event-stream"
        forwarded = json.loads(request.content)
        assert forwarded["model"] == MODEL
        assert forwarded["stream"] is True
        assert forwarded["store"] is False
        assert forwarded["max_output_tokens"] == 100
        assert "access_token" not in forwarded
        upstream_calls.append(str(request.url))
        assert request.headers["accept-encoding"] == "identity"
        if compressed_reply:
            return httpx.Response(
                200, headers={"content-encoding": "gzip"}, stream=CompressedReply()
            )
        return httpx.Response(200, content=b"data: [DONE]\\n\\n")

    def provider_client(*args, **kwargs):
        if "transport" not in kwargs:
            kwargs["transport"] = httpx.MockTransport(fake_upstream)
        return original_client(*args, **kwargs)

    async def completed(_upstream, **_kwargs) -> dict:
        return {
            "id": "resp_simulated",
            "status": "completed",
            "model": MODEL,
            "output": [],
            "usage": {"input_tokens": 1, "output_tokens": 1},
        }

    async with original_client(
        transport=httpx.ASGITransport(app=shared_service.app),
        base_url="http://127.0.0.1",
    ) as client:
        with (
            patch.object(model_gateway, "_verified_account", side_effect=fake_account),
            patch.object(model_gateway.plan_stream, "completed", side_effect=completed),
            patch.object(model_gateway.httpx, "AsyncClient", side_effect=provider_client),
        ):
            good = await client.post(
                "/v1/response", json=payload(), headers=headers(A)
            )
            assert good.status_code == 200, (good.status_code, good.text)
            result = good.json()
            assert result["binding"] == BINDING
            assert result["response"]["model"] == MODEL
            assert len(upstream_calls) == 1

            duplicate = await client.post("/v1/response", json=payload(), headers=headers(A))
            assert duplicate.status_code == 409, duplicate.text
            assert len(upstream_calls) == 1
            # The same ID cannot bypass the fence by changing the wire or
            # dropping the cap. Existing legacy requests still accept new IDs.
            changed = payload()
            del changed["payload"]["max_output_tokens"]
            duplicate = await client.post("/v1/response", json=changed, headers=headers(A))
            assert duplicate.status_code == 409, duplicate.text
            assert len(upstream_calls) == 1

            wrong_scope = await client.post(
                "/v1/response", json=payload(), headers=headers(B)
            )
            assert wrong_scope.status_code == 409, wrong_scope.text
            assert account_scopes[-1] == B
            assert len(upstream_calls) == 1

            wrong_key = await client.post(
                "/v1/response",
                json=payload(),
                headers={**headers(B), "X-Sigma-Worker-Key": "0" * 64},
            )
            assert wrong_key.status_code == 403
            assert len(upstream_calls) == 1

            wrong_binding = payload()
            wrong_binding["expected_binding"] = "f" * 64
            expired = await client.post(
                "/v1/response", json=wrong_binding, headers=headers(A)
            )
            assert expired.status_code == 409
            assert len(upstream_calls) == 1

            smuggling = payload()
            smuggling["payload"]["authorization"] = "Bearer other-user"
            denied = await client.post(
                "/v1/response", json=smuggling, headers=headers(A)
            )
            assert denied.status_code == 422
            assert len(upstream_calls) == 1

            rotated = True
            denied = await client.post(
                "/v1/response", json={**payload(), "request_id": "a" * 32}, headers=headers(A)
            )
            assert denied.status_code == 409, denied.text
            assert len(upstream_calls) == 1

            rotated = False
            for expiry_override in (float("nan"), float("inf"), float("-inf"), True, False, 0):
                denied = await client.post(
                    "/v1/response", json={**payload(), "request_id": "a" * 32}, headers=headers(A)
                )
                assert denied.status_code == 409, denied.text
                assert len(upstream_calls) == 1

            expiry_override = None
            same = {**payload(), "request_id": "b" * 32}
            replies = await asyncio.gather(
                client.post("/v1/response", json=same, headers=headers(A)),
                client.post("/v1/response", json=same, headers=headers(A)),
            )
            assert sorted(reply.status_code for reply in replies) == [200, 409]
            assert len(upstream_calls) == 2

            # Another authenticated workspace owns an independent replay
            # namespace. Its claim cannot consume or recover A's claim.
            other_authorized = True
            independent = await client.post("/v1/response", json=same, headers=headers(B))
            assert independent.status_code == 200, independent.text
            assert len(upstream_calls) == 3

            base = Path(os.environ["SIGMA_PERSONAL_SHARED_WORKSPACES"])
            ledger = base / A / "model-attempts.sqlite"
            saved = ledger.with_suffix(".fixture-backup")
            fresh = {**payload(), "request_id": "c" * 32}
            ledger.rename(saved)
            try:
                ledger.symlink_to(saved)
                denied = await client.post("/v1/response", json=fresh, headers=headers(A))
                assert denied.status_code == 503, denied.text
                assert len(upstream_calls) == 3
                ledger.unlink()
                ledger.mkdir(mode=0o700)
                denied = await client.post("/v1/response", json=fresh, headers=headers(A))
                assert denied.status_code == 503, denied.text
                assert len(upstream_calls) == 3
                ledger.rmdir()
            finally:
                if ledger.is_symlink():
                    ledger.unlink()
                elif ledger.is_dir():
                    ledger.rmdir()
                saved.rename(ledger)

            # Failed durability acknowledgement must not send upstream. If
            # the transaction was already committed, the ID remains consumed.
            real_fsync = os.fsync

            def fail_workspace_sync(fd):
                info = os.fstat(fd)
                if stat.S_ISDIR(info.st_mode) and info.st_ino == ledger.parent.stat().st_ino:
                    raise OSError("synthetic workspace directory sync failure")
                return real_fsync(fd)

            # Avoid changing account state while the targeted directory sync
            # failure is injected; the actual credential lock still runs.
            snapshot = (
                {"status": "verified", "binding": BINDING, "models": [MODEL]},
                "synthetic-private-token",
            )
            with (
                patch.object(model_gateway, "_verified_account", return_value=snapshot),
                patch.object(model_gateway.os, "fsync", side_effect=fail_workspace_sync),
            ):
                denied = await client.post("/v1/response", json=fresh, headers=headers(A))
                assert denied.status_code == 503, denied.text
                assert len(upstream_calls) == 3
            duplicate = await client.post("/v1/response", json=fresh, headers=headers(A))
            assert duplicate.status_code == 409, duplicate.text
            assert len(upstream_calls) == 3

            compressed_reply = True
            compressed = {**payload(), "request_id": "f" * 32}
            denied = await client.post("/v1/response", json=compressed, headers=headers(A))
            assert denied.status_code == 502, denied.text
            assert compression_events == ["closed"]
            assert len(upstream_calls) == 4
            duplicate = await client.post("/v1/response", json=compressed, headers=headers(A))
            assert duplicate.status_code == 409, duplicate.text
            assert len(upstream_calls) == 4

    print("PASS scoped Personal model RPC, provider endpoint, no cross-user fallback")


if __name__ == "__main__":
    asyncio.run(verify())
