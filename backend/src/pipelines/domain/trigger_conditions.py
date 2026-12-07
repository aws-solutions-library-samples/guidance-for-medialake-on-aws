"""Compound trigger state machine — pure Python, no AWS imports.

An ``asset-conditions-trigger`` starts a pipeline for asset A exactly once when
ALL of its declared conditions on A are true, regardless of the order the
constituent events arrive in, and starts it again when a condition advances.

Why a state machine and not a claim
-----------------------------------
The first design wrote an immutable "claim" row before ``StartExecution`` and
dropped any later delivery that found it. That loses work: a transient failure
after the claim leaves no execution and no retry, because the redelivery sees the
claim and acknowledges. It was also not order-independent — two constituent events
arriving concurrently could each read the other's condition as absent, both be
dropped, and nothing would ever retry the join. The requirement is *guaranteed*,
so the state must be durable and every transition must be resumable.

Vocabulary
----------
* A **condition** is one fact about the asset the trigger waits for:
  ``representation`` (a purpose is registered) or ``metadata`` (a namespace is at
  the ``production`` alias).
* An **observation** is one condition seen true at one version, from one event.
  Versions are monotonic per condition; a stale event is recorded and ignored.
* A metadata condition may carry ``where`` predicates on the namespace's
  production values (the same ops as ``metadata-trigger``). The worker attaches
  the values to the observation; the condition counts toward the join only while
  they hold, and a newer observation that satisfies them re-qualifies the asset.
  A condition without ``where`` counts as soon as it is observed.
* The **generation** is the digest of every condition's current observation plus
  the trigger's config fingerprint. It names the start: same generation, same
  execution name, so Step Functions' own uniqueness is the second backstop.
* ``state`` moves ``pending → eligible → pending_start → started``. A newer
  observation on a ``started`` row moves it back to ``eligible`` with a new
  generation (re-run semantics). A start failure leaves ``pending_start`` with an
  expiring lease so the next delivery — or the reconciler — resumes the same start.

Everything here is a pure function over :class:`TriggerState`; the repository
persists rows with an optimistic ``revision`` so two concurrent deliveries
serialise on the conditional put, not on reads.

Metadata-value mode (``metadata-trigger``)
------------------------------------------
The same state machine, one metadata condition, plus three things a namespace
*presence* condition cannot express:

* ``where`` — predicates on the namespace's production VALUES (events carry no
  values, so the worker reads the pinned version and attaches them to the
  observation; this module only evaluates them).
* ``watchFields`` — the fields whose change counts. A re-run that only moves a
  confidence or a model id is not a change.
* ``rerun`` — ``once``: one start per asset, ever; ``on_change``: start again on a
  write that changes a watched field (or newly satisfies ``where``).

Every observation records the watched values it saw, so the next one carries
``previous``/``changed`` relative to what this trigger last saw — the consumer
pipeline is told what changed, which is what lets it clean up the old result.

Explicit starts (Re-run, run group, manual trigger)
---------------------------------------------------
Everything above decides starts that an asset EVENT causes. A start a person or
the API asks for carries no new fact to fold in, so folding it in recorded
nothing and started nothing. :func:`evaluate_explicit_start` decides those from
the asset's current state instead (read by the worker, mapped here by
:func:`observation_from_asset_read`), and never touches the row: the automatic
path's leases, started generation and re-run-on-a-newer-fact are unchanged.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass, field, replace
from enum import StrEnum
from typing import Any

# ---------------------------------------------------------------------------
# Conditions (compiled from the node manifest)
# ---------------------------------------------------------------------------

REPRESENTATION_EVENT_TYPES: tuple[str, ...] = (
    "RepresentationRegistered",
    "RepresentationSuperseded",
)
METADATA_EVENT_TYPES: tuple[str, ...] = (
    "AssetMetadataUpdated",
    "MetadataAliasUpdated",
)

ASSETS_SOURCE = "media-lake.assets"

#: A metadata-value trigger watches the PRODUCTION value, which moves only on an
#: alias move (a production write emits one; so do promote and rollback).
ALIAS_MOVED_EVENT_TYPES: tuple[str, ...] = ("MetadataAliasUpdated",)

#: Trigger modes and re-run policies.
MODE_CONDITIONS = "conditions"
MODE_METADATA_VALUE = "metadata_value"
RERUN_EVERY_VERSION = "every_version"  # asset-conditions-trigger: decision 4
RERUN_ONCE = "once"
RERUN_ON_CHANGE = "on_change"
_RERUN_POLICIES = frozenset({RERUN_ONCE, RERUN_ON_CHANGE})

_PREDICATE_OPS = frozenset(
    {"eq", "ne", "in", "not_in", "gt", "gte", "lt", "lte", "exists", "absent"}
)


@dataclass(frozen=True, slots=True)
class Predicate:
    """One test on a namespace field's production value.

    ``in``/``not_in`` take ``values``; ``exists``/``absent`` take nothing; every
    other op takes ``value``. Numeric comparisons coerce both sides to float and
    are false (never an error) when either side is not a number, so a malformed
    value fails closed rather than starting a run.
    """

    field: str
    op: str
    value: Any = None
    values: tuple[Any, ...] = ()

    @classmethod
    def from_config(cls, raw: dict[str, Any]) -> Predicate:
        fld = str(raw.get("field") or "")
        op = str(raw.get("op") or "eq")
        if not fld:
            raise ValueError("a 'where' predicate needs a 'field'")
        if op not in _PREDICATE_OPS:
            raise ValueError(f"predicate op {op!r} is not one of {sorted(_PREDICATE_OPS)}")
        values = raw.get("values")
        if op in ("in", "not_in"):
            if not isinstance(values, list) or not values:
                raise ValueError(f"predicate on {fld!r}: '{op}' needs a non-empty 'values' list")
            return cls(field=fld, op=op, values=tuple(values))
        if op in ("exists", "absent"):
            return cls(field=fld, op=op)
        if "value" not in raw:
            raise ValueError(f"predicate on {fld!r}: '{op}' needs a 'value'")
        return cls(field=fld, op=op, value=raw.get("value"))

    def holds(self, values: dict[str, Any]) -> bool:
        present = self.field in values and values[self.field] is not None
        if self.op == "exists":
            return present
        if self.op == "absent":
            return not present
        if not present:
            return False
        actual = values[self.field]
        if self.op == "eq":
            return actual == self.value
        if self.op == "ne":
            return actual != self.value
        if self.op == "in":
            return actual in self.values
        if self.op == "not_in":
            return actual not in self.values
        try:
            a, b = float(actual), float(self.value)
        except (TypeError, ValueError):
            return False
        return {"gt": a > b, "gte": a >= b, "lt": a < b, "lte": a <= b}[self.op]

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"field": self.field, "op": self.op}
        if self.op in ("in", "not_in"):
            out["values"] = list(self.values)
        elif self.op not in ("exists", "absent"):
            out["value"] = self.value
        return out


class ConditionKind(StrEnum):
    REPRESENTATION = "representation"
    METADATA = "metadata"


@dataclass(frozen=True, slots=True)
class Condition:
    """One declared condition. ``id`` is author-chosen and stable across redeploys."""

    id: str
    kind: ConditionKind
    # representation
    purposes: tuple[str, ...] = ()
    component_kinds: tuple[str, ...] = ()
    # metadata
    namespace: str = ""
    grain: str = "whole"
    alias: str = "production"
    # metadata only: predicates on the production values (either mode)
    where: tuple[Predicate, ...] = ()
    # metadata-value mode only
    watch_fields: tuple[str, ...] = ()
    alias_moves_only: bool = False

    @property
    def value_fields(self) -> tuple[str, ...]:
        """Every field this condition needs the value of: watched plus predicated."""
        seen: list[str] = list(self.watch_fields)
        for p in self.where:
            if p.field not in seen:
                seen.append(p.field)
        return tuple(seen)

    @classmethod
    def from_config(cls, raw: dict[str, Any]) -> Condition:
        kind = ConditionKind(str(raw.get("kind") or ""))
        cond_id = str(raw.get("id") or "")
        if not cond_id:
            raise ValueError("condition requires a non-empty 'id'")
        if kind is ConditionKind.REPRESENTATION:
            purposes = tuple(str(p) for p in raw.get("purposes") or [] if p)
            if not purposes:
                raise ValueError(f"condition {cond_id!r}: representation needs 'purposes'")
            return cls(
                id=cond_id,
                kind=kind,
                purposes=purposes,
                component_kinds=tuple(str(k) for k in raw.get("componentKinds") or [] if k),
            )
        namespace = str(raw.get("namespace") or "")
        if not namespace:
            raise ValueError(f"condition {cond_id!r}: metadata needs 'namespace'")
        return cls(
            id=cond_id,
            kind=kind,
            namespace=namespace,
            grain=str(raw.get("grain") or "whole"),
            alias=str(raw.get("alias") or "production"),
            where=tuple(Predicate.from_config(p) for p in raw.get("where") or []),
            watch_fields=tuple(str(f) for f in raw.get("watchFields") or [] if f),
            alias_moves_only=bool(raw.get("aliasMovesOnly", False)),
        )

    def event_pattern(self, tenant_id: str) -> dict[str, Any]:
        """The EventBridge rule that delivers this condition's events.

        One rule per condition. Both detail-types a condition can advance on are
        in the same rule because their filterable fields coincide: the two
        representation events both carry ``purposes`` and ``components``, the two
        metadata events both carry ``namespace``/``grain``/``alias``.
        """
        detail: dict[str, Any] = {"tenant_id": [tenant_id]}
        if self.kind is ConditionKind.REPRESENTATION:
            detail["purposes"] = list(self.purposes)
            if self.component_kinds:
                detail["components"] = {"kind": list(self.component_kinds)}
            types: tuple[str, ...] = REPRESENTATION_EVENT_TYPES
        else:
            detail["namespace"] = [self.namespace]
            detail["grain"] = [self.grain]
            detail["alias"] = [self.alias]
            types = ALIAS_MOVED_EVENT_TYPES if self.alias_moves_only else METADATA_EVENT_TYPES
        return {"source": [ASSETS_SOURCE], "detail-type": list(types), "detail": detail}

    def matches(self, event: dict[str, Any]) -> bool:
        """In-worker re-evaluation of :meth:`event_pattern` semantics.

        The rule target carries no rule identity, so the worker must work out
        which condition(s) an event satisfies. Kept deliberately parallel to the
        pattern so the two cannot disagree on what "matches" means.
        """
        if event.get("source") != ASSETS_SOURCE:
            return False
        detail = event.get("detail")
        detail = detail if isinstance(detail, dict) else {}
        detail_type = str(event.get("detail-type") or "")
        if self.kind is ConditionKind.REPRESENTATION:
            if detail_type not in REPRESENTATION_EVENT_TYPES:
                return False
            purposes = detail.get("purposes") or []
            if not any(p in self.purposes for p in purposes):
                return False
            if self.component_kinds:
                kinds = {
                    str(c.get("kind"))
                    for c in (detail.get("components") or [])
                    if isinstance(c, dict)
                }
                if not kinds & set(self.component_kinds):
                    return False
            return True
        allowed = ALIAS_MOVED_EVENT_TYPES if self.alias_moves_only else METADATA_EVENT_TYPES
        if detail_type not in allowed:
            return False
        return (
            str(detail.get("namespace") or "") == self.namespace
            and str(detail.get("grain") or "whole") == self.grain
            and str(detail.get("alias") or "") == self.alias
        )


#: The single condition's id inside a metadata-trigger's compiled spec. Stable: it
#: names the EventBridge rule and keys the observation in every persisted row.
METADATA_TRIGGER_CONDITION_ID = "metadata"


def metadata_trigger_config(node_config: dict[str, Any]) -> dict[str, Any]:
    """A ``metadata-trigger`` node's configuration as the compound-spec config.

    The node is authored flat (``namespace``, ``where``, ``watchFields``, ``rerun``);
    the state machine consumes the compound shape with one metadata condition, so a
    metadata-trigger reuses its durable rows, leases and reconciler unchanged.
    """
    cfg = node_config or {}
    return {
        "mode": MODE_METADATA_VALUE,
        "rerun": str(cfg.get("rerun") or RERUN_ONCE),
        "conditions": [
            {
                "id": METADATA_TRIGGER_CONDITION_ID,
                "kind": "metadata",
                "namespace": str(cfg.get("namespace") or ""),
                "grain": "whole",
                "alias": "production",
                "where": list(cfg.get("where") or []),
                "watchFields": list(cfg.get("watchFields") or []),
            }
        ],
    }


def _fingerprint_condition(c: Condition) -> dict[str, Any]:
    """The condition as it enters the fingerprint.

    The metadata-value fields are omitted at their defaults so every existing
    asset-conditions fingerprint — and therefore every persisted row keyed on it —
    is byte-for-byte what it was before they existed; a changed fingerprint
    discards a row's observations.
    """
    raw = asdict(c)
    for key in ("where", "watch_fields", "alias_moves_only"):
        raw.pop(key, None)
    raw["kind"] = c.kind.value
    if c.where:
        raw["where"] = [p.to_dict() for p in c.where]
    if c.watch_fields:
        raw["watch_fields"] = list(c.watch_fields)
    if c.alias_moves_only:
        raw["alias_moves_only"] = True
    return raw


@dataclass(frozen=True, slots=True)
class TriggerSpec:
    """The compiled trigger: conditions plus pairing rules and identity."""

    trigger_instance_id: str
    conditions: tuple[Condition, ...]
    require_shared_source: bool = False
    mode: str = MODE_CONDITIONS
    rerun: str = RERUN_EVERY_VERSION

    @property
    def is_metadata_value(self) -> bool:
        return self.mode == MODE_METADATA_VALUE

    @classmethod
    def from_config(cls, trigger_instance_id: str, raw: dict[str, Any]) -> TriggerSpec:
        if str(raw.get("mode") or MODE_CONDITIONS) == MODE_METADATA_VALUE:
            return cls._metadata_value(trigger_instance_id, raw)
        conds = tuple(Condition.from_config(c) for c in raw.get("conditions") or [])
        if len(conds) < 2:
            raise ValueError("asset-conditions-trigger needs at least two conditions")
        ids = [c.id for c in conds]
        if len(set(ids)) != len(ids):
            raise ValueError(f"condition ids must be unique, got {ids}")
        pairing = raw.get("pairing") or {}
        return cls(
            trigger_instance_id=trigger_instance_id,
            conditions=conds,
            require_shared_source=bool(pairing.get("requireSharedSource", False)),
        )

    @classmethod
    def _metadata_value(cls, trigger_instance_id: str, raw: dict[str, Any]) -> TriggerSpec:
        conds = [dict(c, kind="metadata", aliasMovesOnly=True) for c in raw.get("conditions") or []]
        if len(conds) != 1:
            raise ValueError("a metadata-trigger watches exactly one namespace")
        cond = Condition.from_config(conds[0])
        if not cond.where and not cond.watch_fields:
            raise ValueError(
                "a metadata-trigger needs 'where' predicates and/or 'watchFields' — without "
                "either it is a presence condition, which asset-conditions-trigger already is"
            )
        rerun = str(raw.get("rerun") or RERUN_ONCE)
        if rerun not in _RERUN_POLICIES:
            raise ValueError(f"rerun must be one of {sorted(_RERUN_POLICIES)}, got {rerun!r}")
        return cls(
            trigger_instance_id=trigger_instance_id,
            conditions=(cond,),
            mode=MODE_METADATA_VALUE,
            rerun=rerun,
        )

    def fingerprint(self) -> str:
        """Hash of the compiled config. A condition change invalidates observations."""
        canonical = json.dumps(
            {
                "trigger": self.trigger_instance_id,
                "conditions": [_fingerprint_condition(c) for c in self.conditions],
                "requireSharedSource": self.require_shared_source,
                # Only metadata-value specs carry these; omitting the defaults keeps
                # every existing asset-conditions fingerprint (and its rows) unchanged.
                **({"mode": self.mode, "rerun": self.rerun} if self.is_metadata_value else {}),
            },
            sort_keys=True,
            separators=(",", ":"),
            default=str,
        )
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    def event_patterns(self, tenant_id: str) -> list[tuple[str, dict[str, Any]]]:
        return [(c.id, c.event_pattern(tenant_id)) for c in self.conditions]


# ---------------------------------------------------------------------------
# Observations
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Observation:
    """One condition seen true at one version."""

    id: str  # representation_id, or the namespace
    #: Metadata conditions: the production MetaVersion number. Representation
    #: conditions: 0 (version ids are opaque; see ``version_id``).
    version: int
    #: Representation conditions: the representation version id the event announced
    #: Empty for metadata conditions.
    version_id: str = ""
    #: Representation conditions: the version id this one superseded, when the event
    #: said (``RepresentationSuperseded.previous_version_id``). What tells a late event
    #: for the replaced version apart from a new one: ids carry no order.
    previous_version_id: str = ""
    content_hash: str = ""
    derived_from: str = ""
    event_id: str = ""
    seen_at: str = ""
    # metadata-value mode: the watched/predicated production values at ``version``,
    # whether ``where`` held, and what changed relative to the previous observation.
    values: dict[str, Any] | None = None
    matched: bool = True
    previous_version: int | None = None
    previous_values: dict[str, Any] | None = None
    changed: tuple[str, ...] = ()

    def is_newer_than(self, other: Observation | None) -> bool:
        if other is None:
            return True
        if self.id != other.id:
            # A different representation under the same purpose is a new fact
            # even at a lower version number (ids are not comparable).
            return True
        if self.version_id or other.version_id:
            # Representation versions have opaque ids. The same id is a repeat; the id
            # the current observation superseded is a late event for replaced bytes;
            # anything else is a version this condition has not seen.
            if self.version_id == other.version_id:
                return False
            return self.version_id != other.previous_version_id
        return self.version > other.version

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "id": self.id,
            "version": self.version,
            "versionId": self.version_id,
            "previousVersionId": self.previous_version_id,
            "contentHash": self.content_hash,
            "derivedFrom": self.derived_from,
            "eventId": self.event_id,
            "seenAt": self.seen_at,
        }
        if self.values is not None:
            # JSON strings, not maps: DynamoDB's resource layer refuses Python floats,
            # and a confidence is exactly a float.
            out["valuesJson"] = json.dumps(self.values, sort_keys=True, default=str)
            out["matched"] = self.matched
            out["changed"] = list(self.changed)
            if self.previous_version is not None:
                out["previousVersion"] = self.previous_version
            if self.previous_values is not None:
                out["previousValuesJson"] = json.dumps(
                    self.previous_values, sort_keys=True, default=str
                )
        return out

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> Observation:
        values_json = raw.get("valuesJson")
        prev_json = raw.get("previousValuesJson")
        prev_version = raw.get("previousVersion")
        return cls(
            id=str(raw.get("id") or ""),
            version=int(raw.get("version") or 0),
            version_id=str(raw.get("versionId") or ""),
            previous_version_id=str(raw.get("previousVersionId") or ""),
            content_hash=str(raw.get("contentHash") or ""),
            derived_from=str(raw.get("derivedFrom") or ""),
            event_id=str(raw.get("eventId") or ""),
            seen_at=str(raw.get("seenAt") or ""),
            values=json.loads(values_json) if values_json else None,
            matched=bool(raw.get("matched", True)),
            previous_version=int(prev_version) if prev_version is not None else None,
            previous_values=json.loads(prev_json) if prev_json else None,
            changed=tuple(str(c) for c in raw.get("changed") or []),
        )


def observation_from_event(
    condition: Condition, event: dict[str, Any], *, seen_at: str = ""
) -> Observation | None:
    """Lift the observation this event carries for ``condition``, or ``None``.

    Never reads asset state: the event IS the fact. Reading the store back after
    a write is what produced the stale-read race the state machine exists to
    avoid.
    """
    if not condition.matches(event):
        return None
    detail = event.get("detail") or {}
    event_id = str(detail.get("event_id") or "")
    if condition.kind is ConditionKind.REPRESENTATION:
        derived = detail.get("derived_from")
        derived_id = ""
        if isinstance(derived, dict):
            derived_id = str(
                derived.get("representationId") or derived.get("representation_id") or ""
            )
        return Observation(
            id=str(detail.get("representation_id") or ""),
            version=0,
            version_id=str(detail.get("version_id") or ""),
            previous_version_id=str(detail.get("previous_version_id") or ""),
            content_hash=str(detail.get("content_hash") or ""),
            derived_from=derived_id,
            event_id=event_id,
            seen_at=seen_at,
        )
    # metadata: written → meta_version; alias moved → to_version
    version = detail.get("meta_version")
    if version is None:
        version = detail.get("to_version")
    return Observation(
        id=condition.namespace,
        version=int(version or 0),
        derived_from=str(detail.get("derived_from") or ""),
        event_id=event_id,
        seen_at=seen_at,
    )


def with_values(
    condition: Condition, obs: Observation, namespace_value: dict[str, Any]
) -> Observation:
    """Attach the condition's value fields (read by the worker at ``obs.version``)
    and whether ``where`` holds. Pure: the caller does the read."""
    value = namespace_value if isinstance(namespace_value, dict) else {}
    picked = {f: value.get(f) for f in condition.value_fields}
    matched = all(p.holds(value) for p in condition.where)
    return replace(obs, values=picked, matched=matched)


# ---------------------------------------------------------------------------
# State
# ---------------------------------------------------------------------------


class TriggerStatus(StrEnum):
    PENDING = "pending"
    ELIGIBLE = "eligible"
    PENDING_START = "pending_start"
    STARTED = "started"


@dataclass(frozen=True, slots=True)
class TriggerState:
    """One row: what this trigger has seen for one asset, and where the start is."""

    tenant_id: str
    pipeline_id: str
    trigger_instance_id: str
    asset_id: str
    fingerprint: str
    observed: dict[str, Observation] = field(default_factory=dict)  # condition id → obs
    status: TriggerStatus = TriggerStatus.PENDING
    generation: str = ""
    execution_name: str = ""
    lease_owner: str = ""
    lease_expires_at: str = ""
    attempts: int = 0
    # Generation that last reached STARTED, so a re-run is only triggered by a
    # generation that differs from it.
    started_generation: str = ""
    revision: int = 0

    def is_lease_expired(self, now_iso: str) -> bool:
        return not self.lease_expires_at or self.lease_expires_at <= now_iso


def _generation(spec: TriggerSpec, observed: dict[str, Observation]) -> str:
    canonical = json.dumps(
        {
            "fingerprint": spec.fingerprint(),
            "observed": {
                cid: {"id": o.id, "version": o.version_id or o.version, "hash": o.content_hash}
                for cid, o in sorted(observed.items())
            },
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def execution_name_for(pipeline_id: str, asset_id: str, generation: str) -> str:
    """Deterministic name: ``{pipelineId}-{assetId[:12]}-{generation[:16]}``.

    36 + 1 + 12 + 1 + 16 = 66 characters, inside Step Functions' 80-character
    limit that ``execution_ids.py`` records was hit once already.
    """
    return f"{pipeline_id}-{asset_id[:12]}-{generation[:16]}"


class PairingViolation(Exception):
    """All conditions observed, but they do not describe one source."""


def _shared_source_ok(spec: TriggerSpec, observed: dict[str, Observation]) -> bool:
    if not spec.require_shared_source:
        return True
    sources = {o.derived_from for o in observed.values() if o.derived_from}
    # Conditions that carry no lineage (a metadata write that did not record it)
    # cannot contradict; only two DIFFERENT recorded sources refuse.
    return len(sources) <= 1


@dataclass(frozen=True, slots=True)
class ApplyResult:
    state: TriggerState
    changed: bool
    became_eligible: bool
    stale: bool
    pairing_violation: bool


def apply_observation(
    spec: TriggerSpec, state: TriggerState, condition_id: str, obs: Observation
) -> ApplyResult:
    """Fold one observation into the row. Pure.

    * Stale (not newer than what is recorded) → unchanged, ``stale=True``.
    * Config fingerprint changed since the row was written → every prior
      observation is discarded first; the trigger's conditions are not what
      they were, so its old facts do not count toward the new join.
    * All conditions observed → ``eligible`` with a fresh generation, unless the
      generation equals the one already ``started`` (a duplicate delivery of an
      already-consumed fact) — then nothing changes.
    * A ``started`` row that gains a newer observation goes back to ``eligible``
      under a new generation: that is decision 4, everything downstream re-runs.
    """
    if spec.is_metadata_value:
        return _apply_metadata_value(spec, state, condition_id, obs)
    observed = dict(state.observed)
    working = state
    if state.fingerprint != spec.fingerprint():
        observed = {}
        working = replace(
            state,
            fingerprint=spec.fingerprint(),
            status=TriggerStatus.PENDING,
            generation="",
            execution_name="",
            lease_owner="",
            lease_expires_at="",
        )

    current = observed.get(condition_id)
    if not obs.is_newer_than(current):
        return ApplyResult(
            state=working,
            changed=working is not state,
            became_eligible=False,
            stale=True,
            pairing_violation=False,
        )

    observed[condition_id] = obs
    # A metadata condition with ``where`` counts only while its predicates hold on
    # the observed production values; ``matched`` defaults True, so a condition
    # without ``where`` counts as soon as it is observed, exactly as before.
    all_seen = all(c.id in observed and observed[c.id].matched for c in spec.conditions)
    if not all_seen:
        new = replace(working, observed=observed, status=TriggerStatus.PENDING, generation="")
        return ApplyResult(
            new, changed=True, became_eligible=False, stale=False, pairing_violation=False
        )

    if not _shared_source_ok(spec, observed):
        new = replace(working, observed=observed, status=TriggerStatus.PENDING, generation="")
        return ApplyResult(
            new, changed=True, became_eligible=False, stale=False, pairing_violation=True
        )

    generation = _generation(spec, observed)
    if generation == working.started_generation and working.status is TriggerStatus.STARTED:
        # Same facts already produced a start; nothing new to do.
        new = replace(working, observed=observed)
        return ApplyResult(
            new, changed=True, became_eligible=False, stale=False, pairing_violation=False
        )
    if generation == working.generation and working.status in (
        TriggerStatus.ELIGIBLE,
        TriggerStatus.PENDING_START,
    ):
        # Already eligible/starting under exactly these facts.
        new = replace(working, observed=observed)
        return ApplyResult(
            new, changed=True, became_eligible=False, stale=False, pairing_violation=False
        )

    new = replace(
        working,
        observed=observed,
        status=TriggerStatus.ELIGIBLE,
        generation=generation,
        execution_name=execution_name_for(working.pipeline_id, working.asset_id, generation),
        lease_owner="",
        lease_expires_at="",
        attempts=0,
    )
    return ApplyResult(
        new, changed=True, became_eligible=True, stale=False, pairing_violation=False
    )


def _apply_metadata_value(
    spec: TriggerSpec, state: TriggerState, condition_id: str, obs: Observation
) -> ApplyResult:
    """Fold one metadata-value observation into the row. Pure.

    * Stale (version not newer than recorded) → unchanged.
    * The observation is recorded with ``previous``/``changed`` relative to the last
      observation THIS trigger saw — not the namespace's previous version, which a
      direct write does not even name — so a consumer is told what changed since it
      was last considered.
    * Eligible only when ``where`` holds, and then by policy:
        - ``once``: never after a start has happened (``started_generation`` set).
        - ``on_change``: on the first match, a watched field changing, or ``where``
          newly holding. A re-write with the same watched values is nothing.
    * Not eligible → recorded; a ``started`` row stays ``started`` (the last start
      stands), anything else is ``pending``.
    """
    working = state
    observed = dict(state.observed)
    if state.fingerprint != spec.fingerprint():
        observed = {}
        working = replace(
            state,
            fingerprint=spec.fingerprint(),
            status=TriggerStatus.PENDING,
            generation="",
            execution_name="",
            lease_owner="",
            lease_expires_at="",
            started_generation="",
        )

    prev = observed.get(condition_id)
    if not obs.is_newer_than(prev):
        return ApplyResult(
            working,
            changed=working is not state,
            became_eligible=False,
            stale=True,
            pairing_violation=False,
        )

    cond = next(c for c in spec.conditions if c.id == condition_id)
    current_values = obs.values or {}
    previous_values = (prev.values or {}) if prev is not None else None
    watched = cond.watch_fields or cond.value_fields
    if previous_values is None:
        changed = tuple(f for f in watched if current_values.get(f) is not None)
    else:
        changed = tuple(f for f in watched if current_values.get(f) != previous_values.get(f))
    recorded = replace(
        obs,
        previous_version=prev.version if prev is not None else None,
        previous_values=previous_values,
        changed=changed,
    )
    observed[condition_id] = recorded

    newly_matched = recorded.matched and (prev is None or not prev.matched)
    if not recorded.matched:
        eligible = False
    elif spec.rerun == RERUN_ONCE:
        eligible = not working.started_generation
    else:  # on_change
        eligible = prev is None or newly_matched or bool(changed)

    if not eligible:
        status = (
            TriggerStatus.STARTED
            if working.status is TriggerStatus.STARTED
            else (
                working.status
                if working.status in (TriggerStatus.ELIGIBLE, TriggerStatus.PENDING_START)
                and recorded.matched
                else TriggerStatus.PENDING
            )
        )
        new = replace(working, observed=observed, status=status)
        return ApplyResult(
            new, changed=True, became_eligible=False, stale=False, pairing_violation=False
        )

    # ``once`` has one generation per asset; ``on_change`` one per qualifying version.
    seed = "once" if spec.rerun == RERUN_ONCE else (recorded.version_id or str(recorded.version))
    generation = hashlib.sha256(f"{spec.fingerprint()}:{seed}".encode()).hexdigest()
    if generation == working.started_generation and working.status is TriggerStatus.STARTED:
        new = replace(working, observed=observed)
        return ApplyResult(
            new, changed=True, became_eligible=False, stale=False, pairing_violation=False
        )
    if generation == working.generation and working.status in (
        TriggerStatus.ELIGIBLE,
        TriggerStatus.PENDING_START,
    ):
        new = replace(working, observed=observed)
        return ApplyResult(
            new, changed=True, became_eligible=False, stale=False, pairing_violation=False
        )
    new = replace(
        working,
        observed=observed,
        status=TriggerStatus.ELIGIBLE,
        generation=generation,
        execution_name=execution_name_for(working.pipeline_id, working.asset_id, generation),
        lease_owner="",
        lease_expires_at="",
        attempts=0,
    )
    return ApplyResult(
        new, changed=True, became_eligible=True, stale=False, pairing_violation=False
    )


def acquire_start_lease(
    state: TriggerState, *, owner: str, now_iso: str, lease_until_iso: str
) -> TriggerState | None:
    """Move ``eligible`` (or an expired ``pending_start``) to ``pending_start``.

    Returns the new state, or ``None`` when the row is not startable by this
    caller: not eligible, or another starter holds a live lease.
    """
    startable = state.status is TriggerStatus.ELIGIBLE or (
        state.status is TriggerStatus.PENDING_START and state.is_lease_expired(now_iso)
    )
    if not startable:
        return None
    return replace(
        state,
        status=TriggerStatus.PENDING_START,
        lease_owner=owner,
        lease_expires_at=lease_until_iso,
        attempts=state.attempts + 1,
    )


def mark_started(state: TriggerState) -> TriggerState:
    return replace(
        state,
        status=TriggerStatus.STARTED,
        started_generation=state.generation,
        lease_owner="",
        lease_expires_at="",
    )


def unpinned_representations(spec: TriggerSpec, state: TriggerState) -> tuple[str, ...]:
    """Representation conditions whose recorded observation carries no version id.

    A row written before representations had version ids (asset versions)
    holds ``version_id=""`` for a fact it saw then. A snapshot built from it hands the
    consumer a ``representationId`` without the version to pin, which a pinning node
    refuses. The id is unknown, not absent: :func:`fill_unpinned_versions` resolves it.
    """
    return tuple(
        c.id
        for c in spec.conditions
        if c.kind is ConditionKind.REPRESENTATION
        and (obs := state.observed.get(c.id)) is not None
        and obs.id
        and not obs.version_id
    )


def fill_unpinned_versions(
    spec: TriggerSpec, state: TriggerState, current: dict[str, Observation | None]
) -> TriggerState:
    """Give each unpinned representation observation the version the asset reads now. Pure.

    ``current`` is what :func:`observation_from_asset_read` maps the asset's current
    state to, per condition id. Only an observation of the SAME representation fills
    the gap: a different representation is a different fact, which an event or the
    reconciler folds in on its own. The row's generation is not recomputed: the start
    it names was decided on the facts as recorded, and this only says which version
    of them that was. A representation with no version id before the backfill has
    exactly one version, so its current one is the one the row saw.
    """
    observed = dict(state.observed)
    for cid in unpinned_representations(spec, state):
        recorded = observed[cid]
        read = current.get(cid)
        if read is None or read.id != recorded.id or not read.version_id:
            continue
        observed[cid] = replace(recorded, version_id=read.version_id)
    return replace(state, observed=observed)


def snapshot(spec: TriggerSpec, state: TriggerState) -> dict[str, Any]:
    """The pinned generation the consumer pipeline reads.

    Written into the trigger node's ``output.json`` so downstream nodes can pin
    the exact representation and metadata version this start was decided on —
    ``{{nodes.<trigger>.output.conditions.proxy.representationId}}`` — instead
    of re-resolving "current", which may have moved on.
    """
    conditions: dict[str, Any] = {}
    for cond in spec.conditions:
        obs = state.observed.get(cond.id)
        if obs is None:
            continue
        if cond.kind is ConditionKind.REPRESENTATION:
            conditions[cond.id] = {
                "representationId": obs.id,
                # The representation version id; hand it to a
                # node's representationVersionId / derivedFromRepresentationVersionId pin.
                "versionId": obs.version_id,
                "contentHash": obs.content_hash,
                "derivedFrom": obs.derived_from,
            }
        else:
            entry: dict[str, Any] = {
                "namespace": obs.id,
                "metaVersion": obs.version,
                "derivedFrom": obs.derived_from,
            }
            if obs.values is not None:
                entry |= {
                    "current": obs.values,
                    "previous": obs.previous_values,
                    "previousVersion": obs.previous_version,
                    "changed": list(obs.changed),
                    "matched": obs.matched,
                }
            conditions[cond.id] = entry
    out: dict[str, Any] = {"conditions": conditions, "generation": state.generation}
    if spec.is_metadata_value and spec.conditions:
        # Flat aliases for the single condition, so a consumer writes
        # {{nodes.<trigger>.output.current.editorialDomain}} without knowing the id.
        only = conditions.get(spec.conditions[0].id) or {}
        out |= {
            k: only.get(k)
            for k in (
                "namespace",
                "metaVersion",
                "current",
                "previous",
                "previousVersion",
                "changed",
            )
        }
        out["rerun"] = spec.rerun
    return out


# ---------------------------------------------------------------------------
# Explicit starts (Re-run, run group, manual trigger)
# ---------------------------------------------------------------------------


def observation_from_asset_read(
    condition: Condition,
    *,
    asset: dict[str, Any] | None = None,
    metadata: dict[str, Any] | None = None,
    seen_at: str = "",
    event_id: str = "",
) -> Observation | None:
    """The observation the asset's CURRENT state supports for ``condition``, or ``None``.

    The read-side twin of :func:`observation_from_event`, over the assets API's
    camelCase read shapes: ``asset`` is the ``data`` of
    ``GET assets/{id}?include=representations`` and ``metadata`` the ``data`` of
    ``GET assets/{id}/metadata``. Pure: the caller does the reads (the trigger worker
    for an explicit start, the reconciler for a backfill), so the two cannot disagree
    about what a read means.

    A representation condition takes the highest-version representation that has one
    of the purposes (and, when declared, one of the component kinds). A metadata
    condition takes the namespace's ``activeVersion`` (its production version) and,
    for a metadata-value condition, the values at it. The read carries no content
    hash, so ``content_hash`` is empty.
    """
    if condition.kind is ConditionKind.REPRESENTATION:
        best: Observation | None = None
        best_updated: Any = None
        for rep in (asset or {}).get("representations") or []:
            if not isinstance(rep, dict):
                continue
            purposes = rep.get("purposes") or []
            if not any(p in condition.purposes for p in purposes):
                continue
            if condition.component_kinds:
                kinds = {
                    str(c.get("kind")) for c in (rep.get("components") or []) if isinstance(c, dict)
                }
                if not kinds & set(condition.component_kinds):
                    continue
            derived = rep.get("derivedFrom")
            obs = Observation(
                id=str(rep.get("representationId") or ""),
                version=0,
                version_id=str(rep.get("versionId") or rep.get("currentVersionId") or ""),
                derived_from=str(derived.get("representationId") or "")
                if isinstance(derived, dict)
                else "",
                event_id=event_id,
                seen_at=seen_at,
            )
            if best is None or str(rep.get("updatedAt") or "") > str(best_updated or ""):
                best = obs
                best_updated = rep.get("updatedAt")
        return best
    data = metadata or {}
    for ns in data.get("namespaces") or []:
        if not isinstance(ns, dict) or str(ns.get("namespace") or "") != condition.namespace:
            continue
        active = ns.get("activeVersion")
        if active is None:
            return None  # the namespace exists but nothing is at production yet
        obs = Observation(
            id=condition.namespace, version=int(active), event_id=event_id, seen_at=seen_at
        )
        if condition.value_fields:
            # A metadata-value condition needs the values a live delivery would carry,
            # or 'where' could never hold on a read.
            obs = with_values(
                condition, obs, (data.get("metadata") or {}).get(condition.namespace) or {}
            )
        return obs
    return None


#: ``ExplicitStart.unmet`` entry when every condition holds but
#: ``requireSharedSource`` refuses the combination.
UNMET_PAIRING = "pairing"


@dataclass(frozen=True, slots=True)
class ExplicitStart:
    """What an explicit start found on the asset.

    ``state`` is a synthetic row holding the observations — never persisted — so
    :func:`snapshot` can write the same trigger output an automatic start writes.
    """

    state: TriggerState
    unmet: tuple[str, ...]

    @property
    def satisfied(self) -> bool:
        return not self.unmet


def evaluate_explicit_start(
    spec: TriggerSpec,
    *,
    tenant_id: str,
    pipeline_id: str,
    asset_id: str,
    observed: dict[str, Observation | None],
) -> ExplicitStart:
    """Decide a start a person or the API asked for, from the asset's current facts. Pure.

    ``observed`` maps each condition id to what the asset's current state supports
    (``None`` when the fact does not hold now). The start is satisfied when every
    condition holds, every metadata condition's ``where`` holds, and the pairing
    rule accepts the combination. ``unmet`` names what failed: a condition id,
    ``where:<id>``, or :data:`UNMET_PAIRING`.

    The re-run policy (``rerun: once`` / ``on_change``) is NOT applied: it governs which
    WRITES start the pipeline on their own, and an explicit start is not a write. The
    generation is computed the way the automatic path computes it, over the
    observations read; those carry no content hash, so it names this start's facts
    without claiming to equal the generation an event-driven start recorded.
    """
    held = {cid: obs for cid, obs in observed.items() if obs is not None}
    unmet = [c.id for c in spec.conditions if c.id not in held]
    if not unmet:
        unmet = [f"where:{c.id}" for c in spec.conditions if c.where and not held[c.id].matched]
    if not unmet and not _shared_source_ok(spec, held):
        unmet = [UNMET_PAIRING]
    generation = "" if unmet else _generation(spec, held)
    state = TriggerState(
        tenant_id=tenant_id,
        pipeline_id=pipeline_id,
        trigger_instance_id=spec.trigger_instance_id,
        asset_id=asset_id,
        fingerprint=spec.fingerprint(),
        observed=held,
        status=TriggerStatus.PENDING if unmet else TriggerStatus.ELIGIBLE,
        generation=generation,
    )
    return ExplicitStart(state=state, unmet=tuple(unmet))
