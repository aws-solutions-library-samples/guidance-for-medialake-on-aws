"""Await Lane Coverage node handler (1.1.0).

Waits, bounded, until one segment lane of an asset covers the asset's end, so a pipeline
started when a live hour closes reads the hour's transcript only once the last window's
transcript has landed. No event can resume a running pipeline when a lane moves, so the
node checks the lane on an interval and proceeds the moment it is covered.

**What "covered" means.** A lane's head is the end of the latest committed slice: every
commit that adds rows moves it forward to its range's end and never back
(``lane_repository.py`` ``_allocate`` / ``_move_head``). The Asset Service does not return
the head itself, but every committed write records its range on the lane's history
(``AssetAccessor.list_segment_versions``: window appends, then edits and promotions), so
the largest committed ``range.toMs`` is the head. Pending and
rejected versions are left out: they did not move it.

**Target.** ``(endNs − startNs) / 10^6``: the trigger's timeline bounds, in the same
milliseconds-from-the-timeline-start the lane's ranges use. Ready when
``head ≥ target − toleranceMs``.

**Explicit target (1.1.0).** ``targetMs`` overrides the trigger-bounds target with a
millisecond value, so a step whose run was not started by the timeline event (the
live-hour pipeline's window-commit runs, and its explicit starts) can say how far the lane
must reach. ``startNs``/``endNs`` are then not read. ``0`` means ready at once: no lane
read and no wait (``checks`` 0, ``head_ms`` null). Unset keeps 1.0.0's behaviour.

**Bounded.** At most ``maxWaitSeconds`` (0–840, inside the node's 900 s Lambda limit).
Not ready by then: ``onTimeout: proceed`` outputs ``ready: false`` with a warning and the
run analyses the lane as it is; ``fail`` raises. A lane the asset does not have yet (404)
is "not ready"; any other non-200 is transient.
"""

from __future__ import annotations

import logging
import os
import sys
import time
from typing import Any

sys.path.insert(0, os.path.dirname(__file__))

_layer_path = os.path.join(
    os.path.dirname(__file__),
    "..",
    "..",
    "..",
    "..",
    "..",
    "layers",
    "node-middleware-python",
    "python",
)
if os.path.isdir(_layer_path) and os.path.abspath(_layer_path) not in sys.path:
    sys.path.insert(0, os.path.abspath(_layer_path))

from node_middleware import (  # noqa: E402
    NodeContext,
    NodeInput,
    NodeOutput,
    NodePermanentError,
    NodeTransientError,
    node_handler,
)

__all__ = ["explicit_target_ms", "handler", "lane_head_ms", "target_ms"]

logger = logging.getLogger(__name__)

DEFAULT_NAMESPACE = "audio.transcript"
DEFAULT_TOLERANCE_MS = 1000
DEFAULT_POLL_SECONDS = 20.0
DEFAULT_MAX_WAIT_SECONDS = 600.0
MAX_WAIT_SECONDS = 840.0
MIN_POLL_SECONDS = 1.0
MAX_POLL_SECONDS = 300.0
ON_TIMEOUT = ("proceed", "fail")
#: History outcomes whose range moved the head.
_COMMITTED = frozenset({"production", "promoted"})

#: Indirected so tests run on a fake clock.
_sleep = time.sleep
_monotonic = time.monotonic


def _text(value: Any) -> str:
    if value is None or isinstance(value, bool):
        return ""
    return str(value).strip()


def _number(value: Any, name: str, default: float, low: float, high: float) -> float:
    if value is None or value == "":
        return default
    if isinstance(value, bool):
        raise NodePermanentError(f"{name} must be a number; got {value!r}")
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise NodePermanentError(f"{name} must be a number; got {value!r}") from None
    if not low <= number <= high:
        raise NodePermanentError(f"{name} must be from {low:g} to {high:g}; got {value!r}")
    return number


def _nanoseconds(value: Any, name: str) -> int:
    text = _text(value)
    if not text or "{{" in text:
        raise NodePermanentError(f"{name} is required (nanoseconds as a decimal string)")
    try:
        return int(text)
    except ValueError:
        raise NodePermanentError(
            f"{name} must be an integer nanosecond count; got {value!r}"
        ) from None


def target_ms(start_ns: Any, end_ns: Any) -> int:
    """The asset's end in milliseconds from its timeline start."""
    start = _nanoseconds(start_ns, "startNs")
    end = _nanoseconds(end_ns, "endNs")
    if end <= start:
        raise NodePermanentError(f"endNs ({end}) must be after startNs ({start})")
    return (end - start) // 1_000_000


def explicit_target_ms(value: Any) -> int | None:
    """``targetMs`` as a non-negative integer, or ``None`` when it is not set."""
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        raise NodePermanentError(f"targetMs must be a number of milliseconds; got {value!r}")
    if isinstance(value, str) and "{{" in value:
        raise NodePermanentError(f"targetMs {value!r} did not resolve")
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise NodePermanentError(
            f"targetMs must be a number of milliseconds; got {value!r}"
        ) from None
    if number < 0 or number != number:
        raise NodePermanentError(f"targetMs must be 0 or more; got {value!r}")
    return int(number)


