"""The live-source metric set: what every ``sources`` connector's worker reports.

A connector that watches sources answers every failure as a result (it never raises),
so ``AWS/Lambda`` ``Errors`` stays 0 through real failures and says nothing about the
sources. These metrics are what the connectors service charts for such a connector and
what its "last 24 h failed" count sums. They belong to the ``sources`` capability, not to
one store, so a second live-source type reports the same names from the same code.

Every datapoint is one CloudWatch Embedded Metric Format (EMF) log line in the
connectors' namespace (``POWERTOOLS_METRICS_NAMESPACE``, set on every connector worker by
the provisioner; ``MediaLake/Connectors`` when absent). EMF needs no ``PutMetricData``
grant and no API call. Written raw rather than through the Powertools ``Metrics``
object, as ``health_gauge`` and ``events`` do, so the dimension sets are exactly the ones
below (Powertools adds a ``service`` dimension) and there is no flush to miss.

Dimensions are ``ConnectorId`` plus, where named, one bounded value — never a source:

==============================  ======================  ===================================
Metric                          Dimensions              Value
==============================  ======================  ===================================
``SourceObservations``          ConnectorId, Outcome    1 per observe (``ok`` | ``failed``)
``ObserveDurationMs``           ConnectorId             the observe's duration
``SourceHeadLagSeconds``        ConnectorId             wall now - head, per successful
                                                        observe of an open source (read
                                                        its Maximum)
``StoreErrors``                 ConnectorId, Kind       1 per store failure (``auth`` |
                                                        ``unavailable`` | ``not_found`` |
                                                        ``invalid``)
``ReadRangeRequests``           ConnectorId, Outcome    1 per read (``ok`` | ``failed``)
``ReadRangeDurationMs``         ConnectorId             the read's duration
``DerivedAssetsRegistered``     ConnectorId             derived assets newly created
``AnalysisWindowsAnnounced``    ConnectorId             windows the assets service
                                                        announced from the timeline write
``Ticks``                       ConnectorId             1 per tick
``TickFanoutFailures``          ConnectorId             observes the tick failed to start
``CutsWritten``                 ConnectorId             derived assets whose store copy was
                                                        completed (``create_derived_asset_
                                                        sources``)
``CutSegmentsRegistered``       ConnectorId             segments added to store copies
``CutWriteFailures``            ConnectorId, Kind       1 per failed store-copy step, by
                                                        kind (:data:`CUT_WRITE_FAILURE_KINDS`)
``CutsDeleted``                 ConnectorId             store copies deleted after a purge
``CutGapSeconds``               ConnectorId             seconds of a cut's range the origin
                                                        no longer held when it was copied
``WebhookDeliveries``           ConnectorId, Outcome    1 per request on a connector
                                                        endpoint (``accepted`` |
                                                        ``rejected`` | ``failed``)
``WebhookVerifyFailures``       ConnectorId             1 per ``401`` on a connector
                                                        endpoint
``WebhookNotifications``        ConnectorId, Kind       1 per hooks-queue message, by kind
                                                        (:data:`NOTIFICATION_KINDS`)
``WebhookNotificationsSkipped`` ConnectorId, Reason     hints not acted on (``covered`` |
                                                        ``spacing`` | ``poll_mode``)
``TamsStoreRequests``           ConnectorId, Mode       store HTTP requests one invocation
                                                        made (``poll`` | ``webhook``)
``WebhookLagSeconds``           ConnectorId             receipt - event time, clamped to
                                                        0-86400 (read its Maximum)
``WebhookStatusRepairs``        ConnectorId, Kind       1 per repair of the store webhook
                                                        (:data:`WEBHOOK_REPAIR_KINDS`)
``WebhookChecks``               ConnectorId, Outcome    1 per ``check`` message (``ok`` |
                                                        ``failed``)
``WebhookRotations``            ConnectorId             1 per completed key rotation
==============================  ======================  ===================================

The five ``Cut*`` metrics are reported only by a worker that declares
``create_derived_asset_sources`` (it copies the derived assets it mints into the remote
store as sources of their own). The ``Webhook*`` and ``TamsStoreRequests`` metrics belong
to webhook-triggered ingest (a type that declares ``notify``): the ingress of the hooks API
reports ``WebhookDeliveries`` and ``WebhookVerifyFailures`` in this namespace with the
connector from its endpoint record, and the worker reports the rest.

Per-source detail (head, last success, consecutive failures, cuts and analysis progress)
is the worker's state row's job: a per-source dimension would grow the metric count with
every source watched.

Emitting never raises: a metric that cannot be written is logged at debug and dropped.
"""

