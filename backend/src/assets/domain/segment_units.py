"""Segment unit builder — source facts to retrieval units.

Pure domain logic, no AWS. Given a namespace's source rows and its granularity policy,
produce the units that will be indexed.

**One document per unit.** This replaces ``segment_chunking``, which emitted windows
ALONGSIDE the rows they were built from — "chunks never replace observations" — and so
roughly doubled the index and then needed two mechanisms to undo the duplication. Here
the source facts stay in the assets table (they are the truth) and the index holds units
only. Member facts ride each unit's ``members`` for drill-down, so nothing is lost;
per-fact access is a table read.

**Coalescing happens at INDEX time, not commit time.** The indexer already reads the
whole lane for an asset+version (``get_all_segment_rows``), which is exactly the input
coalescing needs, so it costs nothing there. Doing it at commit time would mean storing
derived rows next to the facts they derive from, which is the duplication this design
removes.

**Policy crosses a service boundary as data.** The assets domain never imports the
schema domain — namespace policy arrives over
``GET /v1/schemas/namespaces/{ns}/config``. Authoring-time validation lives in
``schema.domain.granularity_policy``; this module re-checks only the rules whose
violation would hang or corrupt the builder, because a malformed policy over HTTP must
fail loudly rather than spin.

"""

from __future__ import annotations

from hashlib import sha1
from typing import Any

__all__ = ["GranularityPolicyUnusable", "build_units"]

#: Rate used for a unit's derived OTIO range. Unit boundaries are computed in whole
#: milliseconds, so a 1000-per-second timebase represents them exactly and needs no
#: rounding. Source facts keep their own native rates untouched — this rate describes
#: the derived unit, not the source content.
_UNIT_RATE = 1000

#: The boundary strategies THIS builder implements.
#:
#: Deliberately a local copy rather than an import of
#: ``schema.domain.granularity_policy.IMPLEMENTED_BOUNDARY_STRATEGIES``: the assets
#: domain never imports the schema domain (policy crosses the boundary as data), and
#: this set answers a different question anyway — not "what may an author declare?" but
#: "what can this code actually do?". They agree today; if a strategy is added to the
#: schema gate without being implemented here, this set is what keeps the provenance
#: honest instead of letting a unit claim an alignment it did not get.
_APPLICABLE_STRATEGIES: frozenset[str] = frozenset({"fixed", "source_aligned"})

#: Reductions this builder can perform, mirroring the schema gate's vocabulary.
_AGGREGATORS: frozenset[str] = frozenset({"min", "max", "mean", "sum"})

#: Settings the resolver PROJECTS that this builder does not act on, with the only value
#: each may hold — the value that describes what the builder actually does.
#:
#: A projected-but-unread setting is the mirror image of the bug the resolver's own docstring
#: warns about. A key the resolver forgets silently takes the builder's default; a key the
#: BUILDER forgets silently takes the builder's default too, except the config now reports the
#: author's value back to them. `emitPartialFinalUnit: false` read as configured, showed as
#: configured, and emitted the partial unit anyway — which changes which documents exist.
#:
#: Refused rather than implemented here: honouring them means deciding what a suppressed
#: trailing unit does to the phrase surface and what a dropped short unit does to coverage,
#: which is a spec question, not a fix. Refusing is what the module already does for an
#: unimplemented `boundary_strategy`, and for the same reason.
_UNIMPLEMENTED_SETTINGS: tuple[tuple[str, object, str], ...] = (
    (
        "emit_partial_final_unit",
        True,
        "the trailing accumulator is always emitted; suppressing it would drop the tail of "
        "every lane whose last unit is short of the target",
    ),
)

