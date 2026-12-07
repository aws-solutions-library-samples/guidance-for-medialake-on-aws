"""The one definition of an invocation fact, shared by every domain that runs work.

Sibling of :mod:`shared_utilities.cost`. That module defines what a unit of work
COST; this one defines that the unit of work HAPPENED — its identity, timing,
outcome, attribution and where its logs live. Nothing here talks to AWS, so it is
importable from a pure domain layer.

WHY THIS IS SHARED AND THE STORES ARE NOT
-----------------------------------------
Four surfaces record invocations — Models, Agents, Playback (pipeline executions)
and pipeline Nodes — and each writes into ITS OWN stores: its own OpenSearch
index for the recent window, its own Iceberg export for the long tail. They are
merged downstream by querying each domain's published export, never by reading
another domain's operational store (the rule ``cost.py`` states for cost facts;
it applies identically here).

A view cannot reconcile fields that do not line up, so the fact shape, the id
derivation and the closed vocabularies have to be defined exactly once. That is
this module.

THREE RULES THE MERGE DEPENDS ON
--------------------------------
1. **Deterministic ids.** The same run recorded twice — a Streams redelivery, a
   retried batch — yields the SAME ``invocation_id``, so the idempotent MERGE
   into Iceberg updates in place instead of appending a duplicate. A random uuid
   per delivery is how "one invocation" silently becomes three rows.
2. **Closed status vocabulary.** ``IN_PROGRESS`` and ``SUCCEEDED`` and ``FAILED``
   are distinct downstream, and "we do not know yet" must never render as
   "finished". A free-text status column makes every reader invent its own
   mapping.
3. **Absent is not zero.** An unmeasured quantity is omitted, never coerced to 0.
   A transcription that reports no token count is not a transcription that
   consumed no tokens, and a conformed SUM over a forced zero is wrong in a way
   nobody can see.

WHY TIMESTAMPS ARE REAL TIMESTAMPS HERE
---------------------------------------
``cold_store.py`` forbids ``timestamp`` columns, and that restriction is real —
but it is a property of the ATHENA WRITER it was built for: Athena binds every
value as ``CAST(? AS <type>)`` and Trino's ``CAST(VARCHAR AS TIMESTAMP)`` rejects
both the ``T`` separator and the ``+00:00`` offset that ``datetime.isoformat()``
produces. The invocation path is written by Spark, which writes native temporal
types, so the workaround does not apply.

Two constraints DO survive, and this module enforces the first:
* timestamps are normalised to **millisecond** precision, because Athena reads
  and writes milliseconds only and silently truncates anything finer — so the
  value a reader sees would otherwise differ from the value that was written;
* every partition/key column must be non-empty (see ``natural_key``), because a
  NULL in a MERGE predicate matches nothing and appends instead of updating.

Usage:
    from shared_utilities.invocation import (
        InvocationDomain, InvocationFact, InvocationStatus, LogRef,
    )

    fact = InvocationFact.started(
        tenant_id="t-123",
        domain=InvocationDomain.MODELS,
        scope_id="claude-sonnet-4-5",
        work_id="job-9f2c",
        source_service="models-api",
        started_at="2026-08-29T04:00:00.000+00:00",
    )
    done = fact.completed(
        status=InvocationStatus.SUCCEEDED,
        completed_at="2026-08-29T04:00:12.500+00:00",
        usage={"input_tokens": 1841, "output_tokens": 266},
    )
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

__all__ = [
    "COST_KEYS",
    "COST_PRICED",
    "INVOCATION_FACT_SCHEMA_VERSION",
    "InvocationDomain",
    "InvocationFact",
    "InvocationStatus",
    "LogRef",
    "conformed_cost",
    "make_invocation_id",
    "normalise_timestamp",
]

#: Bumped when a reader must change to understand a fact. Mirrors
#: ``COST_FACT_SCHEMA_VERSION``; the two version independently because a domain
#: can add an invocation field without touching money.
INVOCATION_FACT_SCHEMA_VERSION = "1.0"


class InvocationDomain(StrEnum):
    """Which surface ran the work.

    The discriminator the conformed cross-domain view partitions and filters on,
    and the reason one view can hold a model call beside a pipeline execution
    without a schema fork.
    """

    MODELS = "models"
    AGENTS = "agents"
    PLAYBACK = "playback"
    NODES = "nodes"


class InvocationStatus(StrEnum):
    """Terminal-or-not outcome, as a closed set.

    ``IN_PROGRESS`` is a first-class value rather than a null: a run that has
    started and not finished is a fact worth recording, and the alternative —
    writing nothing until completion — loses every run that dies without ever
    reaching a terminal state, which is exactly the population an operator is
    looking for.

    ``CANCELLED`` is distinct from ``FAILED`` because a user-initiated stop is
    not a defect, and folding the two makes every failure dashboard wrong.
    """

    IN_PROGRESS = "IN_PROGRESS"
    SUCCEEDED = "SUCCEEDED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"

    @property
    def is_terminal(self) -> bool:
        """Whether no further transition is expected."""
        return self is not InvocationStatus.IN_PROGRESS


#: Attribution keys an invocation may carry, deliberately the same vocabulary
#: ``cost.py`` validates for ``caller_context``. Sharing the spelling is what
#: lets the conformed view join an invocation to its cost facts without a
#: translation table — and a divergence here would be invisible until someone
#: tried that join and got nothing.
CALLER_CONTEXT_KEYS = frozenset(
    {
        "agent_id",
        "agent_version",
        "session_id",
        "turn_id",
        "invocation_id",
        "pipeline_id",
        "node_id",
        "execution_id",
        "prompt_id",
        "runtime_arn",
    }
)

#: ISO-8601 with a millisecond field and an explicit offset — the only shape this
#: module emits, so a string round-trips through Spark and Athena unchanged.
_TS = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}[+-]\d{2}:\d{2}$")


@dataclass(frozen=True)
class LogRef:
    """Where an oversized payload or log lives, when it did not fit inline.

    Same shape as the Models domain's ``PayloadRef`` and the Playback journal
    pointer, so a reader that can follow one can follow all three. Kept as a
    reference rather than a blob because DynamoDB caps an item at 400 KB and an
    OpenSearch document that carried a multi-megabyte payload would make the
    recent-window index unusable for the search it exists to serve.
    """

    bucket: str
    key: str
    size_bytes: int
    content_type: str = "application/json"

    def __post_init__(self) -> None:
        if not self.bucket or not self.key:
            raise ValueError("logRef requires both bucket and key — a half-pointer is unreadable")
        if self.size_bytes < 0:
            raise ValueError("logRef size_bytes cannot be negative")

    def as_dict(self) -> dict[str, Any]:
        return {
            "bucket": self.bucket,
            "key": self.key,
            "sizeBytes": self.size_bytes,
            "contentType": self.content_type,
        }


@dataclass(frozen=True)
class InvocationFact:
    """One run of one thing, by one caller, on one tenant.

    Construct through :meth:`started` and then :meth:`completed` rather than
    directly: together they enforce the status/timing pairing that every reader
    depends on (a terminal status always has a ``completed_at``; a non-terminal
    one never does).

    Frozen because a fact is a record of something that happened. A completion
    produces a NEW value via :meth:`completed`, which keeps the mutation explicit
    and makes the before/after both available to a caller that wants to emit an
    event.
    """

    tenant_id: str
    invocation_id: str
    domain: InvocationDomain
    #: The entity this run belongs to — model id, agent id, pipeline id, node id.
    #: Drives "last X for THIS thing", so it is required and non-empty: it is a
    #: partition/filter column, and an empty one silently widens every query.
    scope_id: str
    status: InvocationStatus
    started_at: str
    source_service: str
    completed_at: str | None = None
    correlation_id: str = ""
    #: Measured quantities. ABSENT means not measured; see the module docstring.
    usage: dict[str, Any] = field(default_factory=dict)
    caller_context: dict[str, str] = field(default_factory=dict)
    #: Set only when the run failed, and required in that case: a FAILED fact
    #: with no reason is an alert nobody can action.
    error_code: str = ""
    error_message: str = ""
    log_ref: LogRef | None = None
    #: Domain-specific fields that do not belong in the conformed columns. The
    #: escape hatch that keeps the shared schema stable — but NOT a place for
    #: anything a cross-domain reader needs, which belongs above.
    attributes: dict[str, Any] = field(default_factory=dict)
    #: What the run cost, in the conformed shape ``conformed_cost`` builds. A conformed
    #: column rather than an attribute because BOTH deeper tiers have a dedicated slot for
    #: it (the strict index's ``cost`` object, the cold ``cost`` column) and a list
    #: that shows price per row needs it on every rung. Carried in ``attributes`` it
    #: reached neither, and every recent and archived row rendered as unpriced.
    #: Empty means "no cost recorded", which is NOT the same as free.
    cost: dict[str, str] = field(default_factory=dict)
    schema_version: str = INVOCATION_FACT_SCHEMA_VERSION

    def __post_init__(self) -> None:
        if not self.tenant_id:
            raise ValueError(
                "tenant_id is required — an invocation with no tenant cannot be scoped"
            )
        if not self.scope_id:
            raise ValueError(
                "scope_id is required and must be non-empty: it is a filter and partition "
                "column, and an empty value widens every 'last X' query to the whole tenant"
            )
        if not self.source_service:
            raise ValueError(
                "source_service is required — an unattributed invocation is not useful"
            )
        if not _TS.match(self.started_at):
            raise ValueError(
                f"started_at {self.started_at!r} is not millisecond ISO-8601 with an offset; "
                "use normalise_timestamp()"
            )
        unknown = set(self.caller_context) - CALLER_CONTEXT_KEYS
        if unknown:
            raise ValueError(f"unknown caller_context keys {sorted(unknown)}")
        _validate_cost(self.cost)

        if self.status.is_terminal:
            if not self.completed_at:
                raise ValueError(f"{self.status} invocation must carry completed_at")
            if not _TS.match(self.completed_at):
                raise ValueError(
                    f"completed_at {self.completed_at!r} is not millisecond ISO-8601 with an "
                    "offset; use normalise_timestamp()"
                )
            if self.completed_at < self.started_at:
                raise ValueError("completed_at precedes started_at")
        elif self.completed_at:
            raise ValueError("IN_PROGRESS invocation must not carry completed_at")

        if self.status is InvocationStatus.FAILED and not self.error_code:
            raise ValueError("FAILED invocation must carry an error_code")
        if self.status is not InvocationStatus.FAILED and self.error_code:
            raise ValueError(f"{self.status} invocation must not carry an error_code")

    # -- construction ------------------------------------------------------

    @classmethod
    def started(
        cls,
        *,
        tenant_id: str,
        domain: InvocationDomain,
        scope_id: str,
        source_service: str,
        work_id: str = "",
        attempt: str = "",
        invocation_id: str = "",
        started_at: str = "",
        correlation_id: str = "",
        caller_context: dict[str, str] | None = None,
        usage: dict[str, Any] | None = None,
        attributes: dict[str, Any] | None = None,
        log_ref: LogRef | None = None,
        cost: dict[str, str] | None = None,
    ) -> InvocationFact:
        """A run that has begun and not yet finished.

        Supply ``invocation_id`` when the domain already has a stable id for the
        run (a job id, an execution id) — that is the common case and the best
        one, because the domain's id is the same id its own store and its events
        use. Otherwise pass ``work_id`` (plus ``attempt`` for a retry that must
        be distinguishable) and one is derived deterministically.
        """
        return cls(
            tenant_id=tenant_id,
            invocation_id=invocation_id
            or make_invocation_id(
                tenant_id=tenant_id, domain=domain, work_id=work_id, attempt=attempt
            ),
            domain=domain,
            scope_id=scope_id,
            status=InvocationStatus.IN_PROGRESS,
            started_at=normalise_timestamp(started_at) if started_at else _utc_now(),
            source_service=source_service,
            correlation_id=correlation_id,
            usage=dict(usage or {}),
            caller_context=dict(caller_context or {}),
            attributes=dict(attributes or {}),
            log_ref=log_ref,
            cost=dict(cost or {}),
        )

    def completed(
        self,
        *,
        status: InvocationStatus,
        completed_at: str = "",
        usage: dict[str, Any] | None = None,
        error_code: str = "",
        error_message: str = "",
        log_ref: LogRef | None = None,
        attributes: dict[str, Any] | None = None,
        cost: dict[str, str] | None = None,
    ) -> InvocationFact:
        """The same run, in a terminal state, as a new value.

        ``usage`` and ``attributes`` MERGE into what the started fact carried
        rather than replacing it: the completion usually knows only what it just
        measured, and a replace would drop whatever the start recorded. Passing a
        key again overwrites that key, which is the expected refinement.
        """
        if not status.is_terminal:
            raise ValueError(f"{status} is not a terminal status")
        return replace(
            self,
            status=status,
            completed_at=normalise_timestamp(completed_at) if completed_at else _utc_now(),
            usage={**self.usage, **(usage or {})},
            attributes={**self.attributes, **(attributes or {})},
            # Replaced, not merged: a cost is one priced answer, and mixing the keys of
            # two (one priced, one unpriced) would describe neither.
            cost=dict(cost) if cost is not None else dict(self.cost),
            error_code=error_code,
            error_message=error_message,
            log_ref=log_ref if log_ref is not None else self.log_ref,
        )

    # -- projection --------------------------------------------------------

    def natural_key(self) -> dict[str, str]:
        """The MERGE predicate for the cold export.

        ``(tenant_id, domain, invocation_id)`` — every part non-empty by
        construction, because a NULL or empty value in a MERGE predicate matches
        no row and therefore APPENDS on every redelivery instead of updating in
        place. ``domain`` is included so two surfaces cannot collide on a shared
        id, and so the predicate matches the partition layout.
        """
        return {
            "tenant_id": self.tenant_id,
            "domain": self.domain.value,
            "invocation_id": self.invocation_id,
        }

    def as_row(self) -> dict[str, Any]:
        """Flat projection for the cold export and the search index.

        One projection for both tiers on purpose: a field that exists in the
        index but not the export is a field the archive fallback silently cannot
        filter on, which surfaces as "search works until the record is old".
        Empty values are omitted so a column added later reads as NULL rather
        than as the string ``""``.
        """
        row: dict[str, Any] = {
            **self.natural_key(),
            "scope_id": self.scope_id,
            "status": self.status.value,
            "started_at": self.started_at,
            "source_service": self.source_service,
            "schema_version": self.schema_version,
        }
        if self.completed_at:
            row["completed_at"] = self.completed_at
            row["duration_ms"] = self.duration_ms
        if self.correlation_id:
            row["correlation_id"] = self.correlation_id
        if self.error_code:
            row["error_code"] = self.error_code
        if self.error_message:
            row["error_message"] = self.error_message
        if self.usage:
            row["usage"] = dict(self.usage)
        if self.caller_context:
            row["caller_context"] = dict(self.caller_context)
        if self.attributes:
            row["attributes"] = dict(self.attributes)
        if self.cost:
            row["cost"] = dict(self.cost)
        if self.log_ref is not None:
            row["log_ref"] = self.log_ref.as_dict()
        return row

    @property
    def duration_ms(self) -> int | None:
        """Wall-clock duration, or None while the run is in progress.

        Derived rather than stored: a stored duration that disagrees with its own
        timestamps is a bug with two possible truths, and the readers that sort
        by duration can sort by a derived column just as well.
        """
        if not self.completed_at:
            return None
        start = datetime.fromisoformat(self.started_at)
        end = datetime.fromisoformat(self.completed_at)
        return int((end - start).total_seconds() * 1000)


def make_invocation_id(
    *,
    tenant_id: str,
    domain: InvocationDomain | str,
    work_id: str,
    attempt: str = "",
) -> str:
    """Deterministic id for one run of one unit of work.

    The same run recorded twice produces the same id, so an at-least-once
    redelivery MERGEs in place rather than appending. Mirrors
    ``cost.make_fact_id`` — same length-prefixed canonicalisation, same 32-hex
    output — so the two id spaces behave identically and neither can collide
    across tenants.

    Args:
        tenant_id: Owning tenant. Part of the hash, so reused work ids in
            different tenants cannot collide.
        domain: Which surface ran it; keeps two surfaces from colliding on a
            shared work id.
        work_id: The unit of work — a job id, an execution id, a session turn.
        attempt: Distinguishes deliberate re-runs of the SAME work that must be
            separate rows. Omit for the usual case, where a retry of one logical
            run should collapse onto one row.
    """
    if not tenant_id:
        raise ValueError("tenant_id is required for a deterministic invocation_id")
    if not work_id:
        raise ValueError(
            "work_id is required for a deterministic invocation_id — pass the domain's own "
            "stable id for the run, or an explicit invocation_id"
        )
    dom = domain.value if isinstance(domain, InvocationDomain) else str(domain)
    # Length-prefixed via a separator that cannot occur in an id, so ("a","bc")
    # and ("ab","c") cannot hash alike.
    canonical = "\x1f".join((tenant_id, dom, work_id, attempt))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:32]


def normalise_timestamp(value: str | datetime) -> str:
    """Coerce to millisecond ISO-8601 with an explicit offset.

    Athena reads and writes millisecond precision only and truncates anything
    finer without complaint, so a microsecond value written by one domain would
    not equal the value a reader gets back. Normalising at the contract boundary
    means every tier agrees on the same instant, and equality/ordering hold
    across the hot and cold tiers.

    A naive datetime is treated as UTC rather than rejected: every producer in
    this platform works in UTC, and rejecting it would turn a benign omission
    into a dropped record on the write path.
    """
    moment = datetime.fromisoformat(value) if isinstance(value, str) else value
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    millis = moment.microsecond // 1000
    return moment.replace(microsecond=millis * 1000).isoformat(timespec="milliseconds")


def _utc_now() -> str:
    return normalise_timestamp(datetime.now(UTC))


#: Conformed usage quantity names.
#:
#: One vocabulary, snake_case, matching the cold schema and the OpenSearch mapping. It has
#: to be conformed for the same reason the status vocabulary does: the index is
#: ``dynamic: strict``, so a domain-specific spelling is not a mis-mapped field but a
#: REJECTED write — the fast tier silently stops receiving invocations while the durable
#: export keeps them.
#:
#: The domains genuinely disagree today. The Models service names its quantities
#: ``inputTokens`` (see ``models/domain/cost-units.ts``); the Agents service names them
#: ``input_tokens``. Letting either spelling through unmapped is what made a REAL model
#: invocation unindexable while synthetic snake_case test data passed.
USAGE_KEY_ALIASES: dict[str, str] = {
    "inputTokens": "input_tokens",
    "outputTokens": "output_tokens",
    "totalTokens": "total_tokens",
    "speechInputTokens": "speech_input_tokens",
    "speechOutputTokens": "speech_output_tokens",
    "cacheReadTokens": "cache_read_tokens",
    "cacheWriteTokens": "cache_write_tokens",
    # Every remaining Models billing unit (models/domain/cost-units.ts USAGE_UNITS). Kept
    # as distinct quantities rather than collapsed into one "seconds": audio, video and
    # compute seconds are billed at different rates, so summing them is meaningless.
    # Missing these was measured, not hypothetical: on a fresh deployment the first real
    # audio invocation's `audioSeconds` was rejected by the strict index, and because the
    # indexer retries a rejected batch, the whole Models warm tier stalled behind it.
    "audioSeconds": "audio_seconds",
    "videoSeconds": "video_seconds",
    "computeSeconds": "compute_seconds",
    "inferenceSteps": "inference_steps",
    "sizeBytes": "size_bytes",
    "contentType": "content_type",
}

#: Usage quantities whose conformed name equals the domain's own spelling, so they need no
#: alias but must still be declared in the strict index mapping.
USAGE_PASSTHROUGH_KEYS: frozenset[str] = frozenset(
    {"images", "megapixels", "characters", "outputs", "requests"}
)


#: ``cost.status`` for a run whose amount is complete. Anything else is the reason it is
#: not (``PRICING_UNAVAILABLE``, ``PARTIALLY_PRICED``, ...), so a reader can exclude unpriced
#: runs from a total instead of summing them as zero.
COST_PRICED = "PRICED"

#: The only keys a conformed cost carries. Exactly the strict index mapping's ``cost``
#: object: a key outside it is a REJECTED document, not an ignored field.
COST_KEYS: frozenset[str] = frozenset({"total_cost", "currency", "status"})

_DECIMAL = re.compile(r"^-?\d+(\.\d+)?([eE][-+]?\d+)?$")


def conformed_cost(
    total_cost: Any, currency: str | None = None, *, unpriced_reason: str = ""
) -> dict[str, str]:
    """Build the conformed cost for one run, or ``{}`` when nothing was recorded.

    The amount stays a decimal STRING (shared_utilities.cost's first rule: money never
    goes through a float). A run with no amount but a reason is still recorded, because
    "could not be priced, and here is why" is information; a run with neither is not.
    """
    reason = str(unpriced_reason or "").strip()
    if total_cost is None or total_cost == "":
        return {"currency": str(currency or "USD"), "status": reason} if reason else {}
    return {
        "total_cost": str(total_cost),
        "currency": str(currency or "USD"),
        "status": reason or COST_PRICED,
    }


def _validate_cost(cost: dict[str, str]) -> None:
    if not cost:
        return
    unknown = set(cost) - COST_KEYS
    if unknown:
        raise ValueError(
            f"unknown cost keys {sorted(unknown)}; the strict index rejects them - "
            "build the cost with conformed_cost()"
        )
    if not cost.get("status"):
        raise ValueError("cost must carry a status (PRICED or the reason it is not)")
    amount = cost.get("total_cost")
    if amount is not None and not _DECIMAL.match(str(amount)):
        raise ValueError(f"cost.total_cost {amount!r} is not a decimal string")


def normalise_usage_keys(usage: dict[str, Any]) -> dict[str, Any]:
    """Rename domain-specific usage keys onto the conformed vocabulary.

    Unknown keys pass through unchanged rather than being dropped: a domain that measures
    something new should reach the cold export, where the schema decides whether to keep
    it. Only the INDEX is strict, and the index mapping is the thing this alignment exists
    to satisfy.
    """
    return {USAGE_KEY_ALIASES.get(key, key): value for key, value in usage.items()}


#: A domain's stored status/outcome vocabulary onto the conformed one.
#:
#: Lives here rather than in a worker because BOTH the projector and the API need it: the
#: projector maps records for the deeper tiers, and the hot tier returns the domain's own
#: rows and has to conform them on the way out, or the same invocation reads ``completed``
#: on one rung and ``SUCCEEDED`` on the next. A caller filtering on status then silently
#: matches nothing on whichever rung it lands on first.
#:
#: It cannot live in the worker: the API Lambda does not bundle the worker package, so
#: importing it there fails at runtime — and in tests, which is how that was caught.
_OUTCOME_TO_STATUS = {
    "success": InvocationStatus.SUCCEEDED,
    "succeeded": InvocationStatus.SUCCEEDED,
    # A timed-out invocation did not do what it was asked. Collapsed rather than becoming a
    # fourth conformed status only one domain emits, which every cross-domain reader would
    # then have to learn. Callers that need the distinction read the original from
    # ``attributes.outcome``.
    "timeout": InvocationStatus.FAILED,
    "error": InvocationStatus.FAILED,
    "failed": InvocationStatus.FAILED,
    "cancelled": InvocationStatus.CANCELLED,
}

_LIFECYCLE_TO_STATUS = {
    "in_progress": InvocationStatus.IN_PROGRESS,
    "running": InvocationStatus.IN_PROGRESS,
    "completed": InvocationStatus.SUCCEEDED,
    "failed": InvocationStatus.FAILED,
    "timeout": InvocationStatus.FAILED,
    "cancelled": InvocationStatus.CANCELLED,
}


def derive_status(*, lifecycle: str = "", outcome: str = "") -> InvocationStatus:
    """Conform a domain's status, preferring an explicit outcome over the lifecycle.

    Outcome wins when present, because it is the more specific statement: a record can be
    ``completed`` with an ``error`` outcome, and reporting that as SUCCEEDED would make a
    failure invisible to every reader that filters on status.

    Falls back to IN_PROGRESS when neither is recognised — "we do not know that this
    finished" is the honest reading, and it keeps the row visible to a status filter rather
    than carrying a value no filter matches.
    """
    resolved = _OUTCOME_TO_STATUS.get(str(outcome or "").lower())
    if resolved is not None:
        return resolved
    return _LIFECYCLE_TO_STATUS.get(str(lifecycle or "").lower(), InvocationStatus.IN_PROGRESS)
