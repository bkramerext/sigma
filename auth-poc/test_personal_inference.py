"""No-provider two-user routing test for the private Personal model RPC channel.

The worker's production model endpoint is blocked. This test substitutes only
an in-process synthetic Unix server; no OAuth account or OpenAI token is used.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx

from sigma import ai_store, chatgpt_auth, cloud_auth, cloud_workspaces, personal_browser, personal_inference
from sigma.model_catalog import DEFAULT_MODEL

A = "a" * 32
B = "b" * 32
BIND_A = "a" * 64
BIND_B = "b" * 64
MODEL = DEFAULT_MODEL


async def bounded_gateway() -> None:
    """Actual ASGI handler + real credential-store mutex + synthetic upstream."""
    import model_gateway

    account_id = "fixture-account"
    binding = hashlib.sha256(account_id.encode()).hexdigest()
    token = "opaque-fixture-worker-credential"
    payload = {
        "model": MODEL, "store": False, "stream": True, "input": "evidence",
        "max_output_tokens": 100,
    }
    request = {
        "request_id": "1" * 32,
        "expected_binding": binding,
        "payload": payload,
    }
    account = {"binding": binding, "models": [MODEL]}
    sent = []
    status = "completed"

    async def reply(upstream):
        sent.append(upstream)
        assert upstream.headers["authorization"] == "Bearer " + token
        assert upstream.headers["accept"] == "text/event-stream"
        assert upstream.content == model_gateway._provider_body(payload)
        response = {
            "id": "fixture-response", "model": MODEL, "status": status,
            "output": [
                {"type": "message", "content": [{"type": "output_text", "text": "evidence"}]}
            ],
            "usage": {"input_tokens": 4, "output_tokens": 3},
        }
        if status == "incomplete":
            response["incomplete_details"] = {"reason": "max_output_tokens"}
        events = [
            {"type": "response.created", "sequence_number": 0,
             "response": {"id": response["id"]}},
            {"type": "response." + status, "sequence_number": 1, "response": response},
        ]
        body = "".join("data: " + json.dumps(event) + "\n\n" for event in events)
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, text=body)

    with (
        tempfile.TemporaryDirectory(prefix="sigma-worker-fence-") as temp,
        patch.dict(os.environ, {"SIGMA_PERSONAL_SHARED_VAULT": "0"}),
        ai_store.use_directory(Path(temp)),
    ):
        async with ai_store.transaction() as state:
            state["active"] = account_id
            state["accounts"][account_id] = {
                "access_token": token,
                "plan_authorized": True,
                "scopes": sorted(chatgpt_auth.PLAN_SCOPES),
                "expires_at": time.time() + 3600,
            }
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=model_gateway.app),
            base_url="http://private-worker",
        ) as client:
            for index, status in enumerate(("completed", "incomplete"), start=1):
                request["request_id"] = str(index) * 32
                upstream = httpx.AsyncClient(transport=httpx.MockTransport(reply))
                with (
                    patch.object(model_gateway, "_valid_rpc_key", return_value=True),
                    patch.object(model_gateway, "_verified_account", new=AsyncMock(
                        return_value=(account, token)
                    )),
                    patch.object(model_gateway.httpx, "AsyncClient", return_value=upstream),
                ):
                    result = await client.post("/v1/response", json=request)
                    assert result.status_code == 200, result.text
                    assert result.json()["response"]["status"] == status
                    assert token not in result.text
            assert len(sent) == 2

            request["request_id"] = "3" * 32
            # Revoke/rotate after catalog verification, before the final
            # worker authorization. The real store transaction must win.
            async with ai_store.transaction() as state:
                state["accounts"][account_id]["access_token"] = "rotated-fixture"
            with (
                patch.object(model_gateway, "_valid_rpc_key", return_value=True),
                patch.object(model_gateway, "_verified_account", new=AsyncMock(
                    return_value=(account, token)
                )),
                patch.object(model_gateway.httpx, "AsyncClient") as upstream_client,
            ):
                result = await client.post("/v1/response", json=request)
                assert result.status_code == 409, result.text
                upstream_client.assert_not_called()
                for cap in (0, -1, True, "100"):
                    malformed = {**request, "payload": {**payload, "max_output_tokens": cap}}
                    result = await client.post("/v1/response", json=malformed)
                    assert result.status_code == 422, result.text
                upstream_client.assert_not_called()
            assert len(sent) == 2


async def main() -> None:
    from model_gateway import app as worker_app

    await bounded_gateway()

    # Even direct access to the real worker's RPC endpoint cannot infer.
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=worker_app), base_url="http://private-worker"
    ) as client:
        account = await client.get("/v1/account")
        assert account.status_code == 200
        assert account.json() == {
            "status": "disabled", "binding": None, "models": [], "account_label": None
        }
        request = {
            "request_id": "f" * 32,
            "expected_binding": BIND_A,
            "payload": {"model": MODEL, "store": False, "stream": True, "input": "test"},
        }
        blocked = await client.post("/v1/response", json=request)
        assert blocked.status_code == 403
        malformed = await client.post(
            "/v1/response", json={**request, "token": "MUST-NOT-ACCEPT"}
        )
        # A caller without the private worker key is denied before parsing.
        assert malformed.status_code == 403
        # Even after the authenticated gate, extra credential-bearing fields
        # cannot enter the strictly bounded model RPC schema.
        with patch("model_gateway._valid_rpc_key", return_value=True):
            malformed_authorized = await client.post(
                "/v1/response", json={**request, "token": "MUST-NOT-ACCEPT"}
            )
            assert malformed_authorized.status_code == 422

    principal_a = cloud_auth.Principal("subject-a", "a@example.test", "member")
    principal_b = cloud_auth.Principal("subject-b", "b@example.test", "member")
    current = [principal_a]
    mode = ["personal"]
    statuses = {"subject-a": "verified", "subject-b": "verified"}
    calls: list[tuple[str, str]] = []

    with tempfile.TemporaryDirectory(prefix="sigma-personal-rpc-") as temp:
        root = Path(temp)
        root.chmod(0o711)
        paths = {}
        servers = []
        for name in (A, B):
            parent = root / name
            parent.mkdir(mode=0o700)
            paths[name] = parent / "model.sock"

        async def run_worker(identifier: str) -> None:
            binding = BIND_A if identifier == A else BIND_B
            subject = "subject-a" if identifier == A else "subject-b"
            label = "a@example.test" if identifier == A else "b@example.test"

            async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
                try:
                    head = await reader.readuntil(b"\r\n\r\n")
                    first = head.split(b"\r\n", 1)[0].decode("ascii")
                    method, target, _ = first.split()
                    length = 0
                    for line in head.decode().split("\r\n"):
                        if line.lower().startswith("content-length:"):
                            length = int(line.split(":", 1)[1].strip())
                    assert length < 1_000_000
                    data = (
                        json.loads(await reader.readexactly(length)) if length else None
                    )
                    if target == "/v1/account" and method == "GET":
                        result = (
                            {
                                "status": "verified",
                                "binding": binding,
                                "models": [MODEL],
                                "account_label": label,
                            }
                            if statuses[subject] == "verified"
                            else {
                                "status": "disabled",
                                "binding": None,
                                "models": [],
                                "account_label": None,
                            }
                        )
                        status_code = 200
                    elif target == "/v1/response" and method == "POST":
                        assert set(data) == {
                            "expected_binding", "request_id", "payload", "timeout_seconds"
                        }
                        assert 1 <= data["timeout_seconds"] <= 3600
                        assert data["expected_binding"] == binding
                        assert data["payload"]["store"] is False
                        assert data["payload"]["stream"] is True
                        assert "token" not in data and "authorization" not in data
                        calls.append((subject, data["request_id"]))
                        result = {
                            "binding": binding,
                            "response": {
                                "status": "completed",
                                "model": MODEL,
                                "output": [{"type": "message", "content": [
                                    {"type": "output_text", "text": "synthetic " + subject}
                                ]}],
                            },
                        }
                        status_code = 200
                    else:
                        status_code = 404
                        result = {"status": "unavailable"}
                    body = json.dumps(result).encode()
                    writer.write(
                        ("HTTP/1.1 " + str(status_code) + " OK\r\n"
                         "Content-Type: application/json\r\nConnection: close\r\n"
                         "Content-Length: " + str(len(body)) + "\r\n\r\n").encode()
                        + body
                    )
                    await writer.drain()
                finally:
                    writer.close()
                    await writer.wait_closed()

            server = await asyncio.start_unix_server(handle, str(paths[identifier]))
            paths[identifier].chmod(0o600)
            servers.append(server)

        await run_worker(A)
        await run_worker(B)

        async def workspace_id(principal: cloud_auth.Principal) -> str:
            return A if principal.subject == "subject-a" else B

        try:
            with (
                patch.dict(os.environ, {"SIGMA_PERSONAL_BROWSER_GATEWAY_ROOT": str(root)}),
                patch.object(personal_browser, "_workspace_id", new=workspace_id),
                patch.object(personal_browser, "_socket", return_value="/test/broker.sock"),
                patch.object(cloud_auth, "current_principal", side_effect=lambda: current[0]),
                patch.object(
                    cloud_workspaces, "current",
                    side_effect=lambda: SimpleNamespace(
                        guest=False, verified_subject=current[0].subject
                    ),
                ),
                patch.object(cloud_auth, "model_access_for_subject", side_effect=lambda _: mode[0]),
            ):
                payload = {
                    "model": MODEL,
                    "store": False,
                    "stream": True,
                    "input": [{"role": "user", "content": "synthetic request"}],
                }
                a = await personal_inference.respond(
                    payload, expected_binding=BIND_A, request_id="1" * 32
                )
                assert a["output"][0]["content"][0]["text"] == "synthetic subject-a"
                current[0] = principal_b
                b = await personal_inference.respond(
                    payload, expected_binding=BIND_B, request_id="2" * 32
                )
                assert b["output"][0]["content"][0]["text"] == "synthetic subject-b"
                assert calls == [("subject-a", "1" * 32), ("subject-b", "2" * 32)]
                for binding in (BIND_A, "0" * 64):
                    try:
                        await personal_inference.respond(
                            payload, expected_binding=binding, request_id="3" * 32
                        )
                    except personal_inference.PersonalInferenceUnavailable:
                        pass
                    else:
                        raise AssertionError("Cross-user or stale binding accepted")
                assert len(calls) == 2
                mode[0] = "sponsored"
                try:
                    await personal_inference.respond(
                        payload, expected_binding=BIND_B, request_id="4" * 32
                    )
                except personal_inference.PersonalInferenceUnavailable:
                    pass
                else:
                    raise AssertionError("Sponsored user reached Personal worker")
                mode[0] = "personal"
                statuses["subject-b"] = "disabled"
                try:
                    await personal_inference.respond(
                        payload, expected_binding=BIND_B, request_id="5" * 32
                    )
                except personal_inference.PersonalInferenceUnavailable:
                    pass
                else:
                    raise AssertionError("Disconnected worker accepted inference")
                # A lost or mismatched Google context fails before any socket I/O.
                current[0] = principal_a
                with patch.object(
                    cloud_workspaces, "current",
                    return_value=SimpleNamespace(
                        guest=False, verified_subject="subject-b"
                    ),
                ):
                    try:
                        await personal_inference.respond(
                            payload, expected_binding=BIND_A, request_id="6" * 32
                        )
                    except personal_inference.PersonalInferenceUnavailable:
                        pass
                    else:
                        raise AssertionError("Mismatched SIGMA session reached worker")
                assert len(calls) == 2
        finally:
            for server in servers:
                server.close()
                await server.wait_closed()
    print("PASS: independent Personal RPC routes, opaque binding, no credentials, fail-closed live gate")


if __name__ == "__main__":
    asyncio.run(main())
