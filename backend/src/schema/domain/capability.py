"""Capability vocabulary, defaults and the rung ceilings.

Pure functions — no AWS imports:

- the declared capability vocabularies (``ALLOWED_*``) and the type-aware
  defaults (``default_operators_for_type``, ``default_keyword_eligible_for_type``,
  ``default_match_strategies_for_type``) that the capabilities document fills in
  when a field declares nothing;
- ``validate_default_key_policy()`` — ordered fallback keys must resolve to
  real field names or the intrinsic ``"id"``;
- the three physical rungs and the authoring-time flat-rung guard.

The vocabularies and defaults moved here from the deleted legacy ``models.py``;
the retired field builder, presentation builder and capability-floor projection were
deleted with the legacy schema model.

"""

from __future__ import annotations

from domain.errors import SchemaValidationError

__all__ = [
    "ALLOWED_KEYWORD_ELIGIBLE",
    "ALLOWED_MATCH_STRATEGIES",
    "ALLOWED_OPERATORS",
    "ALLOWED_RESULT_RETURN_ELIGIBLE",
    "default_keyword_eligible_for_type",
    "default_match_strategies_for_type",
    "default_operators_for_type",
    "validate_default_key_policy",
    # the three rungs
    "RUNGS",
    "RUNG_BOUND",
    "RUNG_FLAT",
    "RUNG_RESIDUAL",
    "FlatRungCapabilityRefused",
    "RungCapabilityRefused",
    "assert_capabilities_within_rung",
    "capabilities_for_rung",
    "rung_for_field_type",
]

# ---------------------------------------------------------------------------
# Capability contract constants
# ---------------------------------------------------------------------------
# The four declared match strategies. This is *declared* metadata
# only — the resolver never interprets it; it rides the resolved artifact so
# search/mention consumers know which strategies are legal to attempt.
ALLOWED_MATCH_STRATEGIES: frozenset[str] = frozenset({"exact", "prefix", "alias", "semantic"})

# ---------------------------------------------------------------------------
# The first release search-capability vocabularies
# ---------------------------------------------------------------------------
# Schema declares the ceiling; a profile narrows it. Nothing here grants a
# query clause — only an activated projection binding does.
ALLOWED_KEYWORD_ELIGIBLE: frozenset[str] = frozenset({"none", "exactOnly", "fullText"})
ALLOWED_RESULT_RETURN_ELIGIBLE: frozenset[str] = frozenset({"always", "authorizedOnly", "never"})
#: Operators a profile may expose. Deliberately small and typed — no raw DSL.
ALLOWED_OPERATORS: frozenset[str] = frozenset(
    {"equals", "notEquals", "containsAny", "containsAll", "gte", "lte", "between", "exists"}
)

#: Default operator set per field type, so a schema author need not enumerate
#: them. Mirrors the type-aware match-strategy defaults above.
_OPERATOR_DEFAULTS: dict[str, tuple[str, ...]] = {
    "string": ("equals", "notEquals", "containsAny"),
    "enum": ("equals", "notEquals", "containsAny"),
    "array": ("containsAny", "containsAll"),
    "reference": ("equals", "containsAny"),
    "number": ("equals", "gte", "lte", "between"),
    "date": ("gte", "lte", "between"),
    "datetime": ("gte", "lte", "between"),
    "timecode": ("gte", "lte", "between"),
    "timerange": ("gte", "lte", "between"),
    "boolean": ("equals",),
}


def default_operators_for_type(field_type: str) -> tuple[str, ...]:
    """Default ``allowed_operators`` for a field type."""
    return _OPERATOR_DEFAULTS.get((field_type or "string").lower(), ("equals",))


def default_keyword_eligible_for_type(field_type: str, *, searchable: bool) -> str:
    """Default ``keyword_eligible`` from the legacy ``searchable`` spine.

    A non-searchable field is ``"none"``. A searchable free-text-ish field is
    ``"fullText"``; enums/references/ids are ``"exactOnly"`` because analyzing
    them produces nonsense matches. This keeps ``searchable`` authoritative as
    the spine while giving the query builder the precision it needs.
    """
    if not searchable:
        return "none"
    ftype = (field_type or "string").lower()
    if ftype in {"enum", "reference", "boolean"}:
        return "exactOnly"
    if ftype in {"number", "date", "datetime", "timecode", "timerange"}:
        return "none"
    return "fullText"


# Type-aware defaults:
#   string           → ["exact", "prefix"]
#   enum / reference → ["exact"]
#   *id-like* fields collapse to ["exact"]; the resolver treats a field's
#   ``name`` ending in "Id"/"ID"/"_id" or exactly "id" as id-like so
#   entity-identifier fields (``personId`` etc.) don't get prefix-matched.
_STRING_DEFAULTS: tuple[str, ...] = ("exact", "prefix")
_EXACT_ONLY_DEFAULTS: tuple[str, ...] = ("exact",)


