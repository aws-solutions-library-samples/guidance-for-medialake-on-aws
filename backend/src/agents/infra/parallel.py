"""Run independent reads at once, keeping the request context.

The reads behind a chat's effective tool set do not depend on each other, and
each one waits on DynamoDB, so threads overlap the waits without needing more
CPU. Each read runs in a copy of the caller's context, because repositories read
the tenant from the request context. Every read is waited for; the first
failure is then raised, so a failed read fails the request.
"""

from __future__ import annotations

import contextvars
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any

_POOL = ThreadPoolExecutor(max_workers=8, thread_name_prefix="agents-read")


def gather(**reads: Callable[[], Any]) -> dict[str, Any]:
    """Each read's result by name."""
    futures = {
        name: _POOL.submit(contextvars.copy_context().run, read) for name, read in reads.items()
    }
    results: dict[str, Any] = {}
    error: BaseException | None = None
    for name, future in futures.items():
        try:
            results[name] = future.result()
        except BaseException as exc:  # noqa: BLE001 - re-raised below, after every read ends
            error = error or exc
    if error is not None:
        raise error
    return results