from __future__ import annotations

import json
import logging
import os
import sys
import time
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from typing import Any

logger = logging.getLogger(__name__)

NAMESPACE_ENV = "POWERTOOLS_METRICS_NAMESPACE"
DEFAULT_NAMESPACE = "MediaLake/Connectors"

SOURCE_OBSERVATIONS = "SourceObservations"
OBSERVE_DURATION_MS = "ObserveDurationMs"
SOURCE_HEAD_LAG_SECONDS = "SourceHeadLagSeconds"
STORE_ERRORS = "StoreErrors"
READ_RANGE_REQUESTS = "ReadRangeRequests"
READ_RANGE_DURATION_MS = "ReadRangeDurationMs"
DERIVED_ASSETS_REGISTERED = "DerivedAssetsRegistered"
ANALYSIS_WINDOWS_ANNOUNCED = "AnalysisWindowsAnnounced"
TICKS = "Ticks"
TICK_FANOUT_FAILURES = "TickFanoutFailures"
CUTS_WRITTEN = "CutsWritten"
CUT_SEGMENTS_REGISTERED = "CutSegmentsRegistered"
CUT_WRITE_FAILURES = "CutWriteFailures"
CUTS_DELETED = "CutsDeleted"
CUT_GAP_SECONDS = "CutGapSeconds"
WEBHOOK_DELIVERIES = "WebhookDeliveries"
WEBHOOK_VERIFY_FAILURES = "WebhookVerifyFailures"
WEBHOOK_NOTIFICATIONS = "WebhookNotifications"
WEBHOOK_NOTIFICATIONS_SKIPPED = "WebhookNotificationsSkipped"
TAMS_STORE_REQUESTS = "TamsStoreRequests"
WEBHOOK_LAG_SECONDS = "WebhookLagSeconds"
WEBHOOK_STATUS_REPAIRS = "WebhookStatusRepairs"
WEBHOOK_CHECKS = "WebhookChecks"
WEBHOOK_ROTATIONS = "WebhookRotations"

OUTCOME_OK = "ok"
OUTCOME_FAILED = "failed"
OUTCOMES = frozenset({OUTCOME_OK, OUTCOME_FAILED})

STORE_ERROR_KINDS = frozenset({"auth", "unavailable", "not_found", "invalid"})

#: Why a store-copy step failed (``CutWriteFailures{Kind}``): the write integration is
#: missing or unusable, the store refused the write (403) or is read-only (405), its
#: credentials were refused, it did not answer, it refused segments or the attach, or
#: the deletion after a purge failed.
CUT_WRITE_FAILURE_KINDS = frozenset(
    {
        "integration",
        "forbidden",
        "read_only",
        "auth",
        "unavailable",
        "refused",
        "attach",
        "delete",
        "internal",
    }
)

#: What became of one request on a connector endpoint (``WebhookDeliveries{Outcome}``):
#: queued (``202``), refused before the queue (``401``, ``413``, ``422``, ``429``, ``503``),
#: or not queued for a fault of ours (``500``).
DELIVERY_OUTCOMES = frozenset({"accepted", "rejected", "failed"})

#: What one hooks-queue message was (``WebhookNotifications{Kind}``): a store hint by
#: event, a worker-enqueued ``sweep``, ``check`` or ``rotate``, or a hint that matched
#: no watched source (or named another connector).
NOTIFICATION_KINDS = frozenset(
    {
        "segments_added",
        "segments_deleted",
        "flow",
        "source",
        "sweep",
        "check",
        "rotate",
        "unmatched",
    }
)