def default_match_strategies_for_type(field_type: str, name: str = "") -> list[str]:
    """Return the type-aware default ``matchStrategies`` list.

    - ``string`` → ``["exact", "prefix"]`` unless the field name is id-like,
      in which case → ``["exact"]``.
    - ``enum`` / ``reference`` → ``["exact"]``.
    - Everything else → ``[]`` (no declared strategy; the field is not a
      typical mention target).
    """
    if field_type in ("enum", "reference"):
        return list(_EXACT_ONLY_DEFAULTS)
    if field_type == "string":
        lower = name.lower()
        if lower == "id" or lower.endswith("id") or lower.endswith("_id"):
            return list(_EXACT_ONLY_DEFAULTS)
        return list(_STRING_DEFAULTS)
    return []


def validate_default_key_policy(
    default_key_policy: list[str],
    resolved_field_names: set[str],
) -> None:
    """Validate ``defaultKeyPolicy`` against resolved field names.

    Each entry must be a non-empty string that either names a resolved field
    or equals the intrinsic ``"id"`` — the ordered fallback mentions consult
    when no key is supplied. The list may be empty (the common case is a
    singleton).
    """
    if not default_key_policy:
        return
    if not isinstance(default_key_policy, list):
        raise SchemaValidationError(
            "defaultKeyPolicy must be a list of resolved field names.",
            error_code="SCHEMA_VALIDATION_ERROR",
            field="defaultKeyPolicy",
        )
    for i, key in enumerate(default_key_policy):
        if not isinstance(key, str) or not key:
            raise SchemaValidationError(
                f"defaultKeyPolicy[{i}] must be a non-empty string.",
                error_code="SCHEMA_VALIDATION_ERROR",
                field="defaultKeyPolicy",
            )
        if key == "id":
            continue
        if key not in resolved_field_names:
            raise SchemaValidationError(
                f"defaultKeyPolicy[{i}]={key!r} does not match any resolved "
                "field name (nor the intrinsic 'id').",
                error_code="SCHEMA_VALIDATION_ERROR",
                field="defaultKeyPolicy",
            )


# ---------------------------------------------------------------------------
# the three rungs, and the AUTHORING-TIME flat-rung guard
# ---------------------------------------------------------------------------
# A field sits on one of three physical rungs: `residual` (stored, invisible),
# `flat` (one `flat_object` mapping entry however many keys it holds), or `bound`
# (typed, fully queryable).
#
# **THE GUARD MUST BE AT AUTHORING TIME, AND THIS IS NOT A PREFERENCE.** Verified
# on OpenSearch 3.3.0 against a real `flat_object`:
#
#   * `range: {gte: -20}` **matched a stored value of `-23.0`** — the comparison is
#     ASCII, so `"-23.0" >= "-20"` is true as a string. The query succeeds and
#     returns wrong rows.
#   * a `terms` aggregation returned **empty buckets with no error** — which is
#     Bug 1's exact signature, and indistinguishable from "no values exist".
#   * `sort` does error, but as `illegal_argument_exception: cannot write xcontent
#     for unknown value of type class java.lang.Object` — not a diagnostic anybody
#     can act on.
#
# So by query time **there is no signal left to detect**. Two of the three failures
# are silent and the third is unreadable, which is why this cannot be a query-time
# degradation and has to be refused while the author is still deciding.
#
# Promotion to `bound` is what lifts the ceiling, and that is a
# **search-plane** operation: the stored value never moves, a typed sibling path is
# added, and the namespace is reindexed.

#: The three physical rungs, in increasing capability.
RUNG_RESIDUAL = "residual"
RUNG_FLAT = "flat"
RUNG_BOUND = "bound"

RUNGS: tuple[str, ...] = (RUNG_RESIDUAL, RUNG_FLAT, RUNG_BOUND)

#: Capability ceilings per rung. A **ceiling**, not a default: a field may declare
#: less, never more, and :func:`capabilities_for_rung` returns what is physically
#: achievable rather than what was asked for.
_RUNG_CEILINGS: dict[str, dict[str, bool]] = {
    # Stored and not indexed at all. Nothing is queryable, and `searchable` is false
    # rather than "true but empty" — a field that reports searchable and matches
    # nothing is worse than one that reports the truth.
    RUNG_RESIDUAL: {
        "searchable": False,
        "filterable": False,
        "sortable": False,
        "facetable": False,
        "rangeable": False,
    },
    # One mapping entry however many keys it holds. Free-text works (the values are
    # in `_source` and reachable through the explicitly-written concatenated text
    # field, because `copy_to` cannot source from a `flat_object`).
    # Everything that needs a typed comparison does not.
    RUNG_FLAT: {
        "searchable": True,
        "filterable": False,
        "sortable": False,
        "facetable": False,
        "rangeable": False,
    },
    # Typed and fully queryable.
    RUNG_BOUND: {
        "searchable": True,
        "filterable": True,
        "sortable": True,
        "facetable": True,
        "rangeable": True,
    },
}


