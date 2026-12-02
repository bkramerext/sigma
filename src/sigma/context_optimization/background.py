"""Bound optional preparation without queueing unbounded CPU work."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from threading import BoundedSemaphore
from typing import TypeVar

T = TypeVar("T")
# Measured Python-heavy compression scales poorly at fanout 32.
# Keep at most two live preparations process-wide, no waiting backlog.
MAX_PREPARERS = 2
PREPARATION_TIMEOUT_SECONDS = 3.0
_slots = BoundedSemaphore(MAX_PREPARERS)
_executor = ThreadPoolExecutor(max_workers=MAX_PREPARERS, thread_name_prefix="sigma-compress")


async def prepare_bounded(work: Callable[[], T]) -> T | None:
    if not _slots.acquire(blocking=False):
        return None

    try:
        future = _executor.submit(work)
    except BaseException:
        _slots.release()
        raise
    # A cancelled await does not release capacity while the thread is alive.
    future.add_done_callback(lambda _: _slots.release())
    try:
        return await asyncio.wait_for(asyncio.wrap_future(future), PREPARATION_TIMEOUT_SECONDS)
    except TimeoutError:
        # A timed-out running thread retains its slot until actual completion.
        return None