#: Why a hint was not acted on (``WebhookNotificationsSkipped{Reason}``): the state
#: already covers it, the source was observed under ``MIN_OBSERVE_SECONDS`` ago, or the
#: worker is polling.
SKIP_REASONS = frozenset({"covered", "spacing", "poll_mode"})

#: The ingest mode a worker invocation ran in (``TamsStoreRequests{Mode}``).
INGEST_MODES = frozenset({"poll", "webhook"})

#: What a ``check`` found and repaired (``WebhookStatusRepairs{Kind}``): the store
#: webhook was gone, in ``error``, ``disabled`` while not paused, or different from the
#: expected configuration; ``unconfigured`` is a tick that found the hooks environment lost.
WEBHOOK_REPAIR_KINDS = frozenset({"missing", "error", "disabled", "drift", "unconfigured"})

#: The bounded values of each metric's dimension: a metric absent here carries none.
_BOUNDED_DIMENSIONS: Mapping[str, tuple[str, frozenset[str]]] = {
    SOURCE_OBSERVATIONS: ("Outcome", OUTCOMES),
    READ_RANGE_REQUESTS: ("Outcome", OUTCOMES),
    STORE_ERRORS: ("Kind", STORE_ERROR_KINDS),
    CUT_WRITE_FAILURES: ("Kind", CUT_WRITE_FAILURE_KINDS),
    WEBHOOK_DELIVERIES: ("Outcome", DELIVERY_OUTCOMES),
    WEBHOOK_NOTIFICATIONS: ("Kind", NOTIFICATION_KINDS),
    WEBHOOK_NOTIFICATIONS_SKIPPED: ("Reason", SKIP_REASONS),
    TAMS_STORE_REQUESTS: ("Mode", INGEST_MODES),
    WEBHOOK_STATUS_REPAIRS: ("Kind", WEBHOOK_REPAIR_KINDS),
    WEBHOOK_CHECKS: ("Outcome", OUTCOMES),
}

#: ``WebhookLagSeconds`` is a measurement only: a clock far off either way is clamped.
MAX_WEBHOOK_LAG_SECONDS = 86_400

#: A worker error code → the store failure kind it is (``StoreErrors{Kind}``). Codes not
#: listed are not the store's (the platform, the source's settings, media not there yet).
STORE_ERROR_KIND_BY_CODE: Mapping[str, str] = {
    "STORE_AUTH_FAILED": "auth",
    "STORE_UNAVAILABLE": "unavailable",
    "STORE_NOT_FOUND": "not_found",
    "SOURCE_NOT_FOUND": "not_found",
    "STORE_RESPONSE_INVALID": "invalid",
}

#: TAI - UTC since 2017-01-01 (no leap second has been announced since).
TAI_UTC_OFFSET_SECONDS = 37

_NANOS = 1_000_000_000


def store_error_kind(code: str | None) -> str | None:
    """The ``StoreErrors`` kind of a worker error code, or None when it is not the store's."""
    return STORE_ERROR_KIND_BY_CODE.get(code or "")


def head_lag_seconds(head_ns: Any, *, clock_kind: str | None, now: datetime) -> float | None:
    """How far the head is behind wall time, read in the source's declared clock.

    ``epoch_utc`` media time is Unix seconds; ``epoch_tai`` is ahead of UTC by
    :data:`TAI_UTC_OFFSET_SECONDS`. Any other clock (or none) has no wall time, so no
    lag. The clock is the connector's declaration: a store that stamps UTC under a TAI
    declaration reads 37 s more lag than it has, which is why the store's own age
    (:func:`store_age_seconds`) is shown beside it.
    """
    if clock_kind not in ("epoch_utc", "epoch_tai"):
        return None
    try:
        head = int(head_ns)
    except (TypeError, ValueError):
        return None
    offset = TAI_UTC_OFFSET_SECONDS if clock_kind == "epoch_tai" else 0
    wall = head / _NANOS - offset
    return round(now.timestamp() - wall, 3)