#: ``boundary_snap_tolerance_ms`` is refused under these strategies and VACUOUS under the rest.
#:
#: Snapping moves a computed boundary onto a nearby source-fact edge. Under ``source_aligned`` every
#: boundary is ALREADY a source-fact edge — the builder groups whole rows and never splits one — so
#: there is nothing for a tolerance window to move and any value is a no-op by construction. Under
#: ``fixed`` a boundary is a clock tick that genuinely can fall mid-row, so a tolerance there would
#: change which unit a row joins, and accepting it would report snapping that never happened.
#:
#: This distinction is why the setting is not simply on :data:`_UNIMPLEMENTED_SETTINGS`: the shipped
#: transcript policy pairs ``source_aligned`` with a 1500 ms tolerance, which is meaningless rather
#: than unimplemented — and refusing it took the ENTIRE lane down to source grain.
_SNAP_SENSITIVE_STRATEGIES: frozenset[str] = frozenset({"fixed"})


class GranularityPolicyUnusable(ValueError):
    """A granularity policy that cannot drive the builder.

    Authoring validation (``SCHEMA-031``) rejects these, so reaching here means a
    policy crossed the service boundary without passing that gate — a stale cached
    config, or a hand-edited record. Raised rather than defaulted: emitting units under
    a guessed policy would silently change which documents exist.
    """


# ---------------------------------------------------------------------------
# Time helpers
# ---------------------------------------------------------------------------


def _rational_seconds(rational: Any) -> float | None:
    """Seconds from an OTIO RationalTime mapping, or None when unusable."""
    if not isinstance(rational, dict):
        return None
    value = rational.get("value")
    rate = rational.get("rate")
    try:
        value = float(value)
        rate = float(rate)
    except (TypeError, ValueError):
        return None
    if rate == 0:
        return None
    return value / rate


def _row_ms(row: dict) -> tuple[int, int] | None:
    """A source row's ``(start_ms, end_ms)``, or None when it has no usable range.

    A row with no range is not an error — the batch was already validated, so this can
    only be a row shape the builder cannot place on a timeline. It is returned to the
    caller unaggregated rather than dropped, because dropping it would make content
    disappear from search with no signal.
    """
    payload = row.get("payload") or {}
    timerange = payload.get("timerange") or row.get("time_range") or {}
    start = _rational_seconds(timerange.get("start_time"))
    duration = _rational_seconds(timerange.get("duration"))
    if start is None or duration is None:
        return None
    start_ms = int(round(start * 1000))
    end_ms = int(round((start + duration) * 1000))
    if end_ms < start_ms:
        return None
    return start_ms, end_ms


def _unit_time_range(start_ms: int, end_ms: int) -> dict[str, Any]:
    """An OTIO range for a derived unit, on the exact-millisecond timebase."""
    return {
        "start_time": {"value": start_ms, "rate": _UNIT_RATE},
        "duration": {"value": max(end_ms - start_ms, 0), "rate": _UNIT_RATE},
    }


# ---------------------------------------------------------------------------
# Policy reading
# ---------------------------------------------------------------------------


def _int_field(policy: dict, key: str, default: int = 0) -> int:
    raw = policy.get(key, default)
    try:
        return int(raw or 0)
    except (TypeError, ValueError) as exc:
        raise GranularityPolicyUnusable(f"granularity.{key} must be numeric, got {raw!r}") from exc


