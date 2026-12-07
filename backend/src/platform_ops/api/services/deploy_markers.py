"""Timeline markers: what changed, and when an alarm fired.

This is the piece that makes the timeline worth more than the CloudWatch console.
CloudWatch plots one metric over time; it cannot show 25 services' derived health
on a shared axis with a deploy marker on it. When ``entities`` turns red at 14:02,
a stack update landed at 14:01 and ``assets`` degrades at 14:03, the diagnosis is
finished before anything else is opened — and the marker is what supplies the
middle term.

Two sources, both read-only:

* ``cloudformation:DescribeStackEvents`` — stack update start/finish per stack.
  Deploys are the single most common cause of a step change in health, so they are
  the markers worth having even though they are the most expensive to collect.
* ``cloudwatch:DescribeAlarmHistory`` — alarm state transitions. These are the
  same signals the alarm topic pushes, rendered on the axis so the page and
  the pager agree about when something started.

Cached for five minutes. Both sources are pure history: an event that happened at
14:01 will still have happened at 14:01 on the next refresh, so re-reading them on
every press buys nothing and both APIs are aggressively throttled.

Neither source is allowed to fail the request. Markers are annotation, not
content; a timeline with no markers is still the answer to "what is wrong and when
did it start", and returning a 500 because a history API throttled would trade the
whole page for a decoration.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime
from typing import Any, ClassVar

import boto3
from aws_lambda_powertools import Logger
from botocore.config import Config

logger = Logger(child=True)

#: Client-side adaptive rate limiting for the history APIs. CloudFormation
#: throttles DescribeStackEvents bursts hard, and the SDK's default backoff turns
#: one throttled call into multi-second sleeps — observed at nearly nine seconds
#: for a single stack. Adaptive mode paces the client to the measured rate instead
#: of slamming into the limit and sleeping; capped attempts keep the worst case
#: bounded, and a stack that still fails degrades to no markers for that stack.
_HISTORY_RETRIES = Config(retries={"mode": "adaptive", "max_attempts": 3})

__all__ = [
    "MARKER_CACHE_TTL_SECONDS",
    "MARKER_KIND_ALARM",
    "MARKER_KIND_DEPLOY",
    "MAX_ALARM_ITEMS",
    "MAX_STACK_EVENTS",
    "Marker",
    "MarkerService",
]

MARKER_KIND_DEPLOY = "deploy"
MARKER_KIND_ALARM = "alarm"

#: History does not change, so a longer TTL than the metric cache.
MARKER_CACHE_TTL_SECONDS = 300

#: ``DescribeStackEvents`` returns newest-first and pages without limit. A stack
#: with a long history would otherwise page for the whole request budget to find
#: events that are all outside the window anyway.
MAX_STACK_EVENTS = 200

#: Ceiling on alarm-history records. A flapping alarm can produce hundreds of
#: transitions in an hour, and past a couple of dozen the marker layer is
#: unreadable regardless.
MAX_ALARM_ITEMS = 100

#: Parallel per-stack ``DescribeStackEvents`` reads. This deployment runs ~45
#: stacks; read serially at a few hundred milliseconds each, the marker layer
#: alone took 15-25 seconds — the single largest share of the timeline request.
#: Bounded so the fan-out cannot trip CloudFormation's throttling on a wide
#: deployment; a throttled stack degrades to no markers for that stack anyway.
STACK_EVENTS_CONCURRENCY = 8

#: Ceiling on stacks whose event history is remembered between requests. One entry
#: per stack in the deployment (~45 here); the bound only matters if stack names
#: churn, and the oldest entry is dropped first.
MAX_CACHED_STACKS = 256

#: Cache-key granularity for the request window, in seconds. The window's end is
#: "now" to the microsecond, so using it verbatim minted a fresh key per request
#: and the five-minute cache never hit once. History does not change; two requests
#: in the same minute can share an answer.
_CACHE_KEY_QUANTUM_SECONDS = 60

#: The resource-status values that mean "a deployment happened here". Deliberately
#: not ``*_IN_PROGRESS`` for every resource — one stack update emits an event per
#: resource, and marking all of them would bury the axis under a hundred identical
#: markers for a single deploy.
_STACK_MARKER_STATUSES = {
    "CREATE_COMPLETE",
    "UPDATE_COMPLETE",
    "UPDATE_ROLLBACK_COMPLETE",
    "ROLLBACK_COMPLETE",
    "DELETE_COMPLETE",
}


@dataclass(frozen=True, slots=True)
class Marker:
    """One point-in-time annotation on the timeline.

    Attributes:
        kind: ``deploy`` or ``alarm``.
        at: ISO-8601 UTC timestamp.
        label: Short operator-facing label (a stack or alarm name).
        detail: The status or state transition that produced the marker.
        subject: The domain the marker belongs to, so the UI can link it to that
            service's row. Alarms are attributed by their ``medialake:domain`` tag
            (every alarm in the app carries one), resolved by the injected
            ``alarm_subject``. Left empty for deploys: ``<prefix>-dev-AssetServiceStack``
            → ``assets`` is not derivable by string manipulation, and a wrong
            attribution is worse than none — it would point an operator at the wrong
            service mid-incident. Empty also for an alarm that belongs to no service
            (build plumbing); an unattributed marker still aligns with the time axis.
    """

    kind: str
    at: str
    label: str
    detail: str = ""
    subject: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "at": self.at,
            "label": self.label,
            "detail": self.detail,
            "subject": self.subject,
        }


@dataclass(frozen=True, slots=True)
class _StackSummary:
    """What ``list_stacks`` says about one stack: enough to know if it changed."""

    name: str
    changed: datetime | None
    status: str

    @property
    def version(self) -> tuple[datetime | None, str]:
        return (self.changed, self.status)


@dataclass(frozen=True, slots=True)
class _StackEntry:
    """A stack's deploy markers as last read, and the stack version they describe."""

    version: tuple[datetime | None, str]
    markers: list[Marker]
    #: Events older than this were not read; a window reaching past it re-reads.
    covered_from: datetime
    #: The read reached the stack's first event, so it answers any window.
    complete: bool


