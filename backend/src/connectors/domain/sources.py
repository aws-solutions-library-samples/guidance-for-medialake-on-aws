"""The sources a ``sources`` connector watches, as rows and as the API serves them.

A connector that declares the ``sources`` capability watches a set of sources managed
through the sources API (``/connectors/{id}/sources``). Each source has two rows in the
connector's own connectors-table partition (``PK = connector_pk(tenant, id)``):

* ``SK = SOURCE#{sourceRef}`` — written by the API: ``source_ref``, ``label``,
  ``config`` (the source's settings per the declaration's ``source_parameters``),
  ``status`` (``watching``), ``added_at``, ``added_by``;
* ``SK = SOURCESTATE#{sourceRef}`` — written by the connector's worker. From TAMS 1.0.0
  (the connector health and sources section):
  ``asset_id`` (at registration, when the source is watched), the cumulative ``head`` and
  ``available_from`` the worker has published (raised by each playing-flow delivery, by
  the missed-segment sweep, or by the poller), ``end`` (set when it publishes
  ``TamsSourceIdle {complete}``, removed by the next head move), ``segments_updated``
  (the store's time of the newest playing-flow segment), ``observed_at`` and
  ``report_interval`` (stamped by every tick, so a quiet webhook source is still
  observed), ``error`` (``{code, message, origin}``: a store read, the store webhook
  check copied by the tick, or a refused publish), ``failure_count``, ``succeeded_at``,
  ``clock`` and ``clock_offset_seconds`` (the connector's store-clock settings, stamped
  by every tick: ``live_sources.clock``), ``write_since`` (ns string: only derived ranges from here
  get their own store Source) and the scope the TAMS pipelines' ``source-renditions-
  refresh`` node reports through ``PUT .../scope``: ``renditions_scope_source_ids``,
  ``flow_ids``, ``playing_external_id`` and ``playing_flow_ids``. Earlier workers wrote
  the same status fields from their own observations (earlier TAMS workers), and
  ``derived_until``, ``analysed_until`` and ``writing_cuts``, which are no longer served.

The wire adds what an operator reads from those rows (:func:`source_wire`):
``clock`` (``{kind, offsetSeconds?}``: what the TAMS pipelines' nodes cut the hours and
write the timeline with), ``headLagSeconds`` (wall now − head, read in that clock; an
open source only),
``storeAgeSeconds`` (now − ``segments_updated``, the store's own clock — shown beside the
lag so a media clock read wrongly shows as a gap between the two instead of as lag),
``succeededAt``, ``failureCount``, ``writeSince`` and ``playingExternalId`` /
``playingFlowIds`` (the playing rendition and the flows its head is read from, which the
TAMS pipelines' nodes read). Each is absent when the row does not say it. How far the
derived assets and the analysis reached is read from the source asset itself
(``derivedRanges`` and ``mediaTimeline.windowCursor``), not from this row.

Neither row carries GSI keys, so the tenant/status/type indexes never list them.

``sourceRef`` is opaque to the platform: URL-safe (RFC 3986 unreserved characters), at
most :data:`MAX_SOURCE_REF_LENGTH` characters, stored lower-case so the watched list and
the available list name a source identically.

Liveness (:func:`liveness`) mirrors the assets service's rule for a media timeline:
``complete`` when ``end`` is set; ``stalled`` when the source has not grown for
``max(60 s, 3 × segmentDuration)``; otherwise ``live``. The state row has no
``headUpdatedAt``, so "has not grown" is measured from ``segments_updated`` — the
store's own time of the newest segment, which the worker records on every observation
(falling back to ``observed_at``); ``segmentDuration`` is read from the row's
``segment_duration`` when the worker records one, else only the 60 s floor applies. The
threshold also covers two of the worker's reports (``report_interval``, its tick
interval): a connector checking every five minutes is not stalled between checks. A
source never observed with media has no liveness.

Health (:func:`source_health`) scores a ``sources`` connector from the same state rows,
because they are the only record of whether its worker runs and what the store answers
(the worker answers a failure as a result, so Lambda ``Errors`` stays 0 through real
failures):

* a source whose last observation recorded an ``error`` → ``degraded``
  (``source_observation_failed``, naming how many and the codes);
* every observed source refused with ``STORE_AUTH_FAILED`` → ``error``
  (``store_auth_failed``: the integration's credential needs a person);
* a source last observed longer ago than ``max(3 × report_interval, 180 s)`` → ``error``
  (``observation_stalled``: the worker is not running — every watched source is observed
  on every tick, complete ones included);
* no state row at all → not reported (``unknown``), never "healthy".

The newest ``observed_at`` is the connector's last health check.

Pure functions only — no AWS imports (domain-layer rule).
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from shared_utilities.health import HealthBand, HealthIssue
from shared_utilities.live_sources.clock import clock_from
from shared_utilities.live_sources.metrics import head_lag_seconds, store_age_seconds

__all__ = [
    "ANY_SOURCE_ROW_PREFIX",
    "MAX_LABEL_LENGTH",
    "MAX_SOURCE_REF_LENGTH",
    "OBSERVATION_STALLED_FLOOR_SECONDS",
    "SOURCE_PREFIX",
    "STALLED_FLOOR_SECONDS",
    "STATE_PREFIX",
    "STORE_AUTH_FAILED",
    "WATCHING",
    "SourceHealth",
    "SourceRefInvalid",
    "liveness",
    "normalize_source_ref",
    "source_health",
    "source_sk",
    "source_wire",
    "state_sk",
]

SOURCE_PREFIX = "SOURCE#"
STATE_PREFIX = "SOURCESTATE#"
#: Begins both row kinds (``SOURCE#`` and ``SOURCESTATE#``): what a connector's
#: deletion sweeps.
ANY_SOURCE_ROW_PREFIX = "SOURCE"
WATCHING = "watching"

MAX_SOURCE_REF_LENGTH = 128
MAX_LABEL_LENGTH = 256
#: The assets service's floor for "stalled" (``max(60 s, 3 × segmentDuration)``).
STALLED_FLOOR_SECONDS = 60.0

#: The floor below which a late observation is not called stalled: three one-minute ticks.
OBSERVATION_STALLED_FLOOR_SECONDS = 180.0
#: The worker's code for "the store refused the integration's credentials".
STORE_AUTH_FAILED = "STORE_AUTH_FAILED"

_URL_SAFE = re.compile(r"^[a-z0-9._~-]+$")


class SourceRefInvalid(ValueError):
    """A ``sourceRef`` the platform cannot store or route."""


def normalize_source_ref(raw: Any) -> str:
    """``raw`` lower-cased, or :class:`SourceRefInvalid` when it is not URL-safe or too long."""
    if not isinstance(raw, str) or not raw.strip():
        raise SourceRefInvalid("sourceRef is required")
    ref = raw.strip().lower()
    if len(ref) > MAX_SOURCE_REF_LENGTH:
        raise SourceRefInvalid(f"sourceRef is at most {MAX_SOURCE_REF_LENGTH} characters")
    if not _URL_SAFE.match(ref):
        raise SourceRefInvalid(
            "sourceRef may contain only letters, digits and the characters - . _ ~"
        )
    return ref


def source_sk(source_ref: str) -> str:
    return f"{SOURCE_PREFIX}{source_ref}"


def state_sk(source_ref: str) -> str:
    return f"{STATE_PREFIX}{source_ref}"


def _parse_iso(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _seconds(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def _ns(value: Any) -> str | None:
    """A stored nanosecond position as its decimal string (``None`` when absent)."""
    if value is None or value == "":
        return None
    if isinstance(value, Decimal):
        return str(int(value))
    return str(value)


def liveness(state: Mapping[str, Any] | None, *, now: datetime) -> str | None:
    """``complete`` | ``stalled`` | ``live`` for a state row, or ``None`` before any media."""
    if not state:
        return None
    if _ns(state.get("end")) is not None:
        return "complete"
    if _ns(state.get("head")) is None:
        return None
    grown_at = _parse_iso(state.get("segments_updated")) or _parse_iso(state.get("observed_at"))
    if grown_at is None:
        return "live"
    segment = _seconds(state.get("segment_duration")) or 0.0
    interval = _seconds(state.get("report_interval")) or 0.0
    threshold = max(STALLED_FLOOR_SECONDS, 3 * segment, 2 * interval)
    return "stalled" if (now - grown_at).total_seconds() >= threshold else "live"


def _error(value: Any) -> dict[str, str] | None:
    if not isinstance(value, Mapping):
        return None
    return {"code": str(value.get("code") or ""), "message": str(value.get("message") or "")}


def source_wire(
    source: Mapping[str, Any],
    state: Mapping[str, Any] | None,
    *,
    now: datetime,
) -> dict[str, Any]:
    """One watched source as ``GET /connectors/{id}/sources`` serves it (camelCase).

    State fields are absent until the worker's first observation, so a client can tell
    "waiting for the first observation" from "observed".
    """
    ref = str(source.get("source_ref") or str(source.get("SK", ""))[len(SOURCE_PREFIX) :])
    wire: dict[str, Any] = {"sourceRef": ref}
    for key, name in (
        ("label", "label"),
        ("status", "status"),
        ("added_at", "addedAt"),
        ("added_by", "addedBy"),
    ):
        value = source.get(key)
        if value not in (None, ""):
            wire[name] = value
    if isinstance(source.get("config"), Mapping):
        wire["config"] = dict(source["config"])
    if not state:
        return wire
    if state.get("asset_id"):
        wire["assetId"] = state["asset_id"]
    for key, name in (
        ("start", "start"),
        ("head", "head"),
        ("end", "end"),
        # The earliest instant the store still holds (a worker that reports it; absent
        # otherwise, and the UI then reads it as ``start``).
        ("available_from", "availableFrom"),
    ):
        value = _ns(state.get(key))
        if value is not None:
            wire[name] = value
    phase = liveness(state, now=now)
    if phase is not None:
        wire["liveness"] = phase
    if state.get("segments_updated"):
        wire["segmentsUpdated"] = state["segments_updated"]
    if state.get("observed_at"):
        wire["observedAt"] = state["observed_at"]
    wire["error"] = _error(state.get("error"))
    wire.update(_stats(state, now=now))
    return wire


def _clock(state: Mapping[str, Any]) -> dict[str, Any] | None:
    """The source's clock ``{kind, offsetSeconds?}`` as its worker last recorded it."""
    return clock_from(state.get("clock"), state.get("clock_offset_seconds"))


