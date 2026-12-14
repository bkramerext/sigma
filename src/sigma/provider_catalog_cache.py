"""Bounded, connection-scoped in-memory discovery cache (no provider I/O)."""

import asyncio
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable

from sigma.provider_routing import CatalogScope, ModelEvidence, ReviewedCapability, catalog_dto

CatalogRows = tuple[tuple[ReviewedCapability, ModelEvidence], ...]


class CatalogCache:
    """One event-loop owner; immutable metadata only, no credentials.

    An individual cancelled waiter cannot cancel shared discovery. Invalidate
    cancels the exact scoped task and removes cached evidence. The loader must
    use only read-only bounded discovery; no generation probes.
    """

    def __init__(
        self,
        *,
        max_entries: int = 128,
        max_inflight: int = 16,
        ttl: float = 300,
        transient_ttl: float = 30,
        deadline: float = 15,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if (
            not 1 <= max_entries <= 4096
            or not 1 <= max_inflight <= 128
            or not 0 < transient_ttl <= ttl <= 3600
            or not 0 < deadline <= 120
        ):
            raise ValueError("Invalid catalog cache bounds")
        self._entries: OrderedDict[CatalogScope, tuple[float, CatalogRows]] = OrderedDict()
        self._inflight: dict[CatalogScope, asyncio.Task[CatalogRows]] = {}
        self._active: set[asyncio.Task[CatalogRows]] = set()
        self._max_entries = max_entries
        self._max_inflight = max_inflight
        self._ttl = ttl
        self._transient_ttl = transient_ttl
        self._deadline = deadline
        self._clock = clock

    async def get(
        self, scope: CatalogScope, load: Callable[[], Awaitable[CatalogRows]]
    ) -> CatalogRows:
        existing = self._entries.get(scope)
        if existing is not None:
            if existing[0] > self._clock():
                self._entries.move_to_end(scope)
                return existing[1]
            del self._entries[scope]
        task = self._inflight.get(scope)
        if task is None:
            if len(self._active) >= self._max_inflight:
                raise RuntimeError("Catalog discovery is busy")
            task = asyncio.create_task(self._load(scope, load))
            self._inflight[scope] = task
            self._active.add(task)
            task.add_done_callback(self._consume_failure)
        return await asyncio.shield(task)

    def _consume_failure(self, task: asyncio.Task[CatalogRows]) -> None:
        self._active.discard(task)
        if not task.cancelled():
            task.exception()

    async def _load(
        self, scope: CatalogScope, load: Callable[[], Awaitable[CatalogRows]]
    ) -> CatalogRows:
        try:
            async with asyncio.timeout(self._deadline) as deadline:
                rows = await load()
            if deadline.expired():
                raise TimeoutError("Catalog discovery deadline exceeded")
            if (
                not isinstance(rows, tuple)
                or len(rows) > 512
                or any(
                    not isinstance(row, tuple)
                    or len(row) != 2
                    or not isinstance(row[0], ReviewedCapability)
                    or not isinstance(row[1], ModelEvidence)
                    for row in rows
                )
            ):
                raise ValueError("Invalid cached model metadata")
            catalog_dto(
                scope=scope,
                revision="cache-validation",
                models=rows,
                selected_model_id=None,
                selected_thinking_id=None,
                require_streaming=False,
            )
            # A loader that suppresses cancellation still cannot republish an
            # invalidated catalog or satisfy an old admission.
            if self._inflight.get(scope) is not asyncio.current_task():
                raise RuntimeError("Catalog scope was invalidated")
            transient = not rows or any(
                evidence.health != "available" or not evidence.access_verified
                for _, evidence in rows
            )
            ttl = self._transient_ttl if transient else self._ttl
            self._entries[scope] = (self._clock() + ttl, rows)
            self._entries.move_to_end(scope)
            while len(self._entries) > self._max_entries:
                self._entries.popitem(last=False)
            return rows
        finally:
            if self._inflight.get(scope) is asyncio.current_task():
                del self._inflight[scope]

    def is_current(self, scope: CatalogScope, rows: CatalogRows) -> bool:
        """Check the exact discovery evidence without I/O under a claim fence."""
        entry = self._entries.get(scope)
        return entry is not None and entry[0] > self._clock() and entry[1] is rows

    def invalidate(self, scope: CatalogScope) -> None:
        self._entries.pop(scope, None)
        task = self._inflight.pop(scope, None)
        if task is not None:
            task.cancel()
