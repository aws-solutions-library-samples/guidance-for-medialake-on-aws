"""The persistent log keys every agents log line carries.

``runId``, ``traceId`` and ``tenantId`` are set once per request with the
Powertools logger's persistent keys; the interceptor also sets ``actorId`` (the
bound run's actor, for alarm A14). A Lambda container serves many requests, so
each request first removes the previous one's keys: a stale ``runId`` on another
request's lines is worse than none. Where there is no run, ``runId`` is absent.

No content is ever a key: ids only.
"""

from __future__ import annotations

import re
from typing import Any

RUN_KEYS = ("runId", "traceId", "tenantId", "actorId")

_ROOT = re.compile(r"(?:^|;)\s*Root=([^;]+)")
_RUN_PATH = re.compile(r"^/(?:v1/)?agents/runs/([A-Za-z0-9_\-:.]{1,128})(?:/|$)")


def trace_id_from(headers: dict[str, Any] | None) -> str:
    """The X-Ray trace id (``Root=``) of a request, or the W3C traceparent's id."""
    lowered = {str(k).lower(): str(v) for k, v in (headers or {}).items() if v is not None}
    amzn = lowered.get("x-amzn-trace-id", "")
    match = _ROOT.search(amzn)
    if match:
        return match.group(1).strip()
    parent = lowered.get("traceparent", "").split("-")
    return parent[1] if len(parent) >= 3 else ""


def run_id_from(path: str, headers: dict[str, Any] | None) -> str:
    """The run a request names: ``/agents/runs/{runId}/...``, else ``X-ML-Run-Id``."""
    match = _RUN_PATH.match(path or "")
    if match and match.group(1) not in ("recent",):
        return match.group(1)
    lowered = {str(k).lower(): str(v) for k, v in (headers or {}).items() if v is not None}
    return lowered.get("x-ml-run-id", "").strip()


def bind(logger: Any, **keys: str | None) -> None:
    """Replace the request's keys: remove every run key, then set the given ones."""
    logger.remove_keys(list(RUN_KEYS))
    present = {k: v for k, v in keys.items() if k in RUN_KEYS and v}
    if present:
        logger.append_keys(**present)
