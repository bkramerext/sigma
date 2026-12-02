"""Sample Linux benchmark process-tree RSS without spawning monitoring processes.

RSS sums may double-count shared pages. Samples can miss short-lived peaks and
processes reparented between snapshots. This is not a hard memory limit.
"""

from __future__ import annotations

import os
import threading
from pathlib import Path
from typing import Self


def tree_rss_bytes(proc: Path, root_pid: int, page_size: int) -> int | None:
    """Return a best-effort RSS sum for the root and its visible descendants."""
    rows: dict[int, tuple[int, int]] = {}
    try:
        entries = list(proc.iterdir())
    except OSError:
        return None
    for entry in entries:
        if not entry.name.isdecimal():
            continue
        try:
            # comm may contain spaces and closing parentheses. The last
            # parenthesis precedes the fixed-position state and numeric fields.
            fields = (entry / "stat").read_text().rsplit(")", 1)[1].split()
            ppid, rss = int(fields[1]), int(fields[21])
            rows[int(entry.name)] = (ppid, max(0, rss))
        except (OSError, IndexError, ValueError, UnicodeError):
            # Short-lived processes can disappear during a snapshot.
            continue
    if root_pid not in rows:
        return None
    children: dict[int, list[int]] = {}
    for pid, (parent, _) in rows.items():
        children.setdefault(parent, []).append(pid)
    total = 0
    seen: set[int] = set()
    pending = [root_pid]
    while pending:
        pid = pending.pop()
        if pid in seen:
            continue
        seen.add(pid)
        total += rows[pid][1]
        pending.extend(children.get(pid, []))
    return total * page_size


class ProcessTreeSampler:
    """Sample the benchmark supervisor and descendants across one arm."""

    def __init__(self, interval_seconds: float = 0.25) -> None:
        if interval_seconds <= 0:
            raise ValueError("sampling interval must be positive")
        self.interval_seconds = interval_seconds
        self.peak_bytes: int | None = None
        self.samples = 0
        self.unavailable_samples = 0
        self._done = threading.Event()
        self._thread: threading.Thread | None = None

    def _sample(self) -> None:
        try:
            value = tree_rss_bytes(Path("/proc"), os.getpid(), os.sysconf("SC_PAGE_SIZE"))
        except (OSError, ValueError, AttributeError):
            value = None
        if value is None:
            self.unavailable_samples += 1
        else:
            self.samples += 1
            self.peak_bytes = max(self.peak_bytes or 0, value)

    def _poll(self) -> None:
        while not self._done.wait(self.interval_seconds):
            self._sample()

    def __enter__(self) -> Self:
        self._sample()
        self._thread = threading.Thread(target=self._poll, daemon=True)
        self._thread.start()
        return self

    def __exit__(self, *_exc: object) -> None:
        self._done.set()
        if self._thread is not None:
            self._thread.join()
        self._sample()

    def report(self) -> dict[str, int | float | None]:
        return {
            "sampled_peak_tree_rss_bytes": self.peak_bytes,
            "rss_sample_count": self.samples,
            "rss_unavailable_samples": self.unavailable_samples,
            "rss_sample_interval_seconds": self.interval_seconds,
        }