class RungCapabilityRefused(SchemaValidationError):
    """An author asked for a capability the field's rung cannot physically deliver.

    Refused rather than downgraded **at authoring time**, because a downgrade would
    have to be discovered later — and two of the three flat-rung failures are silent
    (a wrong-row range match and an empty facet), so there would be nothing to
    discover it from.

    The explanation is **rung-specific**. On the flat rung it names the ASCII
    comparison and the promotion path, because the author's real question is "then how
    do I get this" and the answer is one admin action. On the residual
    rung the answer is different — the field is not indexed at all — and giving the
    flat-rung explanation there would send the author looking for a promotion that is
    not the fix.
    """

    def __init__(self, field_name: str, rung: str, requested: list[str]) -> None:
        asked = ", ".join(sorted(requested))
        if rung == RUNG_FLAT:
            why = (
                "A flat_object compares ASCII, so a range would match wrong rows and a "
                "facet would return empty buckets — both silently. Promote the field to "
                "the bound rung to enable these (one admin action; it adds a typed "
                "sibling path and reindexes the namespace)."
            )
        elif rung == RUNG_RESIDUAL:
            why = (
                "A residual field is stored but not indexed at all, so nothing about it "
                "is queryable. Declare it on the block to move it to the bound rung — "
                "promotion does not apply, because there is no slot to promote from."
            )
        else:
            why = f"Rung {rung!r} does not support it."
        super().__init__(
            f"Field {field_name!r} is on the {rung} rung and cannot be {asked}. {why}",
            field="search",
        )
        self.field_name = field_name
        self.rung = rung
        self.requested = tuple(sorted(requested))


#: Kept as an alias because the flat rung is the case this alias is about and the
#: name reads better at a call site that only handles it. Same class, so a broad
#: ``except RungCapabilityRefused`` still catches it.
FlatRungCapabilityRefused = RungCapabilityRefused


def capabilities_for_rung(rung: str) -> dict[str, bool]:
    """What is **physically achievable** on ``rung``.

    Returns a fresh dict so a caller cannot mutate the ceiling table — that table is
    read by the compiler, the authoring guard and the capabilities projection, and a
    mutation in one would silently change the others.

    An unknown rung is treated as ``residual``: the most restrictive answer, because
    guessing generously about an unrecognised rung is how a capability gets promised
    that nothing delivers.
    """
    return dict(_RUNG_CEILINGS.get(rung, _RUNG_CEILINGS[RUNG_RESIDUAL]))


def rung_for_field_type(field_type: str, *, is_extension_slot_key: bool = False) -> str:
    """Which rung a field of ``field_type`` sits on by default.

    ``openMap`` is the flat rung by definition — that is what the type *means*, and
    it is the author-facing name for the open region that compiles to
    ``flat_object``. A key living **inside** an extension slot is also flat, because
    the slot itself is the single mapping entry.

    Everything else is bound: a declared typed field gets a typed mapping.
    ``residual`` is never a default — it is what a field becomes when a tenant
    stores something the schema does not declare, which is not an authoring choice.
    """
    if is_extension_slot_key or field_type == "openMap":
        return RUNG_FLAT
    return RUNG_BOUND


def assert_capabilities_within_rung(
    *,
    field_name: str,
    rung: str,
    searchable: bool = True,
    filterable: bool = False,
    sortable: bool = False,
    facetable: bool = False,
    rangeable: bool = False,
) -> dict[str, bool]:
    """Refuse capabilities the rung cannot deliver, and return the achievable set.

    Raises:
        FlatRungCapabilityRefused: the author asked for ``facet``, ``sort``,
            ``range`` or ``filter`` on a flat-rung field.

    The return value is the **intersection** of what was asked for and what the rung
    allows, so a caller that catches the refusal and retries with fewer capabilities
    gets a truthful answer rather than its own request echoed back.
    """
    ceiling = capabilities_for_rung(rung)
    requested = {
        "searchable": searchable,
        "filterable": filterable,
        "sortable": sortable,
        "facetable": facetable,
        "rangeable": rangeable,
    }
    over_ceiling = [name for name, asked in requested.items() if asked and not ceiling[name]]
    if over_ceiling:
        raise RungCapabilityRefused(field_name, rung, over_ceiling)
    return {name: asked and ceiling[name] for name, asked in requested.items()}