def _within(marker: Marker, start: datetime, end: datetime) -> bool:
    at = datetime.fromisoformat(marker.at.replace("Z", "+00:00"))
    return start <= at <= end


def _iso(value: Any) -> str:
    if isinstance(value, datetime):
        return value.isoformat().replace("+00:00", "Z")
    return str(value)


class MarkerService:
    """Collects deploy and alarm markers for a time window.

    Args:
        resource_prefix: Deployment resource prefix.
        environment: Deployment environment name.
        region: Region for the lazily built clients.
        cloudformation_client: Injectable for tests.
        cloudwatch_client: Injectable for tests.
        alarm_subject: Maps an alarm name to the domain whose row it belongs to, or
            ``""``. Injected rather than built here so the marker layer does not
            take a second, independently cached copy of the tag inventory the health
            composer already holds.
    """

    _cache: ClassVar[dict[tuple, tuple[float, list[Marker]]]] = {}

    #: Per-stack deploy markers, valid until the stack changes. See
    #: :meth:`_cached_stack_markers`.
    _stack_cache: ClassVar[dict[str, _StackEntry]] = {}

    def __init__(
        self,
        *,
        resource_prefix: str = "",
        environment: str = "",
        region: str | None = None,
        cloudformation_client: Any = None,
        cloudwatch_client: Any = None,
        alarm_subject: Callable[[str], str] | None = None,
    ) -> None:
        self._resource_prefix = resource_prefix
        self._environment = environment
        self._region = region
        self._cfn = cloudformation_client
        self._cw = cloudwatch_client
        self._alarm_subject = alarm_subject

    @property
    def cloudformation(self) -> Any:
        if self._cfn is None:
            # A private Session rather than the process default: markers are
            # collected concurrently with the health composition, and the default
            # session is not safe to construct clients from across threads. The
            # *client* is thread-safe once built, which is what the per-stack
            # fan-out relies on.
            self._cfn = boto3.session.Session().client(
                "cloudformation", region_name=self._region, config=_HISTORY_RETRIES
            )
        return self._cfn

    @property
    def cloudwatch(self) -> Any:
        if self._cw is None:
            self._cw = boto3.session.Session().client(
                "cloudwatch", region_name=self._region, config=_HISTORY_RETRIES
            )
        return self._cw

    @classmethod
    def clear_cache(cls) -> None:
        """Drop cached markers (test hook / manual invalidation)."""
        cls._cache.clear()
        cls._stack_cache.clear()

    @property
    def stack_prefix(self) -> str:
        """``{prefix}-{env}-`` — the filter that ignores other deployments' stacks."""
        if not (self._resource_prefix and self._environment):
            return ""
        return f"{self._resource_prefix}-{self._environment}-"

    def markers(self, start: datetime, end: datetime) -> list[Marker]:
        """Every marker in ``[start, end]``, deploys and alarms combined.

        Sorted by timestamp so the UI can lay them out in one pass, and so two
        markers a second apart render in the order they happened.
        """
        markers = [*self.deploy_markers(start, end), *self.alarm_markers(start, end)]
        markers.sort(key=lambda marker: marker.at)
        return markers

    def alarm_markers(self, start: datetime, end: datetime) -> list[Marker]:
        """Alarm transitions only — one ``DescribeAlarmHistory`` call, sub-second.

        Served separately from deploys so the alarms an operator is looking for are
        not held behind the per-stack CloudFormation walk (measured at ~0.5s against
        ~15s on a day with 46 deployed stacks).
        """
        return self._cached(MARKER_KIND_ALARM, start, end, self._alarm_markers)

    def deploy_markers(self, start: datetime, end: datetime) -> list[Marker]:
        """Stack deploy completions only."""
        return self._cached(MARKER_KIND_DEPLOY, start, end, self._deploy_markers)

    def _cached(
        self,
        kind: str,
        start: datetime,
        end: datetime,
        fetch: Callable[[datetime, datetime], list[Marker]],
    ) -> list[Marker]:
        # Quantized, or the cache never hits: `end` is "now" to the microsecond,
        # so the verbatim timestamps minted a fresh key on every request.
        cache_key = (
            kind,
            self.stack_prefix,
            int(start.timestamp()) // _CACHE_KEY_QUANTUM_SECONDS,
            int(end.timestamp()) // _CACHE_KEY_QUANTUM_SECONDS,
        )
        cached = self._cache_get(cache_key)
        if cached is not None:
            return cached
        markers = sorted(fetch(start, end), key=lambda marker: marker.at)
        self._cache_put(cache_key, markers)
        return markers

    # -- deploys ----------------------------------------------------------

    def _deploy_markers(self, start: datetime, end: datetime) -> list[Marker]:
        """Stack-level completion events for this deployment's stacks.

        Only the *stack's own* events are kept — an ``AWS::CloudFormation::Stack``
        resource type whose logical id is the stack itself. A stack update emits one
        event per resource it touched, so keeping all of them would put a hundred
        markers on the axis for one deploy and hide the thing they were meant to
        explain.
        """
        prefix = self.stack_prefix
        if not prefix:
            return []

        try:
            stacks = self._deployment_stacks(prefix, start)
        except Exception as exc:  # noqa: BLE001 - annotation only, never fatal
            logger.warning("Could not list stacks for deploy markers", extra={"error": str(exc)})
            return []
        if not stacks:
            return []

        # In parallel, because this is a call per stack and the deployment has
        # dozens: read serially this loop alone took most of the timeline request.
        # Touch the lazy client property first so its construction happens once,
        # on this thread, rather than racing in the pool.
        client = self.cloudformation  # noqa: F841 - forces construction pre-fan-out

        markers: list[Marker] = []
        # Stacks whose remembered history still answers this window cost nothing;
        # only the ones deployed (or never read) since then go to CloudFormation.
        to_read: list[_StackSummary] = []
        for summary in stacks:
            cached = self._cached_stack_markers(summary, start, end)
            if cached is None:
                to_read.append(summary)
            else:
                markers.extend(cached)
        if not to_read:
            return markers

        workers = min(STACK_EVENTS_CONCURRENCY, len(to_read))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            for summary, (stack_markers, covered_from, complete) in zip(
                to_read,
                pool.map(lambda item: self._stack_markers(item.name, start, end), to_read),
                strict=True,
            ):
                self._remember_stack(summary, stack_markers, covered_from, complete)
                markers.extend(m for m in stack_markers if _within(m, start, end))
        return markers

    def _cached_stack_markers(
        self, summary: _StackSummary, start: datetime, end: datetime
    ) -> list[Marker] | None:
        """A stack's remembered markers for ``[start, end]``, or ``None`` to re-read.

        Valid while ``list_stacks`` reports the same change time and status: a stack
        that has not been deployed again has no new events, so its history is
        exactly what was read last time. Without this every page load re-walked the
        event history of every stack changed in the window — 46 on a busy day —
        and CloudFormation's throttling made that ~15 seconds.

        The entry covers events back to ``covered_from``; a request reaching further
        back (a wider window, or a zoom into older time) re-reads.
        """
        if summary.changed is None:
            return None
        entry = type(self)._stack_cache.get(summary.name)
        if entry is None or entry.version != summary.version:
            return None
        if not entry.complete and start < entry.covered_from:
            return None
        return [m for m in entry.markers if _within(m, start, end)]

    def _remember_stack(
        self,
        summary: _StackSummary,
        markers: list[Marker],
        covered_from: datetime,
        complete: bool,
    ) -> None:
        if summary.changed is None:
            return
        cache = type(self)._stack_cache
        cache.pop(summary.name, None)
        while len(cache) >= MAX_CACHED_STACKS:
            cache.pop(next(iter(cache)))
        cache[summary.name] = _StackEntry(
            version=summary.version,
            markers=markers,
            covered_from=covered_from,
            complete=complete,
        )

    def _deployment_stacks(self, prefix: str, start: datetime) -> list[_StackSummary]:
        """Stacks that could have a marker in the window: changed at or after ``start``.

        ``list_stacks`` already carries ``LastUpdatedTime`` (creation time for a
        stack never updated), so a stack that has not changed since the window
        opened cannot contribute an event and needs no ``DescribeStackEvents`` call
        at all. Without this filter every request read event history for all ~45
        stacks; CloudFormation throttled the burst, and its SDK-level retries —
        observed at up to ten seconds for one stack — were the timeline's real
        latency, surviving even a widened fan-out.
        """
        names: list[_StackSummary] = []
        paginator = self.cloudformation.get_paginator("list_stacks")
        for page in paginator.paginate(
            StackStatusFilter=[
                "CREATE_COMPLETE",
                "UPDATE_COMPLETE",
                "UPDATE_ROLLBACK_COMPLETE",
                "ROLLBACK_COMPLETE",
                "UPDATE_IN_PROGRESS",
                "CREATE_IN_PROGRESS",
            ]
        ):
            for summary in page.get("StackSummaries", []):
                name = summary.get("StackName", "")
                if not name.startswith(prefix):
                    continue
                changed = summary.get("LastUpdatedTime") or summary.get("CreationTime")
                if isinstance(changed, datetime) and changed < start:
                    continue
                names.append(
                    _StackSummary(
                        name=name,
                        changed=changed if isinstance(changed, datetime) else None,
                        status=summary.get("StackStatus", ""),
                    )
                )
        return names

    def _stack_markers(
        self, stack_name: str, start: datetime, end: datetime
    ) -> tuple[list[Marker], datetime, bool]:
        """Completion events for one stack, bounded by :data:`MAX_STACK_EVENTS`.

        Returns ``(markers, covered_from, complete)``: the markers at or after
        ``covered_from``, which is how far back the read reached — ``start``, or the
        last event seen if the event cap cut it short — and whether the read reached
        the very first event, in which case it answers any window. A failed read
        covers nothing, so it is never remembered as "no deploys".
        """
        markers: list[Marker] = []
        seen = 0
        oldest = end

        try:
            paginator = self.cloudformation.get_paginator("describe_stack_events")
            for page in paginator.paginate(StackName=stack_name):
                for event in page.get("StackEvents", []):
                    seen += 1
                    if seen > MAX_STACK_EVENTS:
                        return markers, oldest, False

                    timestamp = event.get("Timestamp")
                    if not isinstance(timestamp, datetime):
                        continue
                    # Newest-first: once we are older than the window, every
                    # remaining page is too, so stop paging rather than reading a
                    # year of history to find nothing.
                    if timestamp < start:
                        return markers, start, False
                    # Kept even past ``end``: the entry may answer a later window
                    # (a zoom into the past ends early); callers filter by window.
                    oldest = min(oldest, timestamp)

                    if event.get("ResourceType") != "AWS::CloudFormation::Stack":
                        continue
                    status = event.get("ResourceStatus", "")
                    if status not in _STACK_MARKER_STATUSES:
                        continue

                    # No subject: see Marker.subject. A stack name does not map to
                    # a domain by string manipulation, and guessing wrong would
                    # point an operator at the wrong service mid-incident.
                    markers.append(
                        Marker(
                            kind=MARKER_KIND_DEPLOY,
                            at=_iso(timestamp),
                            label=stack_name,
                            detail=status,
                        )
                    )
        except Exception as exc:  # noqa: BLE001 - one stack must not fail the set
            logger.warning(
                "Could not read stack events",
                extra={"stack": stack_name, "error": str(exc)},
            )
            # Covers nothing: ``end`` as the floor makes any later window re-read.
            return markers, end, False
        # Every page read without passing ``start``: the whole history is in hand.
        return markers, start, True

    # -- alarms -----------------------------------------------------------

    def _alarm_markers(self, start: datetime, end: datetime) -> list[Marker]:
        """Alarm state transitions in the window.

        Only transitions *into* ``ALARM`` are marked. A recovery is visible on the
        timeline already — the band goes back to healthy — whereas the onset is the
        moment being looked for, and marking both doubles the marker count for no
        added information.
        """
        try:
            response = self.cloudwatch.describe_alarm_history(
                HistoryItemType="StateUpdate",
                StartDate=start,
                EndDate=end,
                MaxRecords=MAX_ALARM_ITEMS,
                ScanBy="TimestampDescending",
            )
        except Exception as exc:  # noqa: BLE001 - annotation only, never fatal
            logger.warning("Could not read alarm history", extra={"error": str(exc)})
            return []

        prefix = self.stack_prefix
        markers: list[Marker] = []

        for item in response.get("AlarmHistoryItems", []):
            name = item.get("AlarmName", "")
            if prefix and not name.startswith(prefix):
                continue
            summary = item.get("HistorySummary", "")
            if "to ALARM" not in summary:
                continue
            timestamp = item.get("Timestamp")
            markers.append(
                Marker(
                    kind=MARKER_KIND_ALARM,
                    at=_iso(timestamp),
                    label=name,
                    detail=summary,
                    subject=self._subject_for(name),
                )
            )
        return markers

    def _subject_for(self, alarm_name: str) -> str:
        """The alarm's row, or ``""``. Attribution is annotation: a resolver failure
        must cost the link, never the marker."""
        if self._alarm_subject is None:
            return ""
        try:
            return self._alarm_subject(alarm_name) or ""
        except Exception as exc:  # noqa: BLE001 - annotation only, never fatal
            logger.warning(
                "Could not attribute alarm marker", extra={"alarm": alarm_name, "error": str(exc)}
            )
            return ""

    # -- cache ------------------------------------------------------------

    def _cache_get(self, key: tuple) -> list[Marker] | None:
        entry = type(self)._cache.get(key)
        if entry is None:
            return None
        cached_at, value = entry
        if (time.monotonic() - cached_at) > MARKER_CACHE_TTL_SECONDS:
            type(self)._cache.pop(key, None)
            return None
        return value

    def _cache_put(self, key: tuple, value: list[Marker]) -> None:
        type(self)._cache[key] = (time.monotonic(), value)
