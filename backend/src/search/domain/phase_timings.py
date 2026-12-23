"""Wall-clock time per phase of one search, for the plan and the log.

The search route ran half a dozen dependent steps (profile, lexical multi-search, query
embedding, three vector lanes each calling the Indexes Service, the intent router, fusion,
hydration) and reported the latency of exactly one of them, the router's. A 2.6 s search
could only be split by joining other services' logs to it after the fact. This records each
phase where it runs, so the plan says where the time went.

Thread-safe: the vector lanes run in a pool and each records into the same collector.
Pure: no clock other than ``time.perf_counter``, no I/O.

"""

from __future__ import annotations

import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

__all__ = ["PhaseTimings"]


def _ms(seconds: float) -> float:
    return round(seconds * 1000.0, 1)


class PhaseTimings:
    """Accumulates milliseconds per phase, per vector lane, and a few facts about them."""

    def __init__(self) -> None:
        self._started = time.perf_counter()
        self._lock = threading.Lock()
        # Raw seconds. Rounding happens once, when reported, so a phase never reads higher than
        # the total only because each of its additions was rounded up on its own.
        self._phases: dict[str, float] = {}
        self._lanes: dict[str, dict[str, float]] = {}
        self._facts: dict[str, Any] = {}

    @contextmanager
    def phase(self, name: str) -> Iterator[None]:
        """Time the block under ``name``; repeated phases add up."""
        started = time.perf_counter()
        try:
            yield
        finally:
            self.add(name, time.perf_counter() - started)

    def add(self, name: str, seconds: float) -> None:
        with self._lock:
            self._phases[name] = self._phases.get(name, 0.0) + seconds

    @contextmanager
    def lane(self, channel_id: str, name: str) -> Iterator[None]:
        """Time one step of one vector lane; repeated steps add up (two route calls)."""
        started = time.perf_counter()
        try:
            yield
        finally:
            elapsed = time.perf_counter() - started
            with self._lock:
                lane = self._lanes.setdefault(channel_id, {})
                lane[name] = lane.get(name, 0.0) + elapsed
                count = f"{name}Calls"
                lane[count] = lane.get(count, 0) + 1

    def note(self, key: str, value: Any) -> None:
        """A fact that explains a timing, e.g. where the query vector came from."""
        with self._lock:
            self._facts[key] = value

    def elapsed_ms(self) -> float:
        return _ms(time.perf_counter() - self._started)

    def as_dict(self) -> dict[str, Any]:
        """``{totalMs, phasesMs, lanesMs, ...facts}``; total is the time so far.

        Each figure is rounded once, from raw seconds. A phase timed by this collector is a
        part of the time since it started, and rounding is monotonic, so such a phase never
        reads higher than ``totalMs``.
        """
        with self._lock:
            out: dict[str, Any] = {
                "totalMs": self.elapsed_ms(),
                "phasesMs": {k: _ms(v) for k, v in self._phases.items()},
            }
            if self._lanes:
                out["lanesMs"] = {
                    k: {n: (v if n.endswith("Calls") else _ms(v)) for n, v in lane.items()}
                    for k, lane in self._lanes.items()
                }
            out.update(self._facts)
        return out