def _asset_id(config: dict[str, Any], data: dict[str, Any]) -> str:
    configured = _text(config.get("assetId"))
    if configured and "{{" not in configured:
        return configured
    if configured:
        raise NodePermanentError(f"assetId {configured!r} did not resolve")
    params = data.get("params") if isinstance(data.get("params"), dict) else {}
    for candidate in (data.get("asset_id"), data.get("assetId"), params.get("asset_id")):
        text = _text(candidate)
        if text and "{{" not in text:
            return text
    raise NodePermanentError("await-lane-coverage: no asset id; set assetId")


def _committed_max(items: list[dict[str, Any]]) -> int | None:
    """Largest ``range.toMs`` among the committed versions; ``None`` when there are none."""
    head: int | None = None
    for item in items:
        outcome = item.get("outcome") or ("production" if item.get("kind") == "append" else None)
        to_ms = (item.get("range") or {}).get("toMs")
        if (
            outcome in _COMMITTED
            and isinstance(to_ms, (int, float))
            and not isinstance(to_ms, bool)
        ):
            head = int(to_ms) if head is None else max(head, int(to_ms))
    return head


def lane_head_ms(ctx: NodeContext, asset_id: str, namespace: str) -> int | None:
    """The lane's head (ms from the timeline start), or ``None`` when nothing is committed.

    The window appends and the edit history are read whole (every page) through
    ``AssetAccessor.list_segment_versions``; a lane the asset does not have yet reads as
    an empty history.
    """
    try:
        appended = ctx.assets.list_segment_versions(asset_id, namespace, appends=True)
        edited = ctx.assets.list_segment_versions(asset_id, namespace, appends=False)
    except RuntimeError as exc:
        raise NodeTransientError(str(exc)) from exc
    heads = [h for h in (_committed_max(appended), _committed_max(edited)) if h is not None]
    return max(heads) if heads else None


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    """Wait until the lane covers the asset's end, at most ``maxWaitSeconds``."""
    log = ctx.logger or logger
    config = dict(ctx.config or {})
    data = inputs.data if isinstance(inputs.data, dict) else {}

    asset_id = _asset_id(config, data)
    namespace = _text(config.get("namespace")) or DEFAULT_NAMESPACE
    explicit = explicit_target_ms(config.get("targetMs"))
    target = (
        explicit if explicit is not None else target_ms(config.get("startNs"), config.get("endNs"))
    )
    tolerance = int(
        _number(config.get("toleranceMs"), "toleranceMs", DEFAULT_TOLERANCE_MS, 0, 600_000)
    )
    poll = _number(
        config.get("pollSeconds"), "pollSeconds", DEFAULT_POLL_SECONDS, MIN_POLL_SECONDS,
        MAX_POLL_SECONDS,
    )  # fmt: skip
    max_wait = _number(
        config.get("maxWaitSeconds"), "maxWaitSeconds", DEFAULT_MAX_WAIT_SECONDS, 0,
        MAX_WAIT_SECONDS,
    )  # fmt: skip
    on_timeout = _text(config.get("onTimeout")) or "proceed"
    if on_timeout not in ON_TIMEOUT:
        raise NodePermanentError(f"onTimeout must be one of {list(ON_TIMEOUT)}; got {on_timeout!r}")
    if explicit == 0:
        # Ready at once by the caller's say-so: no lane read, no wait.
        result = {
            "ready": True,
            "waited_seconds": 0.0,
            "head_ms": None,
            "target_ms": 0,
            "checks": 0,
        }
        log.info("await-lane-coverage: target 0, ready at once", extra={"asset_id": asset_id})
        return NodeOutput(data=result)
    if ctx.assets is None:
        raise RuntimeError("await-lane-coverage: ctx.assets is required")

    started = _monotonic()
    checks = 0
    while True:
        checks += 1
        head = lane_head_ms(ctx, asset_id, namespace)
        waited = _monotonic() - started
        ready = head is not None and head >= target - tolerance
        remaining = max_wait - waited
        if ready or remaining <= 0:
            break
        _sleep(min(poll, remaining))

    result = {
        "ready": ready,
        "waited_seconds": round(waited, 3),
        "head_ms": head,
        "target_ms": target,
        "checks": checks,
    }
    if ready:
        log.info(
            "await-lane-coverage: lane covers the asset", extra={"asset_id": asset_id, **result}
        )
        return NodeOutput(data=result)
    if on_timeout == "fail":
        raise NodePermanentError(
            f"await-lane-coverage: {namespace!r} on {asset_id!r} reached {head} ms of "
            f"{target} ms within {max_wait:g} s"
        )
    log.warning(
        "await-lane-coverage: lane did not cover the asset in time; proceeding",
        extra={"asset_id": asset_id, "namespace": namespace, **result},
    )
    return NodeOutput(data=result)