def _check_policy(policy: dict) -> None:
    """Re-check the rules whose violation would hang or corrupt this builder.

    Not a second copy of the authoring gate. Only the failures that cannot be allowed
    to proceed at all:

    * a non-positive target means the accumulator never closes,
    * an unimplemented strategy would let a unit record an alignment it did not get,
    * an unknown aggregator would silently drop a numeric field,
    * a setting this builder does not act on would report itself as configured and do
      nothing — see :data:`_UNIMPLEMENTED_SETTINGS`.
    """
    target = _int_field(policy, "target_duration_ms")
    if target <= 0:
        raise GranularityPolicyUnusable(
            f"granularity.target_duration_ms must be > 0 to coalesce, got {target}"
        )

    for key, implemented, why in _UNIMPLEMENTED_SETTINGS:
        # ABSENT is fine: absence means the author expressed nothing and the builder's
        # behaviour is the only behaviour. Only a value that DISAGREES with what the builder
        # does is refused, so no existing policy is rejected for staying silent.
        if key not in policy:
            continue
        value = policy[key]
        if isinstance(implemented, bool):
            differs = bool(value) is not implemented
        else:
            differs = _int_field(policy, key) != implemented
        if differs:
            raise GranularityPolicyUnusable(
                f"granularity.{key} is set to {value!r}, which the unit builder does not "
                f"implement: {why}. Accepting it would report the setting as applied while "
                f"emitting units as though it were {implemented!r}"
            )

    strategy = str(policy.get("boundary_strategy") or "fixed")
    if strategy not in _APPLICABLE_STRATEGIES:
        available = ", ".join(sorted(_APPLICABLE_STRATEGIES))
        raise GranularityPolicyUnusable(
            f"granularity.boundary_strategy {strategy!r} is not implemented by the unit "
            f"builder. Implemented: {available}. Emitting units under a strategy this "
            "code cannot perform would record an alignment the data does not have"
        )

    if (
        strategy in _SNAP_SENSITIVE_STRATEGIES
        and _int_field(policy, "boundary_snap_tolerance_ms") != 0
    ):
        raise GranularityPolicyUnusable(
            "granularity.boundary_snap_tolerance_ms is set under the "
            f"{strategy!r} strategy, whose boundaries are clock ticks that can fall mid-row — "
            "so a tolerance window would change which unit a row joins and this builder does "
            "not perform it. Under 'source_aligned' every boundary is already a source-fact "
            "edge and the setting is a no-op, which is why it is accepted there"
        )

    minimum = _int_field(policy, "minimum_duration_ms")
    if minimum > 0 and _int_field(policy, "maximum_duration_ms") <= 0:
        # A floor is honoured by GROWING the previous unit past the target, so it needs a stated
        # ceiling above the target to grow into. With only a target — which then doubles as the cap
        # — every candidate merge breaches it and the floor could never once apply. Refused rather
        # than accepted-and-inert, which is this module's standing rule: a setting that reports
        # itself as configured while doing nothing is worse than one that is rejected.
        raise GranularityPolicyUnusable(
            f"granularity.minimum_duration_ms is {minimum} with no maximum_duration_ms. The floor "
            "is applied by merging a short trailing unit into its predecessor, which takes that "
            "unit past the target — so without a maximum above the target there is no room to "
            "merge into and the floor would never apply. Declare a maximum_duration_ms, or drop "
            "the minimum"
        )

    for name, function in (policy.get("aggregate_fields") or {}).items():
        if function not in _AGGREGATORS:
            available = ", ".join(sorted(_AGGREGATORS))
            raise GranularityPolicyUnusable(
                f"granularity.aggregate_fields[{name!r}] names {function!r}, which the "
                f"unit builder cannot perform. Implemented: {available}"
            )


def _correlation_key(row: dict, fields: list[str]) -> tuple:
    """The values a unit must hold constant, as a comparable tuple.

    Read from the payload, falling back to the row root so a platform column
    (``personId`` promoted onto the row) correlates as readily as an authored field.
    A missing value is ``None`` and correlates with other missing values — two facts
    that both decline to state a speaker are not thereby different speakers.
    """
    payload = row.get("payload") or {}
    return tuple(
        payload.get(name, row.get(name)) if isinstance(payload, dict) else row.get(name)
        for name in fields
    )


# ---------------------------------------------------------------------------
# Grouping
# ---------------------------------------------------------------------------