def store_age_seconds(segments_updated: Any, *, now: datetime) -> float | None:
    """How long ago the store last changed the source's segments, by the store's clock."""
    if not isinstance(segments_updated, str) or not segments_updated:
        return None
    try:
        updated = datetime.fromisoformat(segments_updated.replace("Z", "+00:00"))
    except ValueError:
        return None
    if updated.tzinfo is None:
        updated = updated.replace(tzinfo=UTC)
    return round((now - updated).total_seconds(), 3)


def _write_stdout(line: str) -> None:
    # EMF is a log line: CloudWatch Logs extracts the metric from the function's stdout.
    sys.stdout.write(line + "\n")
    sys.stdout.flush()


class LiveSourceMetrics:
    """The live-source metric set for one connector's worker."""

    def __init__(
        self,
        connector_id: str,
        *,
        namespace: str | None = None,
        write: Callable[[str], None] = _write_stdout,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.connector_id = connector_id
        self.namespace = namespace or os.environ.get(NAMESPACE_ENV) or DEFAULT_NAMESPACE
        self._write = write
        self._clock = clock

    # ---------------------------------------------------------------- the set

    def observation(
        self, *, ok: bool, duration_ms: float, head_lag_seconds: float | None = None
    ) -> None:
        """One observe: its outcome, its duration and, when it succeeded, the head's lag."""
        self._emit(
            {SOURCE_OBSERVATIONS: (1, "Count")},
            Outcome=OUTCOME_OK if ok else OUTCOME_FAILED,
        )
        values: dict[str, tuple[float, str]] = {
            OBSERVE_DURATION_MS: (round(duration_ms, 1), "Milliseconds")
        }
        if ok and head_lag_seconds is not None:
            values[SOURCE_HEAD_LAG_SECONDS] = (head_lag_seconds, "Seconds")
        self._emit(values)

    def store_error(self, code: str | None) -> None:
        """One store failure, by kind; a code that is not the store's is not counted."""
        kind = store_error_kind(code)
        if kind is not None:
            self._emit({STORE_ERRORS: (1, "Count")}, Kind=kind)

    def read_range(self, *, ok: bool, duration_ms: float) -> None:
        self._emit(
            {READ_RANGE_REQUESTS: (1, "Count")},
            Outcome=OUTCOME_OK if ok else OUTCOME_FAILED,
        )
        self._emit({READ_RANGE_DURATION_MS: (round(duration_ms, 1), "Milliseconds")})

    def derived_assets(self, count: int) -> None:
        """Derived assets this observe created (a repeat registration is not one)."""
        if count > 0:
            self._emit({DERIVED_ASSETS_REGISTERED: (count, "Count")})

    def windows_announced(self, count: int) -> None:
        """Analysis windows the assets service announced from this observe's timeline write."""
        if count > 0:
            self._emit({ANALYSIS_WINDOWS_ANNOUNCED: (count, "Count")})

    def tick(self, *, failed: int) -> None:
        """One tick, and how many of its observes could not be started."""
        values: dict[str, tuple[float, str]] = {TICKS: (1, "Count")}
        if failed > 0:
            values[TICK_FANOUT_FAILURES] = (failed, "Count")
        self._emit(values)

    def cuts_written(self, count: int) -> None:
        """Derived assets whose store copy this observe completed."""
        if count > 0:
            self._emit({CUTS_WRITTEN: (count, "Count")})

    def cut_segments_registered(self, count: int) -> None:
        """Segments this observe added to store copies."""
        if count > 0:
            self._emit({CUT_SEGMENTS_REGISTERED: (count, "Count")})

    def cut_write_failure(self, kind: str) -> None:
        """One failed store-copy step; an unknown kind counts as ``internal``."""
        self._emit(
            {CUT_WRITE_FAILURES: (1, "Count")},
            Kind=kind if kind in CUT_WRITE_FAILURE_KINDS else "internal",
        )

    def cuts_deleted(self, count: int = 1) -> None:
        """Store copies deleted after their derived asset was purged."""
        if count > 0:
            self._emit({CUTS_DELETED: (count, "Count")})

    def cut_gap_seconds(self, seconds: float) -> None:
        """Seconds of a cut's range that the origin no longer held when copied."""
        if seconds > 0:
            self._emit({CUT_GAP_SECONDS: (round(seconds, 3), "Seconds")})

    # ------------------------------------------------- webhook-triggered ingest

    def webhook_delivery(self, outcome: str) -> None:
        """One request on a connector endpoint (the ingress), by outcome."""
        self._emit({WEBHOOK_DELIVERIES: (1, "Count")}, Outcome=outcome)

    def webhook_verify_failure(self) -> None:
        """One ``401`` on a connector endpoint (the ingress)."""
        self._emit({WEBHOOK_VERIFY_FAILURES: (1, "Count")})

    def webhook_notification(self, kind: str) -> None:
        """One hooks-queue message, by kind."""
        self._emit({WEBHOOK_NOTIFICATIONS: (1, "Count")}, Kind=kind)

    def notifications_skipped(self, reason: str, count: int = 1) -> None:
        """Hints not acted on, by reason."""
        if count > 0:
            self._emit({WEBHOOK_NOTIFICATIONS_SKIPPED: (count, "Count")}, Reason=reason)

    def store_requests(self, mode: str, count: int) -> None:
        """Store HTTP requests one invocation made, by the mode it ran in."""
        if count > 0:
            self._emit({TAMS_STORE_REQUESTS: (count, "Count")}, Mode=mode)

    def webhook_lag(self, seconds: float) -> None:
        """Receipt minus event time of one hint, clamped to 0-86400 s."""
        clamped = min(max(float(seconds), 0.0), MAX_WEBHOOK_LAG_SECONDS)
        self._emit({WEBHOOK_LAG_SECONDS: (round(clamped, 3), "Seconds")})

    def webhook_repair(self, kind: str) -> None:
        """One repair of the store webhook, by what was wrong."""
        self._emit({WEBHOOK_STATUS_REPAIRS: (1, "Count")}, Kind=kind)

    def webhook_check(self, *, ok: bool) -> None:
        """One ``check`` message, by outcome."""
        self._emit({WEBHOOK_CHECKS: (1, "Count")}, Outcome=OUTCOME_OK if ok else OUTCOME_FAILED)

    def webhook_rotation(self) -> None:
        """One completed key rotation (the store switched to the new key)."""
        self._emit({WEBHOOK_ROTATIONS: (1, "Count")})

    # -------------------------------------------------------------- plumbing

    def document(self, values: Mapping[str, tuple[float, str]], **dimensions: str) -> dict:
        """The EMF document for ``values`` (``{name: (value, unit)}``) on one dimension set.

        Every dimension must be the one its metrics declare (:data:`_BOUNDED_DIMENSIONS`)
        with one of its bounded values, so a caller can never add a per-source series.
        """
        for name, value in dimensions.items():
            for metric in values:
                bounded = _BOUNDED_DIMENSIONS.get(metric)
                if bounded is None or bounded[0] != name or value not in bounded[1]:
                    raise ValueError(f"{name}={value!r} is not a bounded live-source dimension")
        return {
            "_aws": {
                "Timestamp": int(self._clock() * 1000),
                "CloudWatchMetrics": [
                    {
                        "Namespace": self.namespace,
                        "Dimensions": [["ConnectorId", *dimensions]],
                        "Metrics": [
                            {"Name": name, "Unit": unit} for name, (_, unit) in values.items()
                        ],
                    }
                ],
            },
            "ConnectorId": self.connector_id,
            **dimensions,
            **{name: value for name, (value, _) in values.items()},
        }

    def _emit(self, values: Mapping[str, tuple[float, str]], **dimensions: str) -> None:
        try:
            self._write(json.dumps(self.document(values, **dimensions), separators=(",", ":")))
        except Exception:  # a metric never breaks the worker
            logger.debug("Could not emit a live-source metric", exc_info=True)