def _stats(state: Mapping[str, Any], *, now: datetime) -> dict[str, Any]:
    """The per-source stats a state row says (see the module docstring)."""
    out: dict[str, Any] = {}
    head = _ns(state.get("head"))
    if head is not None and _ns(state.get("end")) is None:
        lag = head_lag_seconds(head, clock=_clock(state), now=now)
        if lag is not None:
            out["headLagSeconds"] = lag
    age = store_age_seconds(state.get("segments_updated"), now=now)
    if age is not None:
        out["storeAgeSeconds"] = age
    if state.get("succeeded_at"):
        out["succeededAt"] = state["succeeded_at"]
    count = state.get("failure_count")
    if isinstance(count, (int, Decimal)) and not isinstance(count, bool):
        out["failureCount"] = int(count)
    clock = _clock(state)
    if clock is not None:
        out["clock"] = clock
    write_since = _ns(state.get("write_since"))
    if write_since is not None:
        out["writeSince"] = write_since
    playing = state.get("playing_external_id")
    if isinstance(playing, str) and playing:
        out["playingExternalId"] = playing
    flows = state.get("playing_flow_ids")
    if isinstance(flows, (list, tuple)) and flows:
        out["playingFlowIds"] = [str(f) for f in flows]
    return out


@dataclass(frozen=True, slots=True)
class SourceHealth:
    """What a ``sources`` connector's state rows say about its health (:func:`source_health`)."""

    #: False when no source has been observed yet: the band is ``unknown``, not healthy.
    reported: bool
    issues: tuple[HealthIssue, ...]
    #: The newest ``observed_at`` across the sources (ISO-8601), or None.
    last_observed_at: str | None