def _group(rows: list[dict], policy: dict) -> list[list[dict]]:
    """Partition time-ordered rows into units.

    A unit closes when either bound is reached:

    * **a correlation change** — any ``correlation_fields`` value differs from the open
      unit's. This is the correctness bound, not a sizing one: a unit spanning two
      speakers carries both, so a filter on one matches text said by the other.
    * **the duration bound** — adding the row would take the unit past
      ``maximum_duration_ms`` when set, else past ``target_duration_ms``, measured from
      the unit's own start.

    Whole rows only: a source fact is never split across units, which is what makes
    ``source_segment_ids`` exact and every member 100% inside its unit. Under ``fixed``
    a row straddling the clock boundary joins the unit it overlaps most, with
    ``inclusion_threshold`` as the floor for joining the current one at all.
    """
    correlation_fields = [str(f) for f in (policy.get("correlation_fields") or [])]
    target = _int_field(policy, "target_duration_ms")
    maximum = _int_field(policy, "maximum_duration_ms")
    # **The stride is the TARGET, and the maximum is a cap on top of it.**
    #
    # This read `ceiling = maximum if maximum > 0 else target`, which made the maximum the
    # stride whenever it was set and left `target_duration_ms` decorative — the shipped
    # transcript policy declares target 20s and maximum 45s, so units grew to 45s and the
    # target it was authored around never applied. That also contradicts this module's own
    # header: "Units TILE. The stride is `target_duration_ms`, full stop."
    #
    # The maximum still matters, and only in the case the target cannot express: a SINGLE source
    # fact longer than the target. Rows are never split, so such a row becomes a unit that
    # exceeds the target by itself; the maximum is what says how far that is tolerable before
    # the situation is worth reporting rather than silently emitting a huge unit.
    ceiling = target
    hard_cap = maximum if maximum > 0 else 0
    threshold = float(policy.get("inclusion_threshold") or 0.0)
    source_aligned = str(policy.get("boundary_strategy") or "fixed") == "source_aligned"

    units: list[list[dict]] = []
    open_rows: list[dict] = []
    open_key: tuple | None = None
    open_start = 0
    open_end = 0

    for row in rows:
        span = _row_ms(row)
        if span is None:
            continue
        start, end = span
        key = _correlation_key(row, correlation_fields)

        if not open_rows:
            open_rows, open_key, open_start, open_end = [row], key, start, end
            continue

        if key != open_key:
            # Correlation break. Unconditional: no duration allowance can justify
            # merging two identities, because the resulting unit is wrong rather than
            # merely large.
            units.append(open_rows)
            open_rows, open_key, open_start, open_end = [row], key, start, end
            continue

        would_end = max(open_end, end)
        if would_end - open_start <= ceiling:
            open_rows.append(row)
            open_end = would_end
            continue

        # Past the bound. Under `fixed`, a row that still lies mostly inside the open
        # unit joins it rather than starting a new one, which is what
        # `inclusion_threshold` expresses; under `source_aligned` the source edge wins
        # and the unit closes here.
        if not source_aligned and threshold > 0:
            inside = max(0, min(end, open_start + ceiling) - start)
            duration = max(end - start, 1)
            if inside / duration >= threshold:
                open_rows.append(row)
                open_end = would_end
                continue

        units.append(open_rows)
        open_rows, open_key, open_start, open_end = [row], key, start, end

    if open_rows:
        units.append(open_rows)

    # The cap the merge must respect is the MAXIMUM, which `_check_policy` guarantees is set
    # whenever a minimum is — a floor is honoured by growing the previous unit past the target, so
    # it needs a declared ceiling above the target to grow into.
    _merge_short_tail(units, policy, correlation_fields, hard_cap)
    return units


