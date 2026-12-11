"""Verify encrypted Personal state survives shared-container process restarts.

Must run under the unprivileged worker UID in the same named Docker volume.
"""
from __future__ import annotations

import asyncio
import os
import time
from pathlib import Path

from fastapi import HTTPException

from model_gateway import _authorize_dispatch
from sigma import ai_store, chatgpt_auth
from test_shared_inference import ACCOUNT_ID, BINDING

A = "a" * 32
B = "b" * 32


async def verify() -> None:
    base = Path(os.environ["SIGMA_PERSONAL_SHARED_WORKSPACES"])
    for workspace, marker in ((A, "A-UNIQUE"), (B, "B-UNIQUE")):
        with ai_store.use_directory(base / workspace):
            async with ai_store.transaction() as state:
                if state["welcome_seen"] != marker:
                    raise AssertionError("Encrypted state was not preserved through restart")
    for workspace, consumed in ((A, "ebc"), (B, "b")):
        with ai_store.use_directory(base / workspace):
            # Disconnect/rebind the account without touching the durable
            # replay namespace. The fixture has no refresh token, so the
            # real disconnect path cannot initiate remote revocation.
            await chatgpt_auth.disconnect()
            async with ai_store.transaction() as state:
                assert not state["accounts"].get(ACCOUNT_ID, {}).get("access_token")
                state["active"] = ACCOUNT_ID
                state["accounts"][ACCOUNT_ID] = {
                    "access_token": "post-restart-fixture",
                    "plan_authorized": True,
                    "scopes": sorted(chatgpt_auth.PLAN_SCOPES),
                    "expires_at": time.time() + 3600,
                }
            for character in consumed:
                try:
                    await _authorize_dispatch(BINDING, "post-restart-fixture", character * 32)
                except HTTPException as exc:
                    assert exc.status_code == 409 and "already" in str(exc.detail)
                else:
                    raise AssertionError("Previously consumed RPC became eligible after restart")
            # The same fresh ID is independently admissible in each
            # workspace, including after a real disconnect.
            await _authorize_dispatch(BINDING, "post-restart-fixture", "d" * 32)
    print("PASS two users' encrypted state and request replay fence survived restart")


if __name__ == "__main__":
    assert os.geteuid() == 10001
    asyncio.run(verify())