def _plural(count: int, word: str) -> str:
    return f"{count} {word}" if count == 1 else f"{count} {word}s"


def source_health(
    rows: Iterable[tuple[Mapping[str, Any], Mapping[str, Any] | None]],
    *,
    now: datetime,
) -> SourceHealth:
    """Score the watched sources' state rows (see the module docstring for the rule)."""
    observed: list[Mapping[str, Any]] = [state for _source, state in rows if state]
    if not observed:
        return SourceHealth(reported=False, issues=(), last_observed_at=None)

    failing: list[str] = []
    stalled: list[float] = []
    newest: tuple[datetime, str] | None = None
    for state in observed:
        error = _error(state.get("error"))
        if error is not None:
            failing.append(error["code"] or "UNKNOWN")
        observed_at = _parse_iso(state.get("observed_at"))
        if observed_at is None:
            continue
        if newest is None or observed_at > newest[0]:
            newest = (observed_at, str(state.get("observed_at")))
        interval = _seconds(state.get("report_interval")) or 0.0
        threshold = max(OBSERVATION_STALLED_FLOOR_SECONDS, 3 * interval)
        age = (now - observed_at).total_seconds()
        if age > threshold:
            stalled.append(age)

    issues: list[HealthIssue] = []
    if failing and len(failing) == len(observed) and set(failing) == {STORE_AUTH_FAILED}:
        issues.append(
            HealthIssue(
                type="store_auth_failed",
                message=(
                    f"The store refused the integration's credentials on every source "
                    f"({_plural(len(failing), 'source')})"
                ),
                band=HealthBand.ERROR,
            )
        )
    elif failing:
        codes = ", ".join(sorted(set(failing)))
        issues.append(
            HealthIssue(
                type="source_observation_failed",
                message=(
                    f"{_plural(len(failing), 'source')} of {len(observed)} failed "
                    f"their last observation ({codes})"
                ),
                band=HealthBand.DEGRADED,
            )
        )
    if stalled:
        issues.append(
            HealthIssue(
                type="observation_stalled",
                message=(
                    f"{_plural(len(stalled), 'source')} not observed for "
                    f"{int(max(stalled))}s: the connector's worker is not running"
                ),
                band=HealthBand.ERROR,
            )
        )
    return SourceHealth(
        reported=True,
        issues=tuple(issues),
        last_observed_at=newest[1] if newest else None,
    )