def _merge_short_tail(
    units: list[list[dict]], policy: dict, correlation_fields: list[str], cap: int
) -> None:
    """Fold a trailing unit shorter than ``minimum_duration_ms`` into its predecessor.

    **A floor on grouping, never on existence.** The builder used to REFUSE a policy that set
    ``minimum_duration_ms``, on the reasoning that "enforcing a floor would change which documents
    exist without changing the source facts". That is true of the only implementation considered —
    dropping a short unit — and it is not true of this one: every source fact stays in exactly one
    unit, so nothing becomes unfindable. What changes is whether the tail stands alone.

    The refusal was not free. The shipped transcript policy declares a 5 s minimum, so the whole
    policy was rejected and every transcript lane silently indexed at SOURCE grain — 20 rows in,
    20 documents out, with coalescing never once having run in this system.

    Only the TRAILING unit, and only when merging is safe:

    * **the last unit only.** An interior unit can only be short because a CORRELATION BREAK closed
      it, and merging across that break is exactly the over-matching the break exists to prevent —
      a unit holding two speakers answers a filter on one with text said by the other.
    * **correlation must match** its predecessor, for the same reason.
    * **the merged span must not exceed the cap.** A floor must not be able to breach a ceiling;
      when it would, the short tail stands alone, which is the honest outcome.
    """
    minimum = _int_field(policy, "minimum_duration_ms")
    if minimum <= 0 or len(units) < 2:
        return

    tail = units[-1]
    tail_spans = [s for s in (_row_ms(row) for row in tail) if s is not None]
    if not tail_spans:
        return
    tail_start = min(s for s, _ in tail_spans)
    tail_end = max(e for _, e in tail_spans)
    if tail_end - tail_start >= minimum:
        return

    previous = units[-2]
    previous_spans = [s for s in (_row_ms(row) for row in previous) if s is not None]
    if not previous_spans:
        return
    previous_start = min(s for s, _ in previous_spans)

    if _correlation_key(tail[0], correlation_fields) != _correlation_key(
        previous[0], correlation_fields
    ):
        return
    if cap > 0 and (tail_end - previous_start) > cap:
        return

    units[-2] = previous + tail
    units.pop()


# ---------------------------------------------------------------------------
# Reduction
# ---------------------------------------------------------------------------


def _values(rows: list[dict], name: str) -> list[Any]:
    out: list[Any] = []
    for row in rows:
        payload = row.get("payload") or {}
        value = payload.get(name, row.get(name)) if isinstance(payload, dict) else row.get(name)
        if value is not None:
            out.append(value)
    return out


def _concatenate_text(rows: list[dict], fields: list[str]) -> dict[str, str]:
    """Join each text field across members, in time order.

    Per FIELD rather than into one blob: the fields stay separately weightable, so a
    profile can still score ``label`` above ``notes`` on a coalesced unit exactly as it
    would on a single fact.
    """
    out: dict[str, str] = {}
    for name in fields:
        parts = [str(v).strip() for v in _values(rows, name) if str(v).strip()]
        if parts:
            out[name] = " ".join(parts)
    return out


def _reduce_numerics(rows: list[dict], aggregate_fields: dict[str, str]) -> dict[str, Any]:
    """Apply each declared reduction across a unit's members.

    A field whose members carry no numeric value is OMITTED rather than defaulted to
    zero: absent and zero are different facts, and a fabricated zero confidence would
    read as a confident negative.
    """
    out: dict[str, Any] = {}
    for name, function in sorted(aggregate_fields.items()):
        numbers: list[float] = []
        for value in _values(rows, name):
            try:
                numbers.append(float(value))
            except (TypeError, ValueError):
                continue
        if not numbers:
            continue
        if function == "min":
            out[name] = min(numbers)
        elif function == "max":
            out[name] = max(numbers)
        elif function == "sum":
            out[name] = sum(numbers)
        else:
            out[name] = sum(numbers) / len(numbers)
    return out


def _members(rows: list[dict], member_fields: list[str]) -> list[dict[str, Any]]:
    """The drill-down payload: one entry per source fact, with its own interval.

    Carried so a unit hit can be resolved back to exact in/out points without a table
    read. Rides ``_source`` unindexed, so it costs storage rather than field budget.
    """
    out: list[dict[str, Any]] = []
    for row in rows:
        payload = row.get("payload") or {}
        span = _row_ms(row)
        entry: dict[str, Any] = {"segment_id": row.get("segment_id")}
        if span is not None:
            entry["start_ms"], entry["end_ms"] = span
        for name in member_fields:
            value = payload.get(name) if isinstance(payload, dict) else None
            if value is None:
                value = row.get(name)
            if value is not None:
                entry[name] = value
        out.append(entry)
    return out


