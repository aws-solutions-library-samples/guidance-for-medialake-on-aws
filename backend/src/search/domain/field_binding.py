"""Field bindings — the ONLY path from a logical schema field to a query clause.

**The governing rule.** No Search clause is built from a schema name,
an inferred path, or an OpenSearch type convention. Every clause must resolve
through an activated binding, verified against a concrete schema payload and a
concrete projection mapping.

This module replaces the old derivation in ``domain/query.py``
(``doc_field_for`` / ``unmapped_type_for``), which appended ``.keyword`` to every
string-like field name by convention. That convention caused three live bugs:

* **Bug 1** — schema business names (camelCase ``contentDate``) were aggregated
  and filtered verbatim against a ``dynamic: false`` snake_case mapping, so the
  facet returned empty buckets and the filter matched zero documents, silently.
* **Bug 1c** — ``tags`` was mapped as a bare ``keyword`` with no sub-field, yet
  ``doc_field_for("tags", "array")`` returned ``tags.keyword``. Whether
  ``.keyword`` exists is a property of the MAPPING, not of the type, so no rule
  can derive it. Hence ``physical_field`` is stored verbatim.
* **Bug 1d** — a field that was ``sortable`` but not ``filterable`` resolved its
  wire type from the facet spec list only, got ``None``, and fell through to
  ``"<field>.keyword"`` with ``unmapped_type: keyword`` — advertising a sort
  option that was then silently ignored. Hence each operation carries its own
  physical field and the sort type is independent of the facet surface.

**Per-operation physical fields.** A binding does not carry one
``physical_field``; it carries one per operation, because the same logical field
legitimately targets different physical fields for different operations (free-text
on ``title``, facet/sort on ``title.keyword``). That asymmetry is the whole point:

    keyword clause → keyword_query_field
    filter         → filter_field
    facet          → facet_field
    sort           → sort_field
    suggestion     → suggestion_field

**Ownership.** Bindings live on the *projection revision*, not on the
profile — so an index change never rewrites a profile. Index Management owns the
physical mapping and revision; Search owns this executable projection and its
query-time cache. Search never inspects OpenSearch mappings on a live request.

This module is pure: no AWS imports, no I/O.

**The reconciliation half of this module was removed (2026-08-25).** Gone:
``validate_binding`` and its five gates, ``validate_projection``, ``BindingError``,
``BindingViolation``, ``_resolve_path``, ``_mapping_leaf``, ``DOC_VALUED_TYPES``,
``DOC_VALUED_OPERATIONS``, ``EXACT_VALUED_OPERATIONS`` and ``EMPTY_BINDING_SET``.

Two reasons, and the second is the durable one:

* **They had no production caller.** Both gate functions were reachable only from
  their own test file, so the reconciliation this module was named for was never
  actually performed on a live request. The publish gate that *is* live is
  ``config/domain/search_profile.validate_profile``, and it consumes the carriers
  below rather than these gates.
* **The reconciliation problem is now solved upstream, not re-checked here.**
  ``schema/domain/mapping_generator`` derives the physical mapping *from* the field
  declaration, so there is no second artifact for a gate to compare
  against. A gate that verifies a derivation against itself can only ever pass.

What survives is the part that was never reconciliation: the **carriers** that
record which physical field each operation targets. Those are still load-bearing —
per-operation physical fields are exactly what keeps Bug 1c and Bug 1d fixed, and
``query_builder`` resolves every clause through them.

"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum

# ---------------------------------------------------------------------------
# Operations
# ---------------------------------------------------------------------------


class Operation(StrEnum):
    """A query operation a binding may support.

    An operation is enabled on a binding ONLY when the projection mapping can
    actually serve it. ``FACET``/``SORT`` require a doc-valued
    or keyword target; ``KEYWORD`` requires an analyzed text target.
    """

    KEYWORD = "keyword"
    FILTER = "filter"
    FACET = "facet"
    SORT = "sort"
    SUGGEST = "suggest"
    HIGHLIGHT = "highlight"
    EXACT_LOOKUP = "exactLookup"


#: ``unmapped_type`` per physical mapping type, so a sort against a field absent
#: from a freshly-created index is a no-op rather than a 400. Unlike the old
#: ``_UNMAPPED_FOR_TYPE``, this keys off the PHYSICAL mapping type recorded on
#: the binding — not a guessed wire type.
_UNMAPPED_FOR_MAPPING_TYPE: dict[str, str] = {
    "keyword": "keyword",
    "long": "long",
    "integer": "long",
    "short": "long",
    "byte": "long",
    "double": "double",
    "float": "double",
    "date": "date",
    "boolean": "boolean",
}


# ---------------------------------------------------------------------------
# Field binding
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class FieldBinding:
    """One logical schema field, bound to concrete physical fields per operation.

    ``field_id`` is the immutable minted schema id (``fld-{schema-stem}-{name}``),
    never a dotted semantic name — a dotted ``fieldId`` reads as plausible and is
    always wrong, which is why :func:`validate_binding` rejects it.

    ``source_path`` is the version-specific extraction instruction for the
    INDEXER (e.g. ``payload.label``); it never participates in query building.
    """

    field_id: str
    projection: str
    projection_revision: int
    mapping_type: str
    #: Per-operation physical targets. Absent operation ⇒ unsupported ⇒ no clause.
    operation_fields: dict[Operation, str] = field(default_factory=dict)
    #: Indexer-side extraction path. None for fields already at the doc root.
    source_path: str | None = None
    #: Named normalizer applied at index + query time.
    normalizer: str | None = None
    #: Display/logical name, for plan and coverage reporting only.
    logical_name: str | None = None
    #: Mapping type of the SORT target, when it differs from ``mapping_type``.
    #:
    #: A ``text`` field sorts on its ``keyword`` sub-field, so the sort clause's
    #: ``unmapped_type`` must be ``keyword`` even though the field itself is
    #: ``text`` (``text`` is not a valid ``unmapped_type`` — declaring it makes
    #: the sort 400 on an index missing the field, which is exactly the failure
    #: the declaration exists to prevent). Defaults to ``mapping_type``.
    sort_mapping_type: str | None = None

    def supports(self, operation: Operation) -> bool:
        return operation in self.operation_fields

    def field_for(self, operation: Operation) -> str | None:
        """The physical field for an operation, or None when unsupported.

        Returning None is the fail-closed path: the caller must omit the clause
        and record the omission in the search plan, never fall back to
        a derived name.
        """
        return self.operation_fields.get(operation)

    def unmapped_type(self) -> str | None:
        """``unmapped_type`` for a sort clause, from the SORT TARGET's type.

        Falls back to ``mapping_type``, then to ``keyword`` when the sort target
        is a sub-field of a ``text`` field — the only mapping type that is never
        itself sortable. Returning ``None`` would drop the declaration and
        reintroduce the 400-on-a-fresh-index failure.
        """
        candidate = self.sort_mapping_type or self.mapping_type
        resolved = _UNMAPPED_FOR_MAPPING_TYPE.get(candidate)
        if resolved is not None:
            return resolved
        sort_target = self.operation_fields.get(Operation.SORT)
        if candidate == "text" and sort_target and sort_target.endswith(".keyword"):
            return "keyword"
        return None


# ---------------------------------------------------------------------------
# The resolver — a projection revision's activated bindings
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class BindingProjection:
    """The activated bindings for one projection revision.

    This is the query builder's ONLY field input. It is built by an
    EventBridge-fed worker inside the search domain from
    ``ProjectionRevisionActivated`` and cached with a short TTL — never read
    synchronously from another domain on the query path.
    """

    projection: str
    revision: int
    manifest_hash: str
    bindings: dict[str, FieldBinding] = field(default_factory=dict)

    def get(self, field_id: str) -> FieldBinding | None:
        return self.bindings.get(field_id)

    def resolve(self, field_id: str, operation: Operation) -> str | None:
        """Physical field for (field_id, operation), or None if unbound.

        None means "emit no clause and record it" — there is deliberately no
        fallback, because a fallback is what made Bugs 1/1c/1d silent.
        """
        binding = self.bindings.get(field_id)
        if binding is None:
            return None
        return binding.field_for(operation)

    def supported(self, operation: Operation) -> list[FieldBinding]:
        """Every binding supporting an operation, in stable field-id order."""
        return [b for _, b in sorted(self.bindings.items()) if b.supports(operation)]

    def field_count(self) -> int:
        """Distinct physical fields bound — the capacity-gate input."""
        return len({f for b in self.bindings.values() for f in b.operation_fields.values()})


#: An empty projection. Explicitly NOT a degraded-but-usable state: with no
#: bindings the query builder can emit no clauses, so the caller must return
#: 503 PROFILE_UNAVAILABLE rather than silently searching a default field
#: (this is what replaces the old `_FALLBACK_SEARCHABLE = ["title"]`).
EMPTY_PROJECTION = BindingProjection(projection="", revision=0, manifest_hash="")


@dataclass(frozen=True)
class BindingSet:
    """Every projection's activated bindings, keyed by projection id.

    Retrieval fans out across projections, and **a logical field is bound in exactly one of
    them**. So a single :class:`BindingProjection` can only answer questions about one
    channel; asked about another, it reports every field as unbound. That is not a coverage
    gap, it is the wrong question — and answering it anyway is how a completely healthy
    blended profile came to be refused with ``noUsableKeywordField``.

    Two resolution rules, and the difference between them is the whole reason this type
    exists:

    * **A channel's keyword fields resolve in that channel's projection ONLY**
      (:meth:`of`). A clause compiled against the wrong index either matches nothing or
      fails the request outright, so borrowing another projection's binding would be worse
      than reporting the field missing.
    * **A profile-level field resolves if ANY projection binds it** (:meth:`resolve_any`).
      Facets, sorts, suggestions and scope filters are dispatched per channel and their
      results merged, so a facet bound in one projection works there and contributes no
      buckets elsewhere. Requiring every projection to bind it would refuse legitimate
      facets; requiring none would expose controls nothing can answer.
    """

    by_projection: dict[str, BindingProjection] = field(default_factory=dict)

    @classmethod
    def single(cls, bindings: BindingProjection) -> BindingSet:
        """A set holding one projection — for a genuinely single-channel caller.

        Named rather than implicit so a single-projection call site is a visible choice.
        The bug this type fixes was invisible precisely because passing one projection
        looked like the normal thing to do.
        """
        return cls({bindings.projection: bindings})

    def of(self, projection: str) -> BindingProjection:
        """One projection's bindings, or the empty projection when it is absent.

        Empty rather than raising: a projection whose bindings have not been activated yet
        reports every field unbound, which the publish gate turns into a named
        degradation. Raising would take the whole profile offline for a lane that is
        merely not ready.
        """
        return self.by_projection.get(projection, EMPTY_PROJECTION)

    def resolve_any(self, field_id: str, operation: Operation) -> tuple[str, str] | None:
        """``(projection, physical_field)`` for the first projection that binds this.

        Projections are visited in sorted order so the answer is stable — an unstable
        choice would make a facet resolve against different indexes on different requests
        and report different labels for one field.
        """
        for projection in sorted(self.by_projection):
            physical = self.by_projection[projection].resolve(field_id, operation)
            if physical is not None:
                return projection, physical
        return None

    def binding_for(self, field_id: str) -> FieldBinding | None:
        """The first projection's binding for this field, in sorted projection order.

        For REPORTING only — labels and coverage. A clause must never resolve through this,
        because the physical field differs per projection and this cannot say which one the
        caller is about to query.
        """
        for projection in sorted(self.by_projection):
            binding = self.by_projection[projection].get(field_id)
            if binding is not None:
                return binding
        return None

    def all_bindings(self) -> dict[str, FieldBinding]:
        """Every binding across every projection, keyed by field id. REPORTING only.

        Exists because three call sites reached for a `.bindings` attribute this type never
        had — `BindingSet` replaced a single `BindingProjection` and they were not updated —
        so `GET /config/settings/search/fields` and the publish gate's capability ceiling both
        raised `AttributeError` and answered `500`. A named method rather than three ad-hoc
        loops over `by_projection`, so the merge rule is stated once.

        Merging by field id is safe **because a logical field is bound in exactly one
        projection**; that is the same premise `resolve_any` rests on. Sorted projection order
        makes the pick deterministic if that premise is ever violated, rather than depending on
        dict order.

        For REPORTING only, exactly like :meth:`binding_for`: a clause must resolve through
        :meth:`of` because the physical field differs per projection, and this cannot say which
        index the caller is about to query.
        """
        merged: dict[str, FieldBinding] = {}
        for projection in sorted(self.by_projection):
            for field_id, binding in self.by_projection[projection].bindings.items():
                merged.setdefault(field_id, binding)
        return merged

    def projections(self) -> tuple[str, ...]:
        return tuple(sorted(self.by_projection))

    def as_wire(self) -> list[dict[str, object]]:
        """Provenance for the response: EVERY projection this set validated against.

        A list, not one entry, because there is no longer a single projection a profile
        resolves to. Reporting one id while validating against three is a claim an operator
        cannot check — and the id it would report is whichever happened to sort first, so a
        coverage report would name `asset` for a failure in the segment lane.
        """
        return [
            {
                "projectionId": projection,
                "revision": self.by_projection[projection].revision,
                "manifestHash": self.by_projection[projection].manifest_hash,
            }
            for projection in sorted(self.by_projection)
        ]

    def is_empty(self) -> bool:
        """Whether nothing is bound anywhere — the 503 condition, not a degradation."""
        return not any(p.bindings for p in self.by_projection.values())


# ---------------------------------------------------------------------------
# Validation — the publish-time gate
# ---------------------------------------------------------------------------
