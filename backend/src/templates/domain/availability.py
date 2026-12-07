"""Catalog visibility as ONE specification with two evaluators — pure Python.

The rule is genuinely **verb-dependent**, which is why it cannot be a single
boolean:

* ``hidden`` is absent from browse but resolves when addressed by direct
  reference — so a point-read path that treats ``hidden`` as invisible
  produces a false not-found.
* ``disabled`` is not-found for every verb.
* Targeting exclusion blocks every verb.

Two paths must answer it — the OpenSearch browse query and the point-read path —
and a gate present in one but missing from the other is a disclosure bug
(a ``deny_tenants`` clause the DSL omits is a cross-tenant disclosure).
So the gates live here **as data**, once, and both paths are driven from that
data:

* :data:`SPECIFICATION` / :func:`gates_for` — the ordered gate list per verb.
* :func:`evaluate` — the point-read evaluator.
* :func:`compile_browse_filter` — compiles the same gates into the OpenSearch
  clause. ``infra/search_gateway.py`` no longer hand-writes it.

Every gate names a :class:`PredicateKind` from a **closed set**, and each kind is
implemented exactly twice — once in :data:`_EVALUATORS`, once in
:data:`_COMPILERS`. A gate whose predicate lacks either implementation raises at
import time, so "neither evaluator may express a gate absent from the
specification" is structural rather than aspirational.

**Ordering is load-bearing.** Exclusion gates run before environment gates, so a
tenant that is both excluded *and* region-blocked sees only not-found — it is
never told "this exists but your region is wrong" about an entry it may not know
exists.

"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Literal

__all__ = [
    "SPECIFICATION",
    "Decision",
    "EntryState",
    "Gate",
    "ImportDecision",
    "ImportResolution",
    "Outcome",
    "PredicateKind",
    "RequestEnv",
    "Verb",
    "compile_browse_filter",
    "entry_state_for_release",
    "entry_state_from_browse_doc",
    "entry_state_from_root",
    "entry_visible_to_tenant",
    "evaluate",
    "gates_for",
    "is_visible_to_tenant",
    "resolve_importability",
]

Verb = Literal["browse", "detail", "import"]

#: Every verb the specification covers. Adding one without extending each gate's
#: ``verbs`` set is caught by the spec self-check below.
VERBS: tuple[Verb, ...] = ("browse", "detail", "import")


class Outcome(StrEnum):
    """What a gate decides.

    ``NOT_FOUND`` is deliberately indistinguishable from a genuinely nonexistent
    entry (non-disclosure): never a 403, which would confirm existence.
    ``BLOCKED`` means the entry is *visible and flagged* — it still appears in
    browse and detail — but an import is refused naming the gate.
    """

    ALLOW = "allow"
    NOT_FOUND = "not_found"
    BLOCKED = "blocked"


class PredicateKind(StrEnum):
    """Closed set of gate primitives. Each is implemented exactly twice."""

    PUBLICATION_PUBLISHED = "publication_published"
    AVAILABILITY_STATE_ALLOWED = "availability_state_allowed"
    TENANT_TARGETING = "tenant_targeting"
    REGION_ALLOWED = "region_allowed"
    CAPABILITIES_SATISFIED = "capabilities_satisfied"
    INTEGRATIONS_SATISFIED = "integrations_satisfied"
    MIN_PLATFORM_VERSION = "min_platform_version"


@dataclass(frozen=True)
class Gate:
    """One declarative gate. Data, not behaviour — the interpreters supply that."""

    name: str
    predicate: PredicateKind
    effect: Outcome
    verbs: frozenset[Verb]
    #: Per-verb parameters (e.g. which availability states each verb admits).
    params: Mapping[str, Any] = field(default_factory=dict)
    #: Projection field this gate reads, for the browse compiler.
    doc_field: str | None = None

    def applies_to(self, verb: Verb) -> bool:
        return verb in self.verbs


@dataclass(frozen=True)
class EntryState:
    """The entry facts the gates read. Built from a root entity or a browse doc."""

    publication_state: str = "published"
    availability_state: str = "active"
    targeting_mode: str = "all_tenants"
    targeted_tenant_ids: frozenset[str] = frozenset()
    allowed_regions: frozenset[str] = frozenset()
    required_capabilities: frozenset[str] = frozenset()
    required_integrations: frozenset[str] = frozenset()
    min_platform_version: str | None = None


@dataclass(frozen=True)
class RequestEnv:
    """The requesting tenant and its deployment environment.

    Every environment fact is ``None`` when **unknown**, which is deliberately not
    the same as knowing the deployment has none. An empty ``frozenset()`` asserts
    "this deployment provides no capabilities"; ``None`` says "this deployment did
    not declare them". Collapsing the two makes an undeclared deployment report
    *every* required capability as missing — a specific, false, actionable-looking
    refusal ("missing capabilities: pipelines") for a platform that plainly has
    pipelines.
    """

    tenant_id: str
    region: str | None = None
    capabilities: frozenset[str] | None = None
    integrations: frozenset[str] | None = None
    platform_version: str | None = None


@dataclass(frozen=True)
class Decision:
    """Outcome plus the gate that produced it — AC: import names the gate."""

    outcome: Outcome
    gate: str | None = None
    detail: str = ""

    @property
    def visible(self) -> bool:
        """Whether the entry may be shown at all (allowed or merely flagged)."""
        return self.outcome is not Outcome.NOT_FOUND

    @property
    def importable(self) -> bool:
        return self.outcome is Outcome.ALLOW


class ImportResolution(StrEnum):
    """How a *failing environment gate* resolves for one entry.

    The gate evaluation says whether the deployment satisfies the entry's
    requirements; this says what to *do* about it, which is a governance decision the
    availability admin owns (``importability_state``) rather than a property
    of the environment.
    """

    IMPORTABLE = "importable"
    WARNING_ONLY = "warning_only"
    BLOCKED = "blocked"


@dataclass(frozen=True)
class ImportDecision:
    """The composed answer: does this import proceed, and what does the user see?"""

    resolution: str
    gate: str | None = None
    reason: str = ""

    @property
    def proceeds(self) -> bool:
        """Whether an import may start. A warning proceeds; that is the point of it."""
        return self.resolution != ImportResolution.BLOCKED.value

    @property
    def clean(self) -> bool:
        return self.resolution == ImportResolution.IMPORTABLE.value


def resolve_importability(decision: Decision, importability_state: str) -> ImportDecision:
    """Compose a gate evaluation with the entry's governed importability.

    Three rules, in this order, and the order is the whole specification:

    1. **``blocked`` refuses unconditionally.** It is an administrative switch, not a
       verdict about the environment, so it must not require a gate to fail before it
       takes effect — an admin who disables importing an entry expects that to hold on
       the deployment where every gate happens to pass.
    2. **A failing gate under ``warning_only`` proceeds and carries the gap.** This is
       the case that makes the field worth having: an operator who knows the
       requirement is satisfied in a way the platform cannot see (a capability
       provided out of band, say) can let the import run without the platform having
       to pretend the gate passed.
    3. **Otherwise a failing gate blocks, naming the gate.** ``importable`` means
       normal enforcement, not "gates are advisory" — reading it the other way would
       make every environment requirement in the catalog decorative.

    Returns the *governance* answer; whether the entry is visible at all was already
    settled by :func:`evaluate` and is a different question with a different
    non-disclosure rule.
    """
    state = str(importability_state or ImportResolution.IMPORTABLE.value)

    if state == ImportResolution.BLOCKED.value:
        return ImportDecision(
            resolution=ImportResolution.BLOCKED.value,
            gate="importability_state",
            reason="importing this entry is disabled by the catalog administrator",
        )

    gate_failed = decision.outcome is not Outcome.ALLOW
    if not gate_failed:
        return ImportDecision(resolution=ImportResolution.IMPORTABLE.value)

    if state == ImportResolution.WARNING_ONLY.value:
        return ImportDecision(
            resolution=ImportResolution.WARNING_ONLY.value,
            gate=decision.gate,
            reason=decision.detail,
        )

    return ImportDecision(
        resolution=ImportResolution.BLOCKED.value,
        gate=decision.gate,
        reason=decision.detail,
    )


# ---------------------------------------------------------------------------
# The specification. Exclusion gates precede environment gates, so an excluded
# tenant never learns an entry exists via an environment message.
# ---------------------------------------------------------------------------

_ALL_VERBS = frozenset(VERBS)

_GATES: tuple[Gate, ...] = (
    # ---- exclusion: not-found, indistinguishable from nonexistent ----------
    Gate(
        name="publication_state",
        predicate=PredicateKind.PUBLICATION_PUBLISHED,
        effect=Outcome.NOT_FOUND,
        verbs=_ALL_VERBS,
        doc_field="publication_state",
    ),
    Gate(
        name="availability_state",
        predicate=PredicateKind.AVAILABILITY_STATE_ALLOWED,
        effect=Outcome.NOT_FOUND,
        verbs=_ALL_VERBS,
        doc_field="availability_state",
        params={
            # ``hidden`` is browse-invisible but resolvable by direct reference
            # ``disabled`` is admitted by no verb. ``region_blocked``
            # passes here and is flagged by the region gate below, so it stays
            # visible rather than silently vanishing.
            "allowed_by_verb": {
                "browse": frozenset({"active", "region_blocked"}),
                "detail": frozenset({"active", "hidden", "region_blocked"}),
                "import": frozenset({"active", "hidden", "region_blocked"}),
            }
        },
    ),
    Gate(
        name="tenant_targeting",
        predicate=PredicateKind.TENANT_TARGETING,
        effect=Outcome.NOT_FOUND,
        verbs=_ALL_VERBS,
        doc_field="tenant_availability_mode",
    ),
    # ---- environment: visible and flagged; import refused naming the gate --
    Gate(
        name="region",
        predicate=PredicateKind.REGION_ALLOWED,
        effect=Outcome.BLOCKED,
        verbs=_ALL_VERBS,
        doc_field="allowed_regions",
    ),
    Gate(
        name="required_capabilities",
        predicate=PredicateKind.CAPABILITIES_SATISFIED,
        effect=Outcome.BLOCKED,
        verbs=_ALL_VERBS,
        doc_field="required_capabilities",
    ),
    Gate(
        name="required_integrations",
        predicate=PredicateKind.INTEGRATIONS_SATISFIED,
        effect=Outcome.BLOCKED,
        verbs=_ALL_VERBS,
        doc_field="required_integrations",
    ),
    Gate(
        name="min_platform_version",
        predicate=PredicateKind.MIN_PLATFORM_VERSION,
        effect=Outcome.BLOCKED,
        verbs=_ALL_VERBS,
        doc_field="min_platform_version",
    ),
)

SPECIFICATION: Mapping[Verb, tuple[Gate, ...]] = {
    verb: tuple(gate for gate in _GATES if gate.applies_to(verb)) for verb in VERBS
}


def gates_for(verb: Verb) -> tuple[Gate, ...]:
    """Ordered gates for ``verb`` — exclusions first, then environment."""
    try:
        return SPECIFICATION[verb]
    except KeyError:
        raise ValueError(f"unknown availability verb: {verb!r}") from None


# ---------------------------------------------------------------------------
# Evaluator #1 — the point-read path
# ---------------------------------------------------------------------------


def _eval_publication(_gate: Gate, _verb: Verb, entry: EntryState, _env: RequestEnv) -> str:
    if entry.publication_state == "published":
        return ""
    return f"publication state is {entry.publication_state!r}"


def _eval_availability_state(gate: Gate, verb: Verb, entry: EntryState, _env: RequestEnv) -> str:
    allowed: frozenset[str] = gate.params["allowed_by_verb"][verb]
    if entry.availability_state in allowed:
        return ""
    return f"availability state {entry.availability_state!r} is not visible to {verb}"


def _eval_tenant_targeting(_gate: Gate, _verb: Verb, entry: EntryState, env: RequestEnv) -> str:
    mode = entry.targeting_mode
    ids = entry.targeted_tenant_ids
    if mode == "all_tenants":
        return ""
    if mode == "allow_tenants":
        return "" if env.tenant_id in ids else "tenant is not in the allow list"
    if mode == "deny_tenants":
        return "" if env.tenant_id not in ids else "tenant is in the deny list"
    # An unrecognised mode fails closed — a typo must not widen visibility.
    return f"unknown targeting mode {mode!r}"


def _eval_region(_gate: Gate, _verb: Verb, entry: EntryState, env: RequestEnv) -> str:
    if entry.availability_state == "region_blocked":
        return "entry is region-blocked"
    if not entry.allowed_regions:
        return ""
    if env.region is None:
        # Unknown region cannot be asserted to satisfy a restriction.
        return "deployment region is unknown"
    if env.region in entry.allowed_regions:
        return ""
    return f"region {env.region!r} is not in {sorted(entry.allowed_regions)}"


def _eval_set_requirement(
    required: frozenset[str], provided: frozenset[str] | None, noun: str
) -> str:
    """Shared shape for the two set-membership environment gates.

    Order matters. An entry requiring nothing passes **before** the provided set is
    consulted, so an undeclared deployment does not flag entries with no
    requirement at all. Only when something *is* required does unknown-ness
    become a refusal — and it says it is unverifiable rather than naming a
    fabricated absence.
    """
    if not required:
        return ""
    if provided is None:
        return f"deployment {noun} are not declared, so {', '.join(sorted(required))} cannot be verified"
    missing = sorted(required - provided)
    return f"missing {noun}: {', '.join(missing)}" if missing else ""


def _eval_capabilities(_gate: Gate, _verb: Verb, entry: EntryState, env: RequestEnv) -> str:
    return _eval_set_requirement(entry.required_capabilities, env.capabilities, "capabilities")


def _eval_integrations(_gate: Gate, _verb: Verb, entry: EntryState, env: RequestEnv) -> str:
    return _eval_set_requirement(entry.required_integrations, env.integrations, "integrations")


def _version_tuple(text: str) -> tuple[int, ...]:
    parts: list[int] = []
    for chunk in str(text).split("."):
        digits = "".join(c for c in chunk if c.isdigit())
        parts.append(int(digits) if digits else 0)
    return tuple(parts)


def _eval_min_platform_version(_gate: Gate, _verb: Verb, entry: EntryState, env: RequestEnv) -> str:
    required = entry.min_platform_version
    if not required:
        return ""
    if not env.platform_version:
        return "platform version is unknown"
    if _version_tuple(env.platform_version) >= _version_tuple(required):
        return ""
    return f"platform version {env.platform_version} is below the required {required}"


_Evaluator = Callable[[Gate, str, EntryState, RequestEnv], str]

_EVALUATORS: Mapping[PredicateKind, _Evaluator] = {
    PredicateKind.PUBLICATION_PUBLISHED: _eval_publication,
    PredicateKind.AVAILABILITY_STATE_ALLOWED: _eval_availability_state,
    PredicateKind.TENANT_TARGETING: _eval_tenant_targeting,
    PredicateKind.REGION_ALLOWED: _eval_region,
    PredicateKind.CAPABILITIES_SATISFIED: _eval_capabilities,
    PredicateKind.INTEGRATIONS_SATISFIED: _eval_integrations,
    PredicateKind.MIN_PLATFORM_VERSION: _eval_min_platform_version,
}


def evaluate(verb: Verb, entry: EntryState, env: RequestEnv) -> Decision:
    """Evaluate the specification for ``verb``; first failing gate wins.

    Returns the first ``NOT_FOUND`` if any exclusion gate fails, else the first
    ``BLOCKED`` if any environment gate fails, else ``ALLOW`` — the gate order in
    :data:`_GATES` is what guarantees exclusion precedence.
    """
    for gate in gates_for(verb):
        reason = _EVALUATORS[gate.predicate](gate, verb, entry, env)
        if reason:
            return Decision(outcome=gate.effect, gate=gate.name, detail=reason)
    return Decision(outcome=Outcome.ALLOW)


# ---------------------------------------------------------------------------
# Evaluator #2 — the browse compiler
#
# Only exclusion gates are compiled. Environment gates are deliberately absent
# from the query: a region-blocked or capability-short entry must still be
# returned so browse can flag it (AC: "visible and flagged"). Filtering them out
# here would silently hide entries the product promises to show.
# ---------------------------------------------------------------------------


def _compile_publication(gate: Gate, _env: RequestEnv) -> dict[str, Any] | None:
    return {"term": {gate.doc_field: "published"}}


def _compile_availability_state(gate: Gate, _env: RequestEnv) -> dict[str, Any] | None:
    allowed = sorted(gate.params["allowed_by_verb"]["browse"])
    return {"terms": {gate.doc_field: allowed}}


def _compile_tenant_targeting(_gate: Gate, env: RequestEnv) -> dict[str, Any] | None:
    tenant = env.tenant_id
    return {
        "bool": {
            "should": [
                {"term": {"tenant_availability_mode": "all_tenants"}},
                {
                    "bool": {
                        "must": [
                            {"term": {"tenant_availability_mode": "allow_tenants"}},
                            {"term": {"allow_tenant_ids": tenant}},
                        ]
                    }
                },
                {
                    "bool": {
                        "must": [{"term": {"tenant_availability_mode": "deny_tenants"}}],
                        "must_not": [{"term": {"deny_tenant_ids": tenant}}],
                    }
                },
            ],
            "minimum_should_match": 1,
        }
    }


def _compile_flag_only(_gate: Gate, _env: RequestEnv) -> dict[str, Any] | None:
    """An environment gate contributes nothing to the browse query.

    Named rather than an inline ``lambda: None`` so the intent is legible: these
    entries must still be *returned* by browse so they can be flagged. Compiling
    them into the filter would hide entries the product promises to show.
    """
    return None


_Compiler = Callable[[Gate, RequestEnv], "dict[str, Any] | None"]

#: Environment gates compile to ``None`` — see the section note above. They are
#: registered explicitly rather than omitted so a new gate cannot be added
#: without a deliberate decision about the browse query.
_COMPILERS: Mapping[PredicateKind, _Compiler] = {
    PredicateKind.PUBLICATION_PUBLISHED: _compile_publication,
    PredicateKind.AVAILABILITY_STATE_ALLOWED: _compile_availability_state,
    PredicateKind.TENANT_TARGETING: _compile_tenant_targeting,
    PredicateKind.REGION_ALLOWED: _compile_flag_only,
    PredicateKind.CAPABILITIES_SATISFIED: _compile_flag_only,
    PredicateKind.INTEGRATIONS_SATISFIED: _compile_flag_only,
    PredicateKind.MIN_PLATFORM_VERSION: _compile_flag_only,
}


def compile_browse_filter(env: RequestEnv) -> list[dict[str, Any]]:
    """Compile the ``browse`` gates into OpenSearch filter clauses.

    This is the single source for the browse visibility clause — it is derived
    from the same gate list the point-read path evaluates, so the two cannot
    disagree about *which* gates exist.
    """
    clauses: list[dict[str, Any]] = []
    for gate in gates_for("browse"):
        clause = _COMPILERS[gate.predicate](gate, env)
        if clause is not None:
            clauses.append(clause)
    return clauses


# ---------------------------------------------------------------------------
# Spec self-check — a gate with no implementation must fail at import, not in
# production. This is what makes the specification's "neither evaluator may express a gate
# absent from the specification" enforceable.
# ---------------------------------------------------------------------------

_missing_eval = {g.predicate for g in _GATES} - set(_EVALUATORS)
_missing_compile = {g.predicate for g in _GATES} - set(_COMPILERS)
if _missing_eval or _missing_compile:  # pragma: no cover — import-time guard
    raise RuntimeError(
        "availability specification is incomplete: "
        f"missing evaluators={sorted(_missing_eval)} compilers={sorted(_missing_compile)}"
    )
for _gate in _GATES:  # pragma: no cover — import-time guard
    if _gate.predicate is PredicateKind.AVAILABILITY_STATE_ALLOWED:
        _by_verb = _gate.params.get("allowed_by_verb", {})
        if set(_by_verb) != set(VERBS):
            raise RuntimeError(
                f"gate {_gate.name!r} must declare allowed states for every verb; "
                f"got {sorted(_by_verb)}"
            )


# ---------------------------------------------------------------------------
# Adapters — build the specification's inputs from the shapes callers hold
# ---------------------------------------------------------------------------


def _as_frozenset(value: Iterable[str] | None) -> frozenset[str]:
    return frozenset(value or ())


def entry_state_from_root(entry: object) -> EntryState:
    """Build an :class:`EntryState` from a Package / StandaloneResourceRoot."""
    targeting = getattr(entry, "tenant_availability", None)
    mode = getattr(targeting, "mode", "all_tenants") if targeting else "all_tenants"
    ids = getattr(targeting, "tenant_ids", ()) if targeting else ()
    return EntryState(
        publication_state=getattr(entry, "publication_state", "published"),
        availability_state=getattr(entry, "availability_state", "active"),
        targeting_mode=mode,
        targeted_tenant_ids=_as_frozenset(ids),
        allowed_regions=_as_frozenset(getattr(entry, "allowed_regions", ())),
        required_capabilities=_as_frozenset(getattr(entry, "required_capabilities", ())),
        required_integrations=_as_frozenset(getattr(entry, "required_integrations", ())),
        min_platform_version=getattr(entry, "min_platform_version", None),
    )


def entry_state_for_release(root: object, release: object) -> EntryState:
    """Compose the facts for a *release* of an entry.

    The two records own different halves of the answer and neither is sufficient
    alone. Publication, availability state and per-tenant targeting are governed
    on the **root** — that is where the availability admin writes and where
    "who may see this entry at all" lives. The environment requirements are
    governed on the **release**, because they are properties of the compiled
    artifact and legitimately differ between versions (1.0.0 may run anywhere,
    2.0.0 may need a newer platform).

    Evaluating either record alone is a real failure: the release alone carries no
    targeting, so an excluded tenant would pass; the root alone carries no
    ``min_platform_version``, so a version gate would never fire.
    """
    root_state = entry_state_from_root(root)
    release_state = entry_state_from_root(release)
    return EntryState(
        publication_state=root_state.publication_state,
        availability_state=root_state.availability_state,
        targeting_mode=root_state.targeting_mode,
        targeted_tenant_ids=root_state.targeted_tenant_ids,
        allowed_regions=release_state.allowed_regions or root_state.allowed_regions,
        required_capabilities=(
            release_state.required_capabilities or root_state.required_capabilities
        ),
        required_integrations=(
            release_state.required_integrations or root_state.required_integrations
        ),
        min_platform_version=release_state.min_platform_version,
    )


def entry_state_from_browse_doc(doc: Mapping[str, Any]) -> EntryState:
    """Build an :class:`EntryState` from a projected browse document.

    Lets the same specification be re-checked against a projection hit, so a
    stale read model cannot widen visibility beyond what the gates allow.
    """
    mode = doc.get("tenant_availability_mode", "all_tenants")
    if mode == "allow_tenants":
        ids: Sequence[str] = doc.get("allow_tenant_ids") or ()
    elif mode == "deny_tenants":
        ids = doc.get("deny_tenant_ids") or ()
    else:
        ids = ()
    return EntryState(
        publication_state=doc.get("publication_state", "published"),
        availability_state=doc.get("availability_state", "active"),
        targeting_mode=mode,
        targeted_tenant_ids=_as_frozenset(ids),
        allowed_regions=_as_frozenset(doc.get("allowed_regions")),
        required_capabilities=_as_frozenset(doc.get("required_capabilities")),
        required_integrations=_as_frozenset(doc.get("required_integrations")),
        min_platform_version=doc.get("min_platform_version"),
    )


# ---------------------------------------------------------------------------
# Back-compatible helpers — now thin wrappers over the specification so there is
# still exactly one rule.
# ---------------------------------------------------------------------------


def is_visible_to_tenant(
    *,
    tenant_id: str,
    availability_state: str,
    publication_state: str,
    mode: str,
    tenant_ids: Iterable[str],
    verb: Verb = "browse",
) -> bool:
    """Whether the entry is visible to ``tenant_id`` under ``verb`` (default browse)."""
    entry = EntryState(
        publication_state=publication_state,
        availability_state=availability_state,
        targeting_mode=mode,
        targeted_tenant_ids=_as_frozenset(tenant_ids),
    )
    return evaluate(verb, entry, RequestEnv(tenant_id=tenant_id)).visible


def entry_visible_to_tenant(entry: object, tenant_id: str, *, verb: Verb = "detail") -> bool:
    """Whether a root entity is visible to ``tenant_id``.

    Defaults to the ``detail`` verb because every caller is a point read — and
    ``detail`` admits ``hidden``, which browse must not.
    """
    return evaluate(verb, entry_state_from_root(entry), RequestEnv(tenant_id=tenant_id)).visible