# ---------------------------------------------------------------------------
# Phrase padding
# ---------------------------------------------------------------------------


def _apply_phrase_padding(units: list[dict], policy: dict) -> None:
    """Append the FOLLOWING unit's leading text to each unit's phrase surface.

    Forward-only, and that is what makes attribution unique: a phrase spanning two units
    matches the one containing its START (own text plus padding) and not its neighbour,
    whose text begins after the phrase's opening word. Backward or two-sided padding
    makes both neighbours match, producing two rows that moment-merge will not combine —
    tiled bounds are ADJACENT, and adjacency is deliberately not overlap.

    Padding lands ONLY on ``phrase_text``, never on a scored field, so it inflates no
    term frequency and double-counts no IDF.
    """
    padding_ms = _int_field(policy, "phrase_padding_ms")
    for index, unit in enumerate(units):
        own = unit.get("_text_parts") or {}
        surface = " ".join(part for part in own.values() if part)
        if padding_ms > 0 and index + 1 < len(units):
            following = units[index + 1]
            # Proportional slice: the next unit's text truncated to roughly the padding
            # window. Text has no timestamps inside a unit, so a character-proportional
            # cut is the honest approximation — it never claims more coverage than the
            # window allows, and over-padding would be the failure that matters.
            next_parts = following.get("_text_parts") or {}
            next_text = " ".join(part for part in next_parts.values() if part)
            next_span = max(following["end_ms"] - following["start_ms"], 1)
            fraction = min(1.0, padding_ms / next_span)
            if next_text and fraction > 0:
                cut = max(1, int(len(next_text) * fraction))
                surface = f"{surface} {next_text[:cut]}".strip()
        if surface:
            unit["phrase_text"] = surface
        unit.pop("_text_parts", None)


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


def build_units(source_rows: list[dict], policy: dict | None) -> list[dict]:
    """Coalesce a lane's source rows into the units to index.

    Args:
        source_rows: Every source fact for one asset + namespace + version.
        policy: The granularity policy as snake_case data, or None.

    Returns:
        One dict per unit, each carrying ``start_ms``/``end_ms``, ``time_range``,
        ``source_segment_ids``, ``members``, the concatenated text fields, the reduced
        aggregates, the correlated values, ``phrase_text``, and ``granularity``
        provenance.

        **1:1 when the policy is absent or disabled** — the source grain IS the
        retrieval grain, which is a declared outcome rather than a fallback
        (``video.shots`` is the shipped case). Each row becomes a one-member unit so
        the caller has one shape to project, not two.

    Raises:
        GranularityPolicyUnusable: The policy cannot drive the builder.
    """
    rows = [row for row in source_rows if row.get("segment_id")]
    if not rows:
        return []

    enabled = bool(policy and policy.get("enabled"))
    if not enabled:
        return [_render(([row]), policy or {}, one_to_one=True) for row in rows]

    _check_policy(policy or {})
    ordered = sorted(rows, key=lambda r: (_row_ms(r) or (0, 0), str(r.get("segment_id") or "")))
    groups = _group(ordered, policy or {})

    # Rows with no usable interval cannot be placed on a timeline, so they pass through
    # as one-member units rather than being dropped — content vanishing from search with
    # no signal is worse than a unit that did not coalesce.
    untimed = [row for row in ordered if _row_ms(row) is None]

    units = [_render(group, policy or {}) for group in groups]
    _apply_phrase_padding(units, policy or {})
    units.extend(_render([row], policy or {}, one_to_one=True) for row in untimed)
    return units


