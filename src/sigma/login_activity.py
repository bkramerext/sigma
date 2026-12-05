"""Idle-clock activity from actual admitted worker lifetimes, not browser polls."""

from __future__ import annotations

import asyncio
import sqlite3
from contextlib import asynccontextmanager

from sigma import cloud_auth
from sigma.projects import ProjectError, project_path

HEARTBEAT_SECONDS = 30


def require_execution_access(path: str | None = None) -> None:
    """Recheck current authorization at actual dispatch, including cached bindings."""
    principal = cloud_auth.current_principal()
    if principal is None or not cloud_auth.config().enabled:
        return
    try:
        role = cloud_auth.account_role(principal)
        if path is not None:
            project_path(path)
    except (OSError, RuntimeError, ValueError, sqlite3.Error) as exc:
        raise ProjectError("Account or project authorization is unavailable.") from exc
    if role not in {"member", "admin"}:
        raise ProjectError("Account access revoked; reconnect or request access.")


class RunningActivity:
    """Capture the verified initiating principal, independent of later viewers."""

    def __init__(self, path: str | None = None) -> None:
        self.principal = cloud_auth.current_principal()
        self.path = path
        self.heartbeat: asyncio.Task[None] | None = None

    async def _touch(self) -> None:
        if self.principal is not None:
            await asyncio.to_thread(
                cloud_auth.record_login_activity, self.principal, None, self.path
            )

    async def _pulse(self) -> None:
        while True:
            await asyncio.sleep(HEARTBEAT_SECONDS)
            await self._touch()

    async def start(self) -> None:
        principal = self.principal
        if (
            principal is None
            or principal.role not in {"member", "admin"}
            or principal.subject.startswith("local-admin:")
            or not cloud_auth.config().enabled
        ):
            return
        # Only admitted workers enter this scope; waiting capacity and a
        # saved "running" flag without a live task cannot refresh a login.
        await self._touch()
        self.heartbeat = asyncio.create_task(self._pulse())

    async def finish(self) -> None:
        task, self.heartbeat = self.heartbeat, None
        if task is None:
            return
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        # A graceful terminal/pause/stop boundary is the last qualifying
        # activity. After a crash the last successful heartbeat is retained.
        await self._touch()


@asynccontextmanager
async def running(path: str | None = None):
    activity = RunningActivity(path)
    await activity.start()
    try:
        yield
    finally:
        await activity.finish()

