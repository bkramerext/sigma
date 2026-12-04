"""Idle-clock activity from actual admitted worker lifetimes, not browser polls."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager
from typing import TypeVar

from sigma import cloud_auth

HEARTBEAT_SECONDS = 30
_T = TypeVar("_T")


class RunningActivity:
    """Capture the verified initiating principal, independent of later viewers."""

    def __init__(self) -> None:
        self.principal = cloud_auth.current_principal()
        self.heartbeat: asyncio.Task[None] | None = None

    async def _touch(self) -> None:
        if self.principal is not None:
            await asyncio.to_thread(cloud_auth.record_login_activity, self.principal)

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
async def running():
    activity = RunningActivity()
    await activity.start()
    try:
        yield
    finally:
        await activity.finish()


async def run(function: Callable[[], Awaitable[_T]]) -> _T:
    async with running():
        return await function()