def _unit_segment_id(source_segment_ids: list[str]) -> str:
    """A deterministic id for a derived unit.

    Content-addressed over its members, so a reindex of the same version overwrites the
    same document instead of duplicating it, and a unit whose membership changes gets a
    new identity rather than silently mutating under the old one.

    A single-member unit reuses its member's id verbatim: at source grain the unit IS
    the fact, and minting a second id for the same content would break the drill-down
    path from a search hit back to the row an author wrote.
    """
    if len(source_segment_ids) == 1:
        return source_segment_ids[0]
    # Deterministic content id (not a security digest): usedforsecurity=False
    # documents that and clears bandit/ruff weak-hash warnings.
    digest = sha1(  # nosemgrep: insecure-hash-algorithm-sha1 -- content id, not security (usedforsecurity=False)
        "\x00".join(sorted(source_segment_ids)).encode(), usedforsecurity=False
    ).hexdigest()
    return f"unit-{digest}"


def _render(rows: list[dict], policy: dict, *, one_to_one: bool = False) -> dict[str, Any]:
    """Project one group of source facts into the unit document body.

    Shaped like a DynamoDB segment row on purpose — ``segment_id`` plus ``payload`` at
    the root — so the indexer's projection is one code path whether a lane coalesces or
    emits 1:1. The alternative was a second projection for units, which is how the two
    shapes drift.
    """
    text_fields = [str(f) for f in (policy.get("text_fields") or [])]
    correlation_fields = [str(f) for f in (policy.get("correlation_fields") or [])]
    aggregate_fields = {str(k): str(v) for k, v in (policy.get("aggregate_fields") or {}).items()}
    member_fields = [str(f) for f in (policy.get("member_fields") or [])]

    spans = [s for s in (_row_ms(row) for row in rows) if s is not None]
    start_ms = min(s for s, _ in spans) if spans else None
    end_ms = max(e for _, e in spans) if spans else None

    source_segment_ids = [str(row.get("segment_id")) for row in rows]
    payload: dict[str, Any] = {}

    unit: dict[str, Any] = {
        "segment_id": _unit_segment_id(source_segment_ids),
        "source_segment_ids": source_segment_ids,
        "members": _members(rows, member_fields),
        "payload": payload,
    }
    if start_ms is not None and end_ms is not None:
        unit["start_ms"] = start_ms
        unit["end_ms"] = end_ms
        unit["time_range"] = _unit_time_range(start_ms, end_ms)
        payload["timerange"] = unit["time_range"]

    text_parts = _concatenate_text(rows, text_fields)
    payload.update(text_parts)
    unit["_text_parts"] = text_parts

    payload.update(_reduce_numerics(rows, aggregate_fields))

    # The correlated values themselves, single-valued BY CONSTRUCTION: grouping
    # guarantees every member agrees, so writing one value is a statement of fact
    # rather than a choice of representative.
    for name in correlation_fields:
        values = _values(rows, name)
        if values:
            payload[name] = values[0]

    unit["granularity"] = {
        "policy_version": _int_field(policy, "policy_version", 1) or 1,
        "boundary_strategy_applied": (
            "one_to_one" if one_to_one else str(policy.get("boundary_strategy") or "fixed")
        ),
        "member_count": len(rows),
    }
    if one_to_one:
        # A one-member unit still carries its own id in `source_segment_ids`, so the
        # drill-down path is uniform. Padding is not applied: there is no following
        # unit's text to borrow at source grain.
        #
        # The payload is the SOURCE row's, unfiltered, so a lane that emits 1:1 keeps
        # every field it authored — including ones no role names, which is correct
        # because nothing was coalesced and so nothing could have been flattened.
        source_payload = rows[0].get("payload")
        if isinstance(source_payload, dict):
            merged = dict(source_payload)
            merged.update(payload)
            unit["payload"] = merged
        unit.pop("_text_parts", None)
        surface = " ".join(part for part in text_parts.values() if part)
        if surface:
            unit["phrase_text"] = surface
    return unit
