"""The ONE semantic validator for View Definitions.

Pure Python: no AWS, no HTTP, no repository. Everything it resolves against
arrives as an injected :class:`ResolutionInputs`, which is what lets the same
function run at every call site — editor saves, the public create/update path
that template import rides, the publish gate, and the wizard
and the AI generator. One validator, five call sites, no second opinion.

## Structural vs semantic — why this module has to exist

``view_definitions.validate_definition`` checks the document against the pinned
JSON Schema. That stage is deliberately permissive about meaning: ``bindings`` is
an **open object** in the contract, so *any* binding shape passes it, and the
schema itself defers seven rules by name ("all-or-nothing grouping is a semantic
rule", "defaultDepth membership is a semantic rule", "previewSize ≤ pageSize is a
semantic rule", …). Everything the schema defers lands here.

## Findings, not exceptions

Every rule contributes to a list. A definition with six mistakes reports six
findings, because the editor marks every failing control at once — the same
reason ``validate_definition`` returns a list rather than raising on the first
error. Each finding carries:

* a **distinct ``ENTITYVIEW-0xx`` code** per rule (the AC's requirement), so a
  client can branch on the rule rather than parsing prose;
* ``field``, the dotted JSON path into the definition (``sections.2.bindings``) —
  the same addressing convention ``FieldError`` established, which is what lets
  the editor anchor an error to a canvas section AND an inspector control;
* a **severity**. ``blocking`` refuses the write; ``warning`` is reported and
  allowed. The split exists because one rule genuinely cannot be enforced yet
  (see the workflow note below) and refusing on it would block every publish.

## The rule that is NOT enforced, and why saying so matters

``actions[].workflowId`` must resolve against a local workflow-existence
projection. That projection now exists — so the rule now FIRES
rather than being structurally silent — and deliberately left it ADVISORY. The
projection's completeness marker means "events have been flowing", not "every
workflow that ever existed is here", so an id it cannot find might be deleted or
might merely predate the projection; refusing a save on the second reading would
block correctly-authored work. See :data:`WORKFLOW_RULE_IS_ADVISORY` for the full
argument and the condition under which flipping it becomes correct.

The consequence an author actually sees is the drift plane's
``FLAG_WORKFLOW_MISSING`` on the management surface, and the consequence a READER
sees is that the action is not offered — which is the contract's "never render broken
affordances" satisfied without refusing anyone a write. The action-slot evaluation made that
reader-side half precise: ``summary.actionSlots`` (``domain/action_slots.py``)
withholds the individual slot whose ``workflowId`` the projection holds a deletion
TOMBSTONE for. It refutes only on EVIDENCE — an id the projection has never heard
of is offered, because an unbackfilled projection knows nothing rather than
knowing there is nothing.

There used to be a second, coarser layer beside it: ``summary.actions.runWorkflow``,
a tenant-wide gate that stayed CLOSED while the projection knew of no live workflow.
It has been removed. The header menu change deleted its only readers in the same change that added
the per-slot evaluation, so the two postures never composed in the first place — and
the reason they were never merged into one is that either posture applied to BOTH
questions is wrong. Failing closed on ignorance per slot would hide every action in a
tenant the projection has not heard from; refuting only on evidence tenant-wide would
have offered a surface with nothing behind it.

## Never false-flag an unresolvable type

Field-level rules need the type's actual field set. When
``inputs.field_sets`` is ``None`` — or has no entry for the type — every
field-existence and field-type rule **skips**, and :func:`unresolved_field_set`
reports why. That is deliberate and it is the AC's "capped types are
distinguished from drifted and never false-flagged" clause, satisfied from the
other side: rather than reading a truncation marker (the Schema Service exposes
none — a coordinated ask), we only ever accuse a binding when we hold a complete,
authoritative field set for its type. An incomplete answer produces silence, not
a false accusation.

"""

from __future__ import annotations

from dataclasses import dataclass
from dataclasses import field as dataclass_field
from typing import Any

__all__ = [
    "ASSET_COMPONENTS",
    "COMPONENT_CONTRACTS",
    "CONTENT_COMPONENTS",
    "DEFAULT_PAGE_SIZE",
    "MAX_VISIBLE_SECTIONS",
    "SEVERITY_BLOCKING",
    "ROW_COMPONENTS",
    "SEVERITY_WARNING",
    "WORKFLOW_RULE_IS_ADVISORY",
    "ComponentContract",
    "FieldSet",
    "ResolutionInputs",
    "SemanticFinding",
    "blocking_findings",
    "publish_gate_findings",
    "unresolved_field_set",
    "validate_semantics",
]

SEVERITY_BLOCKING = "blocking"
SEVERITY_WARNING = "warning"

#: The visible-section budget. Counting is VISIBLE-only (a hidden section
#: costs the reader nothing), and the header never counts — it is not a section.
MAX_VISIBLE_SECTIONS = 30

#: ``relationshipProfile.pageSize``'s contract default, mirrored here because
#: jsonschema does not inject defaults into the document this validator reads.
DEFAULT_PAGE_SIZE = 25

#: ``relationshipProfile.pageSize``'s contract ceiling, mirrored for the same
#: reason ``DEFAULT_PAGE_SIZE`` is: the ``bindings`` channel an asset section uses is an
#: OPEN object, so no ``maximum`` in the schema reaches it.
#:
#: The number has three homes and they have to agree: this one, the contract's
#: ``relationshipProfile.pageSize.maximum``, and ``section_common.MAX_PAGE_SIZE`` — which
#: is the route, and 400s above it rather than clamping. Not imported from there because
#: the domain layer does not read the API layer; asserted equal instead, in
#: ``test_contract_matches_its_readers``.
MAX_PAGE_SIZE = 100

#: Ceilings for ``numeric_bindings`` keys. Without one, ``pageSize: 500`` validated clean
#: and then rendered 100 — the frontend clamps at ``MAX_PAGE_SIZE`` and the route refuses
#: above it, so the published definition did not describe what the reader saw. ``previewSize``
#: has no ceiling of its own here for the same reason its ``relationshipProfile`` twin has
#: none in the contract: it is bounded by ``pageSize``, which the arithmetic rule below
#: enforces on both channels.
NUMERIC_BINDING_MAXIMA: dict[str, int] = {"pageSize": MAX_PAGE_SIZE}

#: Whether a workflow reference the projection cannot find is a WARNING rather than a
#: refusal.
#:
#: ## The projection exists and deliberately did NOT flip this
#:
#: This constant was first left expecting the opposite — "flip it when the projection
#: lands" — and the projection landing is what made the flip's cost visible.
#:
#: The projection is complete only in a specific and limited sense. It is fed by
#: `media-lake.pipelines` lifecycle events, and its completeness marker means *events have
#: been flowing since the first reconciliation*, not *every workflow that has ever existed
#: is in here*. A full backfill would need an internal, IAM-authorized "list this tenant's
#: workflow ids" route on the pipelines domain; the public routes are JWT-capability gated
#: (``pipelines:list``) and a SigV4 service principal carries no JWT claims, so a backfill
#: built on them would 403 on every account. That route does not exist yet, and it is filed.
#:
#: So an id this rule cannot find has two explanations — the workflow was deleted, or it
#: predates the projection — and blocking on the second one refuses a *correctly authored*
#: definition. That is the never-false-flag rule broken in its most expensive direction: not
#: a phantom warning, a save the author cannot complete.
#:
#: The AC asks for the other thing anyway. The requirement is "missing workflows **flag** the view via
#: lifecycle events, never render broken affordances", and the drift plane is where that flag
#: now lives (``view_drift.FLAG_WORKFLOW_MISSING``) — visible on the management surface,
#: costing no author a write. The runtime half is ``summary.actionSlots``, which withholds
#: the individual slot whose workflow the projection holds a TOMBSTONE for, and the launch
#: itself is re-authorized by the pipelines domain, which owns existence.
#:
#: Flip it when the backfill route exists and the marker can mean what it says.
WORKFLOW_RULE_IS_ADVISORY = True


# ---------------------------------------------------------------------------
# Findings
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class SemanticFinding:
    """One semantic finding: a rule, where it fired, and how much it matters.

    ``field`` follows ``FieldError``'s dotted-path convention so both stages'
    findings are addressable the same way by the editor.
    """

    code: str
    field: str
    rule: str
    message: str
    severity: str = SEVERITY_BLOCKING

    def to_dict(self) -> dict[str, str]:
        """Serialize for the ``details.errors`` list of the envelope error."""
        return {
            "code": self.code,
            "field": self.field,
            "rule": self.rule,
            "message": self.message,
            "severity": self.severity,
        }


def blocking_findings(findings: list[SemanticFinding]) -> list[SemanticFinding]:
    """The subset that refuses a write. The publish gate is ``not blocking(...)``."""
    return [f for f in findings if f.severity == SEVERITY_BLOCKING]


# ---------------------------------------------------------------------------
# Resolution inputs — everything the validator is NOT allowed to fetch itself
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class FieldSet:
    """One entity type's authoritative field set, from its compiled schema.

    ``types`` maps field name → the Schema Service's DECLARED type token (e.g.
    ``string``, ``date``, ``geoPoint``), which lives in the capabilities document,
    not on the compiled property — the compiler lowers ``geoPoint`` to a JSON
    ``object`` and ``date`` to a ``string``, so the carrier type cannot answer a
    geo/timeline question.

    A type whose artifact could not be resolved must be ABSENT from
    ``ResolutionInputs.field_sets`` rather than present-and-empty — empty means
    "this type genuinely has no fields", a very different claim that would fail
    every binding on the page.
    """

    names: frozenset[str]
    types: dict[str, str] = dataclass_field(default_factory=dict)


@dataclass(frozen=True)
class RelationshipContract:
    """One relationship type's contract: endpoints, liveness, and edge metadata.

    ``edge_fields`` is the set of properties an EDGE of this type carries — the
    thing ``relationshipProfile.edgeFields`` selects from. It is ``None`` when
    unknown, and ``None`` SKIPS the edge-field rule: the ``RELTYPE#`` projection
    row does not store it (the ``SchemaVersionPublished`` event carries the
    endpoint contract but not the version's field list), so it has to be resolved
    from the relationship schema's compiled artifact, and a resolve that fails
    must not accuse a binding. Never an empty frozenset for "unknown" — empty
    means "this relationship carries no edge metadata", which would refuse every
    ``edgeFields`` entry.
    """

    id: str
    source_types: frozenset[str] = frozenset()
    target_types: frozenset[str] = frozenset()
    deprecated: bool = False
    edge_fields: frozenset[str] | None = None
    #: Whether this type is a parent/child contract (the TARGET endpoint is the
    #: parent — ``domain.relationship_types``). No rule in THIS module reads it;
    #: it is carried because ``RELTYPE#`` holds it and the wizard's archetype ladder
    #: opens on it, and a second fact carrier for one boolean would be a second
    #: place the merge semantics have to be re-implemented.
    hierarchy: bool = False


@dataclass(frozen=True)
class ResolutionInputs:
    """Injected facts. Absent facts SKIP their rules; they never fail them."""

    #: Field set per entity type id. ``None`` = resolution was not attempted or
    #: failed wholesale; a missing key = that one type was unresolvable.
    field_sets: dict[str, FieldSet] | None = None
    #: Published relationship types, merged (system-wins) — keyed by id.
    relationship_types: dict[str, RelationshipContract] | None = None
    #: Whether ``relationship_types`` is the catalog this definition will actually
    #: be RESOLVED against.
    #:
    #: True for a tenant-scope view: the tenant's own catalog is exactly what its
    #: pages read. **False for a ``scope: platform`` view**, and not because a read
    #: failed — structurally. Relationship types are *imported per tenant* (only
    #: ``part-of`` is system-seeded), so a platform definition is written against
    #: the SYSTEM partition and later resolved against N tenant catalogs its
    #: author cannot see. Two consequences, both observed on a live account:
    #:
    #: * an id absent here may be imported there — absence proves nothing;
    #: * an id present in BOTH may carry different endpoints, because each tenant
    #:   imported some version of the relationship-type resource. The shipped
    #:   ``affiliatedWith`` is ``person → organization``; the live account holds
    #:   ``person``/``location`` → ``organization``.
    #:
    #: So when this is ``False`` no conclusion drawn from the catalog is sound and
    #: the whole contract family — existence, deprecation, endpoint legality —
    #: stays silent. Rules that need no catalog (``previewSize ≤ pageSize``) stay
    #: armed.
    #:
    #: **This gap is not closed by the drift plane, and saying so would be false.**
    #: The drift plane re-checks each stored ACTIVE row against the catalog of the
    #: partition that HOLDS it, and a platform seed is held only by ``TENANT#SYSTEM``
    #: — so it is re-checked against the SYSTEM catalog, the same non-authoritative
    #: one, and re-reaches the same silence. A tenant that renders the seed via the
    #: platform fallback rung owns no ACTIVE row, so there is nothing there to
    #: re-check. Per-tenant enforcement of a platform definition needs a resolution
    #: pass that iterates tenants, which nothing in this domain does; it is filed
    #: rather than implied.
    relationship_catalog_authoritative: bool = True
    #: Workflow ids known to exist, or ``None`` when that set is unknowable.
    #:
    #: ``None`` on every deployment today and for a documented reason, not as a
    #: placeholder: the local projection is event-fed with no backfill route, so an
    #: id it has not seen may still exist. See ``infra/semantic_resolution.py``'s
    #: ``_known_workflow_ids`` and ``domain/workflow_projection.py``.
    known_workflow_ids: frozenset[str] | None = None
    #: The ASSET fields a saved-filter predicate may name — the tenant's
    #: ``ASSETPRED#`` set (the ``filterable=true`` keys of the asset family).
    #:
    #: Deliberately NOT the entity type's queryable fields: ``savedFilters`` live
    #: only on asset sections and filter ASSETS, so judging them against the
    #: entity's field set is a category error that refuses correctly-authored
    #: filters (the shipped Location gallery filters on ``role``, an asset field
    #: no location has). ``None`` = no authoritative set ⇒ the rule skips. An
    #: EXISTING but empty set is authoritative verbatim, matching the read plane's
    #: own semantics: capabilities said nothing is filterable.
    asset_predicate_fields: frozenset[str] | None = None
    #: The entity types whose catalog row declares a geo display role
    #: (``geo_field``) — i.e. the types a relationship-sourced map can plot. ``None``
    #: = unknown ⇒ the map-source rule's relationship half skips.
    geo_types: frozenset[str] | None = None


def unresolved_field_set(definition: Any, inputs: ResolutionInputs) -> bool:
    """Whether field-level rules were skipped for this definition's type.

    Callers surface this so "no findings" is never mistaken for "fully checked" —
    the distinction the AC's never-false-flag clause turns on.
    """
    if inputs.field_sets is None:
        return True
    return _entity_type_id(definition) not in inputs.field_sets


# ---------------------------------------------------------------------------
# The component contract table — the server-side binding mode
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ComponentContract:
    """What one component actually consumes.

    This table is the server-side statement of each component's **binding mode**,
    which previously existed only as a doc-comment in the frontend. It is what
    makes "a section carries configuration the runtime ignores" checkable — the
    contract's own description says the closed shape exists so that cannot happen,
    but a closed shape cannot express "``relationshipProfile`` is meaningless on a
    ``timeline``". That mistake appeared in two shipped
    seeds, where an inert ``relationshipProfile`` on a timeline made the section
    silently render nothing.
    """

    #: Binding keys whose values name FIELDS on the entity type.
    field_bindings: tuple[str, ...] = ()
    #: Binding keys whose values name a metadata NAMESPACE (not a field).
    namespace_bindings: tuple[str, ...] = ()
    #: Binding keys the component reads whose values are neither a field nor a
    #: namespace — an asset type token, a direction override. Declared so a
    #: correctly-authored section does not collect an "unknown binding" warning:
    #: ``assetType`` opens the asset chip and ``direction`` is precedence #1 in
    #: relationship direction resolution, so both are load-bearing, not noise.
    opaque_bindings: tuple[str, ...] = ()
    #: Binding keys whose values are POSITIVE INTEGERS — paging numbers an asset
    #: section has nowhere else to put.
    #:
    #: The contract carries ``previewSize`` / ``pageSize`` only inside
    #: ``relationshipProfile``, and ``section`` is ``additionalProperties: false``
    #: with no asset-profile equivalent, so the open ``bindings`` object is the only
    #: channel — which is where ``assetSectionModel`` reads them from. Undeclared,
    #: the two keys the asset renderer genuinely uses collected ENTITYVIEW-029, so
    #: tuning an asset section's page size validated *with a warning* and the
    #: inspector could not offer the control without teaching authors to produce one.
    #:
    #: Separate from ``opaque_bindings`` rather than folded into it because opaque
    #: means UNCHECKED, and these are checked. The readers guard with a positive-int
    #: test (``typeof === 'number' && isInteger && > 0``) and fall back to a default,
    #: so an authored ``"25"`` or ``0`` renders as the default with nothing said.
    #: Declaring them opaque would have swapped a false warning for that silent drop
    #: — the failure mode ``offers_rows`` exists to prevent one field below.
    numeric_bindings: tuple[str, ...] = ()
    #: Does this component read ``relationshipProfile``?
    consumes_relationship_profile: bool = False
    #: Does this component draw ``relationshipProfile.tableColumns``? Only the table: every
    #: other relationship component draws a card, a chip or a mark, and has no column to
    #: put a value in. Anywhere else the list is inert configuration (rule 012).
    draws_table_columns: bool = False
    #: Does it read ``savedFilters``?
    consumes_saved_filters: bool = False
    #: Does it read ``helpText``? (structural validation already fences this one)
    consumes_help_text: bool = False
    #: Field type tokens at least one bound field must have (geo/timeline rules).
    required_field_types: tuple[str, ...] = ()
    #: Counts toward the publish gate's "≥1 visible content section".
    is_content: bool = True
    #: Asset-scoped — the only place a ``selection`` action slot is legal.
    is_asset: bool = False
    #: Does this component render discrete ROWS, each naming one counterpart entity or
    #: asset? The only place a ``row`` action slot is legal.
    #:
    #: "Row" is meant literally: a table row, which is the container the UX contract puts
    #: the per-row ``⋯`` overflow in, and whose counterpart id is what a ``row`` launch
    #: sends as its target ref. So this is TRUE for the two table components and false for
    #: everything else — including components that do render repeated items:
    #:
    #: * ``metadata-table`` / ``field-group`` repeat FIELDS, which name no counterpart, so
    #:   a row launch would have no target to send;
    #: * ``asset-gallery`` / ``relationship-list`` / ``sequence-strip`` repeat items with a
    #:   counterpart but have no row-overflow affordance in the design, and inventing one
    #:   per component is how four different overflow menus get built;
    #: * ``hierarchy-cards`` draws ``summary.ancestry`` and issues no query at all.
    #:
    #: The flag exists because without it a ``row`` slot on any of those published
    #: cleanly and then NOTHING drew it — a silent drop, which is the failure mode rule
    #: 017 already prevents for ``selection``. Narrowing this set later is a contract
    #: change; widening it is safe, and must be done in step with a renderer that draws it.
    offers_rows: bool = False
    #: Does this component read ``style.size`` (``compact | standard | hero``)? Only the
    #: map does: its box is the one whose right height depends on where it is placed (a
    #: rail minimap, a content card, a page hero), and a closed preset is how that is
    #: authorable without a raw dimension ever reaching the style block.
    consumes_size_preset: bool = False
    #: Does this component draw POINTS (pins), so that a relationship source is only
    #: useful when the far side of the relationship can carry a geo value? The ``map``.
    plots_points: bool = False
    #: Does this component drop EMPTY things inside itself when ``hideEmptyFields`` is on
    #: (metadata fields with no value, table columns no loaded row fills)? Only the
    #: components that draw fields or authored table columns. Anywhere else the flag is
    #: inert configuration (rule 012): it would validate and change nothing.
    honours_hide_empty_fields: bool = False
    #: Does this component tell the page it has nothing to show, so ``hideWhenEmpty`` can
    #: take the whole section off the page? The six that read rows or fields and so know
    #: when they are empty. A map, timeline or graph draws something even with no rows (an
    #: anchor pin, a launcher), so it never reports empty and the flag would do nothing.
    honours_hide_when_empty: bool = False


#: Field type tokens the map component accepts. ``geoPoint`` is the geo field type
#: (geo fields are found by declared type, never by field name); a lat/long
#: string pair is not a geo field, so a map bound to strings is an authoring error.
GEO_FIELD_TYPES = ("geoPoint",)

#: Date-ish DECLARED tokens a timeline marker may bind. Both are real members of
#: the schema domain's ``ALLOWED_FIELD_TYPES``; ``date-time`` and ``year`` were
#: removed after checking, because ``date-time`` is a JSON *format* and ``year``
#: is not a declared type at all — listing tokens the platform cannot emit makes a
#: rule look more permissive than it is.
TIMELINE_FIELD_TYPES = ("date", "datetime", "timerange")

COMPONENT_CONTRACTS: dict[str, ComponentContract] = {
    # ``fields`` is OPAQUE here, not a ``field_binding``: its names are fields of the bound
    # NAMESPACE, which need not be fields of the entity type, so the field-exists rule
    # (which checks the type's own field set) would refuse a correct selection.
    "metadata-table": ComponentContract(
        namespace_bindings=("namespace",),
        opaque_bindings=("fields",),
        honours_hide_empty_fields=True,
        honours_hide_when_empty=True,
    ),
    "field-group": ComponentContract(
        field_bindings=("fields",),
        namespace_bindings=("namespace",),
        honours_hide_empty_fields=True,
        honours_hide_when_empty=True,
    ),
    # One compact, READ-ONLY row of key facts. Same two bindings as ``field-group`` and
    # the same field resolution, so a fact bound to a field the type does not have is
    # refused by the same ``field-exists`` rule. At most six facts are drawn (the renderer
    # takes the first six); there is no inline editing, so ``inlineEditing`` is not read.
    # It always leaves an empty fact out, so ``hideEmptyFields`` has nothing to switch; with no
    # fact left it reports itself empty, so ``hideWhenEmpty`` can drop the whole strip.
    "facts-strip": ComponentContract(
        field_bindings=("fields",),
        namespace_bindings=("namespace",),
        honours_hide_when_empty=True,
    ),
    "asset-gallery": ComponentContract(
        consumes_saved_filters=True,
        is_asset=True,
        honours_hide_when_empty=True,
        opaque_bindings=("assetType",),
        numeric_bindings=("previewSize", "pageSize"),
    ),
    "asset-table": ComponentContract(
        consumes_saved_filters=True,
        is_asset=True,
        offers_rows=True,
        honours_hide_empty_fields=True,
        honours_hide_when_empty=True,
        opaque_bindings=("assetType",),
        numeric_bindings=("previewSize", "pageSize"),
    ),
    "relationship-list": ComponentContract(
        consumes_relationship_profile=True,
        opaque_bindings=("direction",),
        honours_hide_empty_fields=True,
        honours_hide_when_empty=True,
    ),
    "relationship-table": ComponentContract(
        consumes_relationship_profile=True,
        draws_table_columns=True,
        offers_rows=True,
        opaque_bindings=("direction",),
        honours_hide_empty_fields=True,
        honours_hide_when_empty=True,
    ),
    "sequence-strip": ComponentContract(
        consumes_relationship_profile=True, opaque_bindings=("direction",)
    ),
    # Issues zero requests — it renders the whole ancestor chain off
    # ``summary.ancestry`` — but it DOES read
    # ``relationshipProfile.relationshipType``: that is how ``hierarchyCards()``
    # selects WHICH chain to draw. So the block is not inert, and the shipped
    # hierarchy archetype that carries one is correctly authored. What it ignores
    # is the paging/renderer half, which this table is deliberately too coarse to
    # express — the mistake rule 012 exists for is a ``relationshipProfile`` on a
    # component that reads NONE of it, which is what two shipped seeds actually
    # put on a ``timeline``.
    "hierarchy-cards": ComponentContract(consumes_relationship_profile=True),
    # Two DATA SOURCES, either or both: the page entity's
    # own date fields (``bindings.fields``) and a relationship's edges
    # (``relationshipProfile`` — one lane per counterpart, one bar per edge spanning its
    # ``startDate → endDate``). The relationship half is why a profile here is no longer
    # inert: a profile on a timeline that READ NOTHING, which is the
    # case rule 012 exists for, and that case is gone rather than whitelisted.
    "timeline": ComponentContract(
        field_bindings=("fields",),
        required_field_types=TIMELINE_FIELD_TYPES,
        consumes_relationship_profile=True,
    ),
    # Same two sources: the page entity's own geoPoint (``bindings.fields``) is the
    # anchor pin, and a relationship's counterparts — each carrying the ``geo`` its
    # type's display role projected — are the numbered pins. A narrative location has
    # no point of its own and maps only the second.
    "map": ComponentContract(
        field_bindings=("fields",),
        required_field_types=GEO_FIELD_TYPES,
        consumes_relationship_profile=True,
        consumes_size_preset=True,
        plots_points=True,
    ),
    # WHEN things happen: one track per counterpart of the relationship, each link a
    # segment placed on one shared time bar. ``startField`` / ``endField`` name the edge
    # fields that carry a link's start and end (defaults ``startTime`` / ``endTime``, which
    # is what ``has-participant`` links carry); ``direction`` is the usual override. All
    # three are opaque: edge fields are free text on the wire (no vocabulary is exposed
    # for them), so there is nothing to check a value against.
    "segment-bar": ComponentContract(
        consumes_relationship_profile=True,
        honours_hide_when_empty=True,
        opaque_bindings=("direction", "startField", "endField"),
    ),
    # Chrome, not content: a page whose only visible section is the graph
    # launcher has nothing to read, which is why it does not count as content.
    "graph-launcher": ComponentContract(is_content=False),
    # The INLINE neighbourhood surface. Content, unlike the launcher: it renders the
    # related entities themselves — as a table or as a graph, behind one toggle — so a
    # page whose only visible section is this one does have something to read.
    #
    # It takes NO configuration at all. Depth, the depth range and the table/graph mode
    # are reader state on the panel, not authored values: the panel is the one surface
    # where a reader sweeps depth to compare neighbourhoods, and an authored ceiling
    # would freeze that. `graph.defaultDepth` / `allowedDepths` remain the MODAL's
    # presentation constraints. No `relationshipProfile` either — it is every type at
    # once, which is the whole reason it exists beside the per-type sections.
    "entity-graph": ComponentContract(),
    "help-block": ComponentContract(consumes_help_text=True, is_content=False),
}

ASSET_COMPONENTS = frozenset(k for k, c in COMPONENT_CONTRACTS.items() if c.is_asset)
CONTENT_COMPONENTS = frozenset(k for k, c in COMPONENT_CONTRACTS.items() if c.is_content)
ROW_COMPONENTS = frozenset(k for k, c in COMPONENT_CONTRACTS.items() if c.offers_rows)


# ---------------------------------------------------------------------------
# Error codes — one per rule (the AC's "each yielding a distinct ENTITYVIEW-0xx")
# ---------------------------------------------------------------------------

CODE_SEMANTIC_ENVELOPE = "ENTITYVIEW-010"
CODE_BINDING_SHAPE = "ENTITYVIEW-011"
CODE_INERT_CONFIG = "ENTITYVIEW-012"
CODE_GROUPING = "ENTITYVIEW-013"
CODE_GRAPH_DEPTH = "ENTITYVIEW-014"
CODE_GRAPH_LAUNCH = "ENTITYVIEW-015"
CODE_ACTION_ORPHAN = "ENTITYVIEW-016"
CODE_ACTION_SELECTION = "ENTITYVIEW-017"
CODE_PAGE_SIZE = "ENTITYVIEW-018"
CODE_RELATIONSHIP_UNKNOWN = "ENTITYVIEW-019"
CODE_RELATIONSHIP_ENDPOINT = "ENTITYVIEW-020"
CODE_FIELD_UNKNOWN = "ENTITYVIEW-021"
CODE_FIELD_TYPE = "ENTITYVIEW-022"
CODE_PREDICATE_FIELD = "ENTITYVIEW-023"
CODE_SECTION_BUDGET = "ENTITYVIEW-024"
CODE_NO_CONTENT = "ENTITYVIEW-025"
CODE_TITLE_BINDING = "ENTITYVIEW-026"
CODE_WORKFLOW_REF = "ENTITYVIEW-027"
CODE_EDGE_FIELD = "ENTITYVIEW-028"
CODE_UNKNOWN_BINDING_KEY = "ENTITYVIEW-029"
#: A section's ``placement.zone`` or ``placement.span`` that its region's column preset
#: cannot honour (zone ``c`` under ``two``, ``span: 3`` under ``wide-left``). ADVISORY: the
#: renderer never drops the section, it draws it in the last zone the preset has and clamps
#: the span, so the document is valid and merely says more than the layout can show.
CODE_LAYOUT_CLAMPED = "ENTITYVIEW-048"
#: A ``tableColumns`` entry of source ``target`` or ``length`` whose field list names no
#: field that any type the rows can reach declares. The table draws one column per entry, so the column would
#: always be empty: the twin of ``028``, which judges the ``edge`` columns against the
#: relationship's own fields. Blocking, and only when EVERY reachable type's field set
#: resolved; one unresolved type could be the one that declares the name.
CODE_TARGET_FIELD = "ENTITYVIEW-049"
#: The same column when only SOME reachable types are known (the tenant has not installed
#: the others) and no known type declares any name in the list. ADVISORY, with its own code
#: like ``029``: the missing type may be the one the column is for, so a write is never
#: refused, but the author is told the list was checked against fewer types than the rows
#: can be, which is what a misspelt name looks like on such a tenant.
CODE_TARGET_FIELD_PARTIAL = "ENTITYVIEW-050"
#: A ``row`` action slot on a section whose component renders no rows.
CODE_ACTION_ROW = "ENTITYVIEW-039"

#: Two sections declaring the same ``id``. Section subtrees have to remain
#: ADDRESSABLE by stable ids so a later per-section regeneration has a sound target, and
#: "addressable" means uniquely addressable. Prompt rule 7 asks a model for unique ids and the
#: JSON Schema cannot express it (``uniqueItems`` compares whole objects, not one key), so
#: without this rule the promise was an instruction with nothing behind it: a duplicated id
#: passes the structural stage, the loop, AND the write gate, and every reference to it —
#: ``graph.launchPoints``, an action slot's ``sectionId``, a rationale target, a future
#: per-section rebuild — resolves ambiguously.
CODE_DUPLICATE_SECTION_ID = "ENTITYVIEW-044"

#: ``relationshipProfile.counterpartTypes`` naming a type the relationship can never put on
#: the far side. The filter exists because one relationship type may legally target several
#: types (``mentions`` -> person | organization | location | topic) and a section usually wants
#: one of them; a value outside the relationship's endpoint set is a section that can never
#: have rows, which is the same defect ENTITYVIEW-020 catches for the page's own type.
CODE_COUNTERPART_TYPE = "ENTITYVIEW-045"
#: A ``map`` must have something to plot: a geo-typed field of its own, or a
#: relationship whose far side can carry a point.
CODE_MAP_SOURCE = "ENTITYVIEW-047"

#: ``relationshipProfile.renderer`` ``parts`` or ``proposals`` on a section they cannot draw.
#: Each reads the edge metadata of exactly one relationship type, so
#: each is legal only on a ``relationship-list`` bound to that type.
CODE_STORY_RENDERER = "ENTITYVIEW-046"

#: The relationship type each story renderer is bound to.
STORY_RENDERER_RELATIONSHIP_TYPES: dict[str, str] = {
    "parts": "part-of-story",
    "proposals": "possibly-same-story",
}


# ---------------------------------------------------------------------------
# Small readers — tolerant, because the structural stage has already passed but
# the publish gate runs this over a STORED draft body of any age, and the
# revalidation worker will run it over stored ACTIVE bodies.
# ---------------------------------------------------------------------------


def _entity_type_id(definition: Any) -> str:
    return str((definition or {}).get("entityTypeId") or "")


def _sections(definition: Any) -> list[dict[str, Any]]:
    raw = (definition or {}).get("sections")
    return [s for s in raw if isinstance(s, dict)] if isinstance(raw, list) else []


def _groups(definition: Any) -> list[dict[str, Any]]:
    raw = (definition or {}).get("groups")
    return [g for g in raw if isinstance(g, dict)] if isinstance(raw, list) else []


def _actions(definition: Any) -> list[dict[str, Any]]:
    raw = (definition or {}).get("actions")
    return [a for a in raw if isinstance(a, dict)] if isinstance(raw, list) else []


def _is_visible(section: dict[str, Any]) -> bool:
    """``visible`` defaults to ``true`` in the contract."""
    return section.get("visible", True) is not False


def _string_list(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, list):
        return [v for v in value if isinstance(v, str)]
    return []


# ---------------------------------------------------------------------------
# The validator
# ---------------------------------------------------------------------------


def validate_semantics(
    definition: Any,
    inputs: ResolutionInputs | None = None,
) -> list[SemanticFinding]:
    """Run every semantic rule. Returns findings (empty = semantically valid).

    Order is stable — section rules in document order, then view-level rules —
    so the first finding is deterministic for a given document.
    """
    inputs = inputs or ResolutionInputs()
    findings: list[SemanticFinding] = []
    entity_type_id = _entity_type_id(definition)
    field_set = (inputs.field_sets or {}).get(entity_type_id)

    findings.extend(_duplicate_section_findings(definition))
    findings.extend(_section_findings(definition, inputs, field_set, entity_type_id))
    findings.extend(_grouping_findings(definition))
    findings.extend(_layout_findings(definition))
    findings.extend(_graph_findings(definition, inputs))
    findings.extend(_action_findings(definition, inputs))
    return findings


def _duplicate_section_findings(definition: Any) -> list[SemanticFinding]:
    """Refuse a document whose section ids are not unique (ENTITYVIEW-044).

    BLOCKING, and at save strictness rather than publish: an ambiguous id is not a document a
    later stage can improve on, and every rule that resolves a ``sectionId`` — 015's graph
    launcher, 016's action slot, 039's row placement — silently takes the FIRST match, so a
    duplicate makes those verdicts arbitrary rather than wrong.

    Reported on the SECOND occurrence and every one after it, with the index in the path, so an
    author fixing it is pointed at the copy rather than at the original they meant to keep.
    """
    out: list[SemanticFinding] = []
    seen: set[str] = set()
    for index, section in enumerate(_sections(definition)):
        section_id = section.get("id")
        if not isinstance(section_id, str) or not section_id:
            # Absent or blank is the STRUCTURAL stage's refusal (`required: [id]`, `minLength: 1`).
            # Reporting it again here would give one defect two codes.
            continue
        if section_id in seen:
            out.append(
                SemanticFinding(
                    code=CODE_DUPLICATE_SECTION_ID,
                    field=f"sections.{index}.id",
                    rule="section-id-unique",
                    message=(
                        f"section id {section_id!r} is declared more than once; ids address "
                        "sections across the document and must be unique"
                    ),
                )
            )
        seen.add(section_id)
    return out


def _section_findings(
    definition: Any,
    inputs: ResolutionInputs,
    field_set: FieldSet | None,
    entity_type_id: str,
) -> list[SemanticFinding]:
    out: list[SemanticFinding] = []
    for index, section in enumerate(_sections(definition)):
        path = f"sections.{index}"
        component = section.get("component")
        contract = COMPONENT_CONTRACTS.get(str(component))
        if contract is None:
            # An unknown component is a structural error (closed enum); nothing
            # semantic to say about a component whose contract we do not know.
            continue

        out.extend(_inert_config_findings(section, contract, path))
        out.extend(_binding_shape_findings(section, contract, path))
        out.extend(_field_findings(section, contract, path, field_set))
        out.extend(_relationship_findings(section, contract, path, inputs, entity_type_id))
        out.extend(_map_source_findings(section, contract, path, inputs, entity_type_id))
        out.extend(_saved_filter_findings(section, contract, path, inputs.asset_predicate_fields))
    return out


def far_side_types(contract_row: RelationshipContract, entity_type_id: str) -> frozenset[str]:
    """The types a relationship can put OPPOSITE ``entity_type_id``.

    Direction is derived at render from these same endpoint sets: a page
    type on the source side faces the targets, on the target side faces the sources,
    and on both (a self-typed contract) faces either.
    """
    far: set[str] = set()
    if entity_type_id in contract_row.source_types:
        far |= contract_row.target_types
    if entity_type_id in contract_row.target_types:
        far |= contract_row.source_types
    if not entity_type_id or not far:
        # An unconstrained endpoint (empty list) or an unknown page type: any type
        # could be opposite, which this rule cannot judge.
        return frozenset()
    return frozenset(far)


def _map_source_findings(
    section: dict[str, Any],
    contract: ComponentContract,
    path: str,
    inputs: ResolutionInputs,
    entity_type_id: str,
) -> list[SemanticFinding]:
    """A relationship-sourced point section must face types that can carry a point (046).

    A map on ``based-in`` from a LOCATION page faces people, and no person carries a geo
    display role — it publishes cleanly today and renders an empty map forever. Judged
    only when both the relationship catalog and the geo-capable type set are
    authoritative; a counterpart filter narrows the far side first, because a filter is
    what an author uses to say which of the far types the section is about.

    A map with NO source at all is deliberately not refused here: the renderer already
    draws an explicit authoring state for it, and the wizard's hidden placeholder
    sections are exactly that shape. Whether the page's OWN bound fields are geo-typed
    is rule 022's question, so a fields-only map is left to it.
    """
    if not contract.plots_points:
        return []
    profile = section.get("relationshipProfile")
    if not isinstance(profile, dict):
        return []
    catalog = inputs.relationship_types
    rel_id = profile.get("relationshipType")
    if (
        catalog is None
        or inputs.geo_types is None
        or not inputs.relationship_catalog_authoritative
        or not isinstance(rel_id, str)
    ):
        return []
    contract_row = catalog.get(rel_id)
    if contract_row is None:
        return []  # rule 019 already reports the unknown type
    field = f"{path}.relationshipProfile.relationshipType"
    reached = f"relationship '{rel_id}'"
    via = profile.get("via")
    if isinstance(via, dict):
        # The pins are the SECOND hop's counterparts.
        via_row = catalog.get(via.get("relationshipType"))
        if via_row is None:
            return []  # 019 reports the unknown via type
        _near, far = _via_sides(via_row, via.get("direction"))
        field = f"{path}.relationshipProfile.via.relationshipType"
        reached = f"relationship '{via_row.id}' (via)"
    else:
        far = far_side_types(contract_row, entity_type_id)
    counterpart_types = _string_list(profile.get("counterpartTypes"))
    if counterpart_types:
        far = far & frozenset(counterpart_types) if far else frozenset(counterpart_types)
    if not far or far & inputs.geo_types:
        return []
    return [
        SemanticFinding(
            code=CODE_MAP_SOURCE,
            field=field,
            rule="map-source",
            message=(
                f"{reached} puts {sorted(far)} opposite '{entity_type_id}', and "
                "none of those types declares a geo display role, so this map would never "
                "plot a pin"
            ),
        )
    ]


def _inert_config_findings(
    section: dict[str, Any], contract: ComponentContract, path: str
) -> list[SemanticFinding]:
    """A section must not carry a block its component ignores.

    The contract's own description says the closed shape exists so "no definition
    can carry configuration the runtime ignores" — but a closed shape cannot say
    that a ``relationshipProfile`` is meaningless on a ``timeline``. Two shipped
    seeds made exactly that mistake and rendered nothing.
    """
    out: list[SemanticFinding] = []
    component = section.get("component")
    if (
        section.get("relationshipProfile") is not None
        and not contract.consumes_relationship_profile
    ):
        out.append(
            SemanticFinding(
                code=CODE_INERT_CONFIG,
                field=f"{path}.relationshipProfile",
                rule="inert-configuration",
                message=(
                    f"component '{component}' does not read relationshipProfile; "
                    "this block is inert and the section will render without it"
                ),
            )
        )
    profile = section.get("relationshipProfile")
    if (
        isinstance(profile, dict)
        and profile.get("via") is not None
        and str(component) in _VIA_INERT_COMPONENTS
    ):
        out.append(
            SemanticFinding(
                code=CODE_INERT_CONFIG,
                field=f"{path}.relationshipProfile.via",
                rule="inert-configuration",
                message=(
                    f"component '{component}' draws only the first hop; "
                    "relationshipProfile.via is inert"
                ),
            )
        )
    if (
        isinstance(profile, dict)
        and profile.get("tableColumns") is not None
        and contract.consumes_relationship_profile
        and not contract.draws_table_columns
    ):
        out.append(
            SemanticFinding(
                code=CODE_INERT_CONFIG,
                field=f"{path}.relationshipProfile.tableColumns",
                rule="inert-configuration",
                message=(
                    f"component '{component}' draws no table; "
                    "relationshipProfile.tableColumns is inert"
                ),
            )
        )
    style = section.get("style")
    if (
        isinstance(style, dict)
        and style.get("size") is not None
        and not contract.consumes_size_preset
    ):
        out.append(
            SemanticFinding(
                code=CODE_INERT_CONFIG,
                field=f"{path}.style.size",
                rule="inert-configuration",
                message=f"component '{component}' does not read style.size",
            )
        )
    # The two empty-handling flags. ``is not None`` again: an authored ``false`` on a
    # component that cannot honour either value is as inert as an authored ``true``.
    # The page-wide ``sectionDefaults`` are NOT checked here: a default that some
    # sections cannot honour is the normal case, not a mistake.
    for flag, honoured in (
        ("hideEmptyFields", contract.honours_hide_empty_fields),
        ("hideWhenEmpty", contract.honours_hide_when_empty),
    ):
        if section.get(flag) is not None and not honoured:
            out.append(
                SemanticFinding(
                    code=CODE_INERT_CONFIG,
                    field=f"{path}.{flag}",
                    rule="inert-configuration",
                    message=f"component '{component}' does not read {flag}",
                )
            )
    # ``is not None``, symmetric with ``relationshipProfile`` above: an empty
    # ``savedFilters`` block on a timeline is inert configuration too, and one rule
    # reading truthiness while its twin reads presence is how the two drift.
    if section.get("savedFilters") is not None and not contract.consumes_saved_filters:
        out.append(
            SemanticFinding(
                code=CODE_INERT_CONFIG,
                field=f"{path}.savedFilters",
                rule="inert-configuration",
                message=f"component '{component}' does not read savedFilters",
            )
        )
    return out


def _binding_shape_findings(
    section: dict[str, Any], contract: ComponentContract, path: str
) -> list[SemanticFinding]:
    """The component's binding MODE: right keys, right shapes.

    ``bindings`` is an open object in the contract, so this is the only place a
    misshapen binding is caught. Absent bindings are NOT an error — every
    component renders a designed unbound/empty state (the whole empty-state
    grammar depends on that), so this rule fires on WRONG, never on missing.
    """
    out: list[SemanticFinding] = []
    bindings = section.get("bindings")
    if bindings is None:
        return out
    if not isinstance(bindings, dict):
        return [
            SemanticFinding(
                code=CODE_BINDING_SHAPE,
                field=f"{path}.bindings",
                rule="binding-shape",
                message="bindings must be an object",
            )
        ]

    known = (
        set(contract.field_bindings)
        | set(contract.namespace_bindings)
        | set(contract.opaque_bindings)
        | set(contract.numeric_bindings)
    )
    for key, value in sorted(bindings.items()):
        if key not in known:
            # Its OWN code, not a severity variant of the blocking shape rule: a
            # client branching on the code must be able to tell a refusal from an
            # advisory typo without string-matching ``rule``.
            out.append(
                SemanticFinding(
                    code=CODE_UNKNOWN_BINDING_KEY,
                    field=f"{path}.bindings.{key}",
                    rule="unknown-binding-key",
                    message=(
                        f"component '{section.get('component')}' does not declare a "
                        f"binding named '{key}'"
                    ),
                    severity=SEVERITY_WARNING,
                )
            )
            continue
        if key in contract.namespace_bindings and not isinstance(value, str):
            out.append(
                SemanticFinding(
                    code=CODE_BINDING_SHAPE,
                    field=f"{path}.bindings.{key}",
                    rule="binding-shape",
                    message=f"'{key}' must be a namespace string",
                )
            )
        # A paging number, checked rather than opaque. ``bool`` is excluded
        # explicitly: it is an ``int`` subclass in Python, so ``pageSize: true``
        # would otherwise pass as 1 — and it is not what any author meant.
        if key in contract.numeric_bindings:
            if _positive_int(value) is None:
                out.append(
                    SemanticFinding(
                        code=CODE_BINDING_SHAPE,
                        field=f"{path}.bindings.{key}",
                        rule="binding-shape",
                        message=(
                            f"'{key}' must be a positive integer — the renderer discards "
                            "anything else and silently falls back to its default"
                        ),
                    )
                )
            elif key in NUMERIC_BINDING_MAXIMA and value > NUMERIC_BINDING_MAXIMA[key]:
                out.append(
                    SemanticFinding(
                        code=CODE_BINDING_SHAPE,
                        field=f"{path}.bindings.{key}",
                        rule="binding-shape",
                        message=(
                            f"'{key}' must be at most {NUMERIC_BINDING_MAXIMA[key]} — the "
                            "section route refuses more and the renderer clamps, so a "
                            "larger value renders as something the definition did not ask "
                            "for"
                        ),
                    )
                )
        # ``None`` and ``[]`` are both ABSENCE, not wrongness: clearing the last
        # field from a field-group in the editor leaves ``fields: []``, and
        # refusing that would make autosave start failing mid-edit.
        if key in contract.field_bindings and value not in (None, []) and not _string_list(value):
            out.append(
                SemanticFinding(
                    code=CODE_BINDING_SHAPE,
                    field=f"{path}.bindings.{key}",
                    rule="binding-shape",
                    message=f"'{key}' must be a field name or a list of field names",
                )
            )
    # The cross-key arithmetic, on the channel an asset section actually uses. Runs
    # after the per-key loop so a misshapen value is reported as its own wrongness
    # rather than dragged into a comparison.
    if {"previewSize", "pageSize"} & set(contract.numeric_bindings):
        out.extend(_preview_within_page(bindings, path, "bindings"))
    return out


def _field_findings(
    section: dict[str, Any],
    contract: ComponentContract,
    path: str,
    field_set: FieldSet | None,
) -> list[SemanticFinding]:
    """Bound fields exist, and are of a type the component can render.

    SKIPPED wholesale when the field set is unresolvable — see the module doc.
    """
    if field_set is None:
        return []
    out: list[SemanticFinding] = []
    bindings = section.get("bindings")
    if not isinstance(bindings, dict):
        return out

    bound: list[str] = []
    for key in contract.field_bindings:
        bound.extend(_string_list(bindings.get(key)))

    for name in bound:
        if name not in field_set.names:
            out.append(
                SemanticFinding(
                    code=CODE_FIELD_UNKNOWN,
                    field=f"{path}.bindings",
                    rule="field-exists",
                    message=f"field '{name}' does not exist on this entity type",
                )
            )

    if contract.required_field_types and bound:
        resolvable = [n for n in bound if n in field_set.names]
        if resolvable and not any(
            field_set.types.get(n) in contract.required_field_types for n in resolvable
        ):
            out.append(
                SemanticFinding(
                    code=CODE_FIELD_TYPE,
                    field=f"{path}.bindings",
                    rule="field-type",
                    message=(
                        f"component '{section.get('component')}' needs at least one bound "
                        f"field of type {' or '.join(contract.required_field_types)}; "
                        f"bound fields resolve to "
                        f"{sorted({field_set.types.get(n) or 'unknown' for n in resolvable})}"
                    ),
                )
            )
    return out


def _positive_int(value: Any) -> int | None:
    """A positive, non-boolean integer, or ``None``.

    ``bool`` is an ``int`` subclass, so an unguarded ``isinstance`` reads ``true`` as 1.
    Mirrors the frontend's ``positiveInt``, which is what actually decides whether an
    authored number survives to the render.
    """
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else None


def _preview_within_page(source: dict[str, Any], path: str, channel: str) -> list[SemanticFinding]:
    """``previewSize ≤ pageSize`` — the contract's own arithmetic rule.

    Called on BOTH channels the two numbers travel: ``relationshipProfile`` (where the
    contract declares them) and the open ``bindings`` object (the only channel an asset
    section has, since ``section`` is ``additionalProperties: false`` with no asset
    profile). It was relationship-only, so an asset section could publish
    ``previewSize: 50, pageSize: 10`` and simply render 10 — the same class of silent
    discrepancy as an over-100 ``pageSize``.

    **Only compares values that are themselves valid.** A ``pageSize`` of ``0``, ``-1`` or
    ``true`` is wrong on its own terms and the shape rules report it as such; feeding it
    into this comparison would add a second, derived finding that blames ``previewSize``
    for its neighbour's error (``previewSize: 5`` "exceeds" ``pageSize: 0``). An invalid
    ``pageSize`` therefore falls back to the contract default here — which is also what the
    renderer does with it.

    Needs no catalog, which is why the caller runs it before anything that does.
    """
    # ``pageSize`` carries the contract's ``default: 25``, and jsonschema does not
    # inject defaults — so omitting it is both legal and invited. Reading it as
    # "unknown" made this rule skip on exactly the profiles most likely to be
    # hand-authored, and it is the ONE rule still armed for a platform write.
    page_size = _positive_int(source.get("pageSize")) or DEFAULT_PAGE_SIZE
    preview_size = _positive_int(source.get("previewSize"))
    if preview_size is not None and preview_size > page_size:
        return [
            SemanticFinding(
                code=CODE_PAGE_SIZE,
                field=f"{path}.{channel}.previewSize",
                rule="preview-within-page",
                message=f"previewSize {preview_size} exceeds pageSize {page_size}",
            )
        ]
    return []


def _relationship_findings(
    section: dict[str, Any],
    contract: ComponentContract,
    path: str,
    inputs: ResolutionInputs,
    entity_type_id: str,
) -> list[SemanticFinding]:
    """The bound relationship type exists, is live, and legally touches this type."""
    profile = section.get("relationshipProfile")
    if not isinstance(profile, dict) or not contract.consumes_relationship_profile:
        return []
    out: list[SemanticFinding] = []

    out.extend(_preview_within_page(profile, path, "relationshipProfile"))
    # Catalog-free, like the arithmetic rule above: the binding is judged by its own words.
    out.extend(_story_renderer_findings(section, profile, path))

    catalog = inputs.relationship_types
    rel_id = profile.get("relationshipType")
    # Everything below reads the CATALOG. When the catalog we hold is not the one
    # this definition resolves against, none of it is evidence — see
    # ``relationship_catalog_authoritative``. The arithmetic rule above needs no
    # catalog, which is why it runs first and stays armed.
    if (
        catalog is None
        or not isinstance(rel_id, str)
        or not inputs.relationship_catalog_authoritative
    ):
        return out

    contract_row = catalog.get(rel_id)
    if contract_row is None:
        # Nothing further is knowable: no endpoints to judge, no edge metadata.
        out.append(
            SemanticFinding(
                code=CODE_RELATIONSHIP_UNKNOWN,
                field=f"{path}.relationshipProfile.relationshipType",
                rule="relationship-exists",
                message=f"relationship type '{rel_id}' is not a published relationship type",
            )
        )
        return out
    if contract_row.deprecated:
        out.append(
            SemanticFinding(
                code=CODE_RELATIONSHIP_UNKNOWN,
                field=f"{path}.relationshipProfile.relationshipType",
                rule="relationship-exists",
                message=f"relationship type '{rel_id}' is deprecated",
            )
        )
        # Deliberately NOT an early return: the row is present, so its endpoints
        # and edge metadata ARE knowable, and an author migrating off a deprecated
        # type should see the other problems in the same pass rather than
        # discovering them one save at a time.

    # Endpoint legality: this type must be a legal END of the relationship, on
    # either side — direction is derived at render from these same sets (Story
    # 1.13), so requiring one specific side here would contradict the renderer.
    endpoints = contract_row.source_types | contract_row.target_types
    if entity_type_id and endpoints and entity_type_id not in endpoints:
        out.append(
            SemanticFinding(
                code=CODE_RELATIONSHIP_ENDPOINT,
                field=f"{path}.relationshipProfile.relationshipType",
                rule="relationship-endpoint",
                message=(
                    f"relationship '{rel_id}' connects {sorted(endpoints)}; "
                    f"'{entity_type_id}' is not one of its endpoints, so this section "
                    "can never have rows"
                ),
            )
        )
    via = profile.get("via")
    if isinstance(via, dict):
        # The rows are the SECOND hop's edges: the edge fields and the counterpart filter
        # describe that hop, so they are judged there, not against the first contract.
        out.extend(
            _via_findings(
                via, profile, contract_row, path, catalog, entity_type_id, inputs.field_sets
            )
        )
        return out
    out.extend(_edge_field_findings(profile, contract_row, path))
    out.extend(
        _target_column_findings(
            profile, far_side_types(contract_row, entity_type_id), inputs.field_sets, path
        )
    )
    # The counterpart filter must name types the relationship can actually put on the
    # far side. Judged against the WHOLE endpoint set rather than one side, for the same
    # reason the rule above is: direction is derived at render, so a filter written for
    # the outgoing reading must not be refused by a validator assuming the incoming one.
    counterpart_types = _string_list(profile.get("counterpartTypes"))
    if counterpart_types and endpoints:
        foreign = sorted(t for t in counterpart_types if t not in endpoints)
        if foreign:
            out.append(
                SemanticFinding(
                    code=CODE_COUNTERPART_TYPE,
                    field=f"{path}.relationshipProfile.counterpartTypes",
                    rule="counterpart-type",
                    message=(
                        f"relationship '{rel_id}' connects {sorted(endpoints)}; "
                        f"counterpartTypes {foreign} can never be on its far side, so the "
                        "filter would leave this section without rows"
                    ),
                )
            )
    return out


def _story_renderer_findings(
    section: dict[str, Any], profile: dict[str, Any], path: str
) -> list[SemanticFinding]:
    """``parts`` and ``proposals`` draw one relationship type each (ENTITYVIEW-046).

    Both renderers read edge metadata only that type writes: ``parts`` sorts and plays a
    story's parts from the ``part-of-story`` edge's ``startAt``/``hourAssetId``/``startTime``,
    and ``proposals`` reads ``possibly-same-story``'s ``reason``/``score`` and dedupes both
    directions of one pair. On any other binding the renderer would draw rows with no time,
    no play link and no reason, so the binding is refused rather than rendered blank. Both are
    ``relationship-list`` renderers (live-stories), not components of their own.
    """
    renderer = profile.get("renderer")
    required_type = STORY_RENDERER_RELATIONSHIP_TYPES.get(str(renderer))
    if required_type is None:
        return []
    component = section.get("component")
    rel_id = profile.get("relationshipType")
    if component == "relationship-list" and rel_id == required_type:
        return []
    return [
        SemanticFinding(
            code=CODE_STORY_RENDERER,
            field=f"{path}.relationshipProfile.renderer",
            rule="story-renderer",
            message=(
                f"renderer '{renderer}' draws only a relationship-list bound to "
                f"'{required_type}'; this section is a '{component}' bound to '{rel_id}'"
            ),
        )
    ]


#: Components that draw one fixed shape from the FIRST hop and so cannot read a second:
#: the ancestry chain comes off the context summary and the strip is a sequence of the
#: page entity's own neighbours.
_VIA_INERT_COMPONENTS = frozenset({"hierarchy-cards", "sequence-strip"})


def _via_sides(
    via_row: RelationshipContract, direction: Any
) -> tuple[frozenset[str], frozenset[str]]:
    """``(near, far)`` of a second hop read in ``direction`` (explicit, never derived)."""
    if direction == "incoming":
        return via_row.target_types, via_row.source_types
    return via_row.source_types, via_row.target_types


def _via_findings(
    via: dict[str, Any],
    profile: dict[str, Any],
    first_row: RelationshipContract,
    path: str,
    catalog: dict[str, RelationshipContract],
    entity_type_id: str,
    field_sets: dict[str, FieldSet] | None = None,
) -> list[SemanticFinding]:
    """The second hop of a ``via`` profile, judged like the first (019/020/028/045/049).

    Its near side is the first hop's FAR side, so legality reads "can a counterpart of the
    first hop sit at the ``via.direction`` end of the second contract". That check is
    one-sided because the second hop's direction is authored, unlike the first hop's,
    which is derived at render and so is judged against both endpoint sets.
    """
    field = f"{path}.relationshipProfile.via.relationshipType"
    via_id = via.get("relationshipType")
    if not isinstance(via_id, str) or not via_id:
        return []  # the schema refuses a via without a type
    via_row = catalog.get(via_id)
    if via_row is None:
        return [
            SemanticFinding(
                code=CODE_RELATIONSHIP_UNKNOWN,
                field=field,
                rule="relationship-exists",
                message=f"relationship type '{via_id}' is not a published relationship type",
            )
        ]
    out: list[SemanticFinding] = []
    if via_row.deprecated:
        out.append(
            SemanticFinding(
                code=CODE_RELATIONSHIP_UNKNOWN,
                field=field,
                rule="relationship-exists",
                message=f"relationship type '{via_id}' is deprecated",
            )
        )
    # The rows' metadata is the SECOND hop's edge metadata.
    out.extend(_edge_field_findings(profile, via_row, path))

    direction = via.get("direction")
    near, far = _via_sides(via_row, direction)
    # The rows' counterparts are the SECOND hop's far side, so that is whose fields a
    # ``target`` column reads.
    out.extend(_target_column_findings(profile, frozenset(far), field_sets, path))
    first_far = far_side_types(first_row, entity_type_id)
    if first_far and near and not first_far & near:
        out.append(
            SemanticFinding(
                code=CODE_RELATIONSHIP_ENDPOINT,
                field=field,
                rule="relationship-endpoint",
                message=(
                    f"the first hop reaches {sorted(first_far)} and relationship '{via_id}' "
                    f"read {direction} starts from {sorted(near)}; no first-hop counterpart "
                    "can start the second hop, so this section can never have rows"
                ),
            )
        )
    counterpart_types = _string_list(profile.get("counterpartTypes"))
    if counterpart_types and far:
        foreign = sorted(t for t in counterpart_types if t not in far)
        if foreign:
            out.append(
                SemanticFinding(
                    code=CODE_COUNTERPART_TYPE,
                    field=f"{path}.relationshipProfile.counterpartTypes",
                    rule="counterpart-type",
                    message=(
                        f"relationship '{via_id}' read {direction} reaches {sorted(far)}; "
                        f"counterpartTypes {foreign} can never be on its far side, so the "
                        "filter would leave this section without rows"
                    ),
                )
            )
    return out


def _saved_filter_findings(
    section: dict[str, Any],
    contract: ComponentContract,
    path: str,
    predicate_fields: frozenset[str] | None,
) -> list[SemanticFinding]:
    """A saved-filter predicate must name a filterable ASSET field.

    Experience showed that a valueless or unqueryable predicate renders a
    chip that claims to filter and does not — so this is checked where the asset
    predicate-field set is known, and skipped where it is not.

    The field set is the ASSET family's, never the entity type's: ``savedFilters``
    exist only on asset sections (``consumes_saved_filters`` is set on
    ``asset-gallery`` / ``asset-table`` alone) and the sibling binding is
    ``assetType``. Judging them against the entity type would refuse the shipped
    Location gallery's ``role`` filter, which is correct asset authoring.
    """
    if not contract.consumes_saved_filters or predicate_fields is None:
        return []
    out: list[SemanticFinding] = []
    filters = section.get("savedFilters")
    if not isinstance(filters, list):
        return out
    for i, item in enumerate(filters):
        if not isinstance(item, dict):
            continue
        predicate = item.get("predicate")
        if not isinstance(predicate, dict):
            continue
        name = predicate.get("field")
        if isinstance(name, str) and name not in predicate_fields:
            out.append(
                SemanticFinding(
                    code=CODE_PREDICATE_FIELD,
                    field=f"{path}.savedFilters.{i}.predicate.field",
                    rule="predicate-queryable",
                    message=(
                        f"'{name}' is not a filterable asset field, so this saved filter "
                        "would render a chip that cannot filter"
                    ),
                )
            )
    return out


def _edge_field_findings(
    profile: dict[str, Any], contract_row: RelationshipContract, path: str
) -> list[SemanticFinding]:
    """``edgeFields`` selects from the metadata an EDGE of this type carries.

    The AC's "edge-metadata against relationship contracts". Skipped wholesale
    when ``contract_row.edge_fields`` is ``None`` (unknown), never treated as
    "this relationship has no edge metadata".

    The reader-visible failure is why this is blocking: the relationship
    table renders one column per ``edgeFields`` entry, so a name the edge does not
    carry ships a permanently empty column with a confident header.
    """
    declared = contract_row.edge_fields
    if declared is None:
        return []
    out: list[SemanticFinding] = []
    # The two places an edge field is named: the plain list, and a table column that
    # reads the link. Same rule, same code; the path says which one.
    named = [(f"edgeFields.{i}", name) for i, name in enumerate(profile.get("edgeFields") or [])]
    for c, column in enumerate(_table_columns(profile)):
        if column.get("source") == "edge":
            named.extend(
                (f"tableColumns.{c}.fields.{j}", name)
                for j, name in enumerate(column.get("fields") or [])
            )
    for where, name in named:
        if isinstance(name, str) and name not in declared:
            out.append(
                SemanticFinding(
                    code=CODE_EDGE_FIELD,
                    field=f"{path}.relationshipProfile.{where}",
                    rule="edge-field-exists",
                    message=(
                        f"'{name}' is not edge metadata on relationship "
                        f"'{contract_row.id}' (it carries {sorted(declared) or 'none'}), so this "
                        "column would always be empty"
                    ),
                )
            )
    return out


def _table_columns(profile: dict[str, Any]) -> list[dict[str, Any]]:
    """``relationshipProfile.tableColumns`` as a list of dicts, tolerant of a stored body."""
    columns = profile.get("tableColumns")
    if not isinstance(columns, list):
        return []
    return [column if isinstance(column, dict) else {} for column in columns]


#: The one relationship endpoint that is not an entity type. A row whose counterpart is an
#: asset has no entity fields to read, so it can never fill a ``target`` column and is not
#: one of the types such a column's names are judged against.
_ASSET_ENDPOINT = "asset"


def _row_types(far_types: frozenset[str], profile: dict[str, Any]) -> list[str]:
    """The ENTITY types a section's rows can be: the far side, narrowed by its filter."""
    wanted = _string_list(profile.get("counterpartTypes"))
    types = far_types & set(wanted) if wanted else far_types
    return sorted(types - {_ASSET_ENDPOINT})


def table_row_types(
    definition: Any, catalog: dict[str, RelationshipContract] | None, entity_type_id: str
) -> frozenset[str]:
    """Every entity type whose fields a ``target`` or ``length`` table column names.

    What the resolver needs a field set for, beyond the page's own type, so that
    ``ENTITYVIEW-049`` can judge those names. Empty when no section authors such a column,
    so a definition without one costs no extra read.
    """
    out: set[str] = set()
    for section in _sections(definition):
        profile = section.get("relationshipProfile")
        if not isinstance(profile, dict) or catalog is None:
            continue
        if not any(c.get("source") in ("target", "length") for c in _table_columns(profile)):
            continue
        via = profile.get("via")
        if isinstance(via, dict):
            via_row = catalog.get(str(via.get("relationshipType") or ""))
            far = frozenset(_via_sides(via_row, via.get("direction"))[1]) if via_row else None
        else:
            row = catalog.get(str(profile.get("relationshipType") or ""))
            far = far_side_types(row, entity_type_id) if row else None
        if far:
            out.update(_row_types(far, profile))
    return frozenset(out)


def _target_column_findings(
    profile: dict[str, Any],
    far_types: frozenset[str],
    field_sets: dict[str, FieldSet] | None,
    path: str,
) -> list[SemanticFinding]:
    """A ``target`` or ``length`` column names fields of the LINKED entity (ENTITYVIEW-049).

    The rows' counterparts are the relationship's far side, narrowed by
    ``counterpartTypes`` when the section filters. A list of names NONE of which any of
    those types declares can never have a value, so its column (or its half of a length)
    is always empty. One declared name is enough: the others are alternatives for other
    types, which is what the list is for.

    Three cases, by how many of the reachable types have a resolved field set (a type this
    tenant has not installed, or a row written before the field summary existed, has none):

    * every type known and no name declared: ``ENTITYVIEW-049``, a refusal;
    * some type unknown and no KNOWN type declares a name: ``ENTITYVIEW-050``, a warning
      naming the types that could not be checked. The unknown type could be the one the
      column is for (a column meant for scenes, on a tenant that will install scenes
      later), so the write stands; but a misspelt name looks exactly the same, so it is
      said out loud instead of passing clean;
    * some type unknown and a known type declares a name: clean.

    When no reachable type is known at all (or the field sets were not read) nothing is
    judged. Only the tenant's own installed types count: an uninstalled type is never
    resolved from the shipped catalogue. ``asset`` is not one of the reachable types: it is
    not an entity type, and a row whose counterpart is an asset has no entity fields.
    """
    reachable = _row_types(far_types, profile)
    if not reachable or not field_sets:
        return []
    known = [t for t in reachable if t in field_sets]
    if not known:
        return []
    unchecked = [t for t in reachable if t not in field_sets]
    declared = frozenset().union(*(field_sets[t].names for t in known))
    out: list[SemanticFinding] = []
    for c, column in enumerate(_table_columns(profile)):
        if column.get("source") not in ("target", "length"):
            continue
        for key in ("fields", "endFields"):
            names = [name for name in column.get(key) or [] if isinstance(name, str)]
            # The list is tried in order and the cell shows the first name that has a
            # value, so it is judged as a WHOLE: `startTime, startAt, startsAt` on a table
            # of interviews is correct, with two names that are there for other types.
            # Only a list with no declared name at all can never show anything.
            if not names or any(name in declared for name in names):
                continue
            where = f"{path}.relationshipProfile.tableColumns.{c}.{key}"
            if unchecked:
                not_checked = (
                    f"{unchecked[0]} is not installed and was not checked"
                    if len(unchecked) == 1
                    else f"{unchecked} are not installed and were not checked"
                )
                out.append(
                    SemanticFinding(
                        code=CODE_TARGET_FIELD_PARTIAL,
                        field=where,
                        rule="target-field-exists-partial",
                        message=(
                            f"no installed type declares any of {names} (checked {known}); "
                            f"{not_checked}"
                        ),
                        severity=SEVERITY_WARNING,
                    )
                )
                continue
            out.append(
                SemanticFinding(
                    code=CODE_TARGET_FIELD,
                    field=where,
                    rule="target-field-exists",
                    message=(
                        f"none of {names} is a field of {reachable}, the types this "
                        "section's rows can be, so this column would always be empty"
                    ),
                )
            )
    return out


#: The zones each column preset draws, in column order. The contract's ``columns`` enum,
#: restated here because jsonschema applies no defaults: ``two`` is what a region without the
#: property means.
COLUMN_PRESET_ZONES: dict[str, tuple[str, ...]] = {
    "one": ("a",),
    "two": ("a", "b"),
    "three": ("a", "b", "c"),
    "wide-left": ("a", "b"),
    "wide-right": ("a", "b"),
}
DEFAULT_COLUMN_PRESET = "two"


def _region_zones(preset: Any) -> tuple[str, ...]:
    return COLUMN_PRESET_ZONES.get(str(preset), COLUMN_PRESET_ZONES[DEFAULT_COLUMN_PRESET])


def _layout_findings(definition: Any) -> list[SemanticFinding]:
    """A zone or span the region's column preset cannot honour (ENTITYVIEW-048, advisory).

    A region is a group's body, or the page-level zone grid of a groupless view. The renderer
    draws a section whose zone the preset lacks in the LAST zone the preset has and clamps a
    too-wide span, in authored order, so nothing is dropped; this only tells the author that
    the placement they stored is not what the layout will show. Always a warning, following
    how inert configuration is treated (ENTITYVIEW-012): the document stays publishable, and
    changing a region's preset therefore never turns stored placements into an error.
    """
    out: list[SemanticFinding] = []
    group_presets = {
        g.get("id"): g.get("columns") for g in _groups(definition) if isinstance(g.get("id"), str)
    }
    page_preset = (definition or {}).get("columns")
    for index, section in enumerate(_sections(definition)):
        placement = section.get("placement")
        if not isinstance(placement, dict) or placement.get("rail") is not None:
            continue
        group_id = placement.get("group")
        preset = group_presets.get(group_id) if group_id in group_presets else page_preset
        zones = _region_zones(preset)
        zone = placement.get("zone")
        if isinstance(zone, str) and zone not in zones:
            out.append(
                SemanticFinding(
                    code=CODE_LAYOUT_CLAMPED,
                    field=f"sections.{index}.placement.zone",
                    rule="zone-not-in-preset",
                    message=(
                        f"zone '{zone}' does not exist in this region's "
                        f"'{preset or DEFAULT_COLUMN_PRESET}' layout; the section is drawn "
                        f"in zone '{zones[-1]}' instead"
                    ),
                    severity=SEVERITY_WARNING,
                )
            )
        span = placement.get("span")
        if isinstance(span, int) and not isinstance(span, bool) and span > len(zones):
            out.append(
                SemanticFinding(
                    code=CODE_LAYOUT_CLAMPED,
                    field=f"sections.{index}.placement.span",
                    rule="span-clamped",
                    message=(
                        f"span {span} is wider than this region's "
                        f"'{preset or DEFAULT_COLUMN_PRESET}' layout ({len(zones)} "
                        f"column{'s' if len(zones) != 1 else ''}); it is drawn {len(zones)} wide"
                    ),
                    severity=SEVERITY_WARNING,
                )
            )
    return out


def _grouping_findings(definition: Any) -> list[SemanticFinding]:
    """All-or-nothing grouping, and every named group must exist.

    Two rules with one code because they are one authoring mistake seen from two
    sides. The renderer currently TOLERATES a dangling group by placing the
    section trailing (``layout.ts``) — tolerance is right at render time and wrong
    at write time: a definition that renders somewhere the author did not choose
    is exactly what this stage exists to refuse.
    """
    sections = _sections(definition)
    if not sections:
        return []
    group_ids = {str(g.get("id")) for g in _groups(definition) if g.get("id")}

    placements: list[tuple[int, dict[str, Any]]] = []
    for index, section in enumerate(sections):
        placement = section.get("placement")
        if isinstance(placement, dict):
            placements.append((index, placement))

    # The rail is outside the grouping question entirely.
    content = [(i, p) for i, p in placements if p.get("rail") is not True]
    grouped = [(i, p) for i, p in content if isinstance(p.get("group"), str) and p.get("group")]
    ungrouped = [
        (i, p) for i, p in content if not (isinstance(p.get("group"), str) and p.get("group"))
    ]

    out: list[SemanticFinding] = []
    for index, placement in grouped:
        name = str(placement.get("group"))
        if name not in group_ids:
            out.append(
                SemanticFinding(
                    code=CODE_GROUPING,
                    field=f"sections.{index}.placement.group",
                    rule="group-exists",
                    message=f"no group with id '{name}' is declared",
                )
            )

    if grouped and ungrouped:
        for index, _ in ungrouped:
            out.append(
                SemanticFinding(
                    code=CODE_GROUPING,
                    field=f"sections.{index}.placement",
                    rule="all-or-nothing-grouping",
                    message=(
                        "this view groups its sections, so every content section must name "
                        "a group; a groupless section in a grouped view has no band to render in"
                    ),
                )
            )
    return out


def _graph_findings(definition: Any, inputs: ResolutionInputs) -> list[SemanticFinding]:
    """Depth subset, launch points, and allow-list membership."""
    graph = (definition or {}).get("graph")
    if not isinstance(graph, dict):
        return []
    out: list[SemanticFinding] = []
    enabled = graph.get("enabled") is True

    allowed = [d for d in graph.get("allowedDepths") or [] if isinstance(d, int)]
    default_depth = graph.get("defaultDepth")
    if isinstance(default_depth, int) and allowed and default_depth not in allowed:
        out.append(
            SemanticFinding(
                code=CODE_GRAPH_DEPTH,
                field="graph.defaultDepth",
                rule="depth-in-subset",
                message=(
                    f"defaultDepth {default_depth} is not one of the allowed depths "
                    f"{sorted(allowed)}, so the modal would open at a depth this view "
                    "does not offer"
                ),
            )
        )

    launch = graph.get("launchPoints")
    launch = launch if isinstance(launch, dict) else {}
    has_launch = launch.get("headerAction") is True or launch.get("launcherSection") is True
    if enabled and not has_launch:
        out.append(
            SemanticFinding(
                code=CODE_GRAPH_LAUNCH,
                field="graph.launchPoints",
                rule="launch-point-required",
                message=("the graph is enabled with no launch point, so nothing can open it"),
            )
        )
    if enabled and launch.get("launcherSection") is True:
        has_launcher_section = any(
            s.get("component") == "graph-launcher" and _is_visible(s) for s in _sections(definition)
        )
        if not has_launcher_section:
            out.append(
                SemanticFinding(
                    code=CODE_GRAPH_LAUNCH,
                    field="graph.launchPoints.launcherSection",
                    rule="launcher-section-required",
                    message=(
                        "launcherSection is on but the view places no visible "
                        "graph-launcher section"
                    ),
                )
            )

    catalog = inputs.relationship_types
    if catalog is not None and inputs.relationship_catalog_authoritative:
        for i, rel_id in enumerate(graph.get("relationshipTypeAllowList") or []):
            if not isinstance(rel_id, str):
                continue
            row = catalog.get(rel_id)
            if row is None or row.deprecated:
                out.append(
                    SemanticFinding(
                        code=CODE_RELATIONSHIP_UNKNOWN,
                        field=f"graph.relationshipTypeAllowList.{i}",
                        rule="relationship-exists",
                        message=(
                            f"relationship type '{rel_id}' is not a published relationship "
                            "type, so allowing it filters the graph to nothing"
                        ),
                    )
                )
    return out


def _action_findings(definition: Any, inputs: ResolutionInputs) -> list[SemanticFinding]:
    """Orphaned slots, selection-on-asset-sections-only, row-on-row-sections-only, workflows."""
    actions = _actions(definition)
    if not actions:
        return []
    sections = _sections(definition)
    by_id = {str(s.get("id")): s for s in sections if s.get("id")}
    out: list[SemanticFinding] = []

    for index, action in enumerate(actions):
        path = f"actions.{index}"
        placement = action.get("placement")
        section_id = action.get("sectionId")

        if placement in ("section", "row", "selection"):
            if not isinstance(section_id, str) or section_id not in by_id:
                out.append(
                    SemanticFinding(
                        code=CODE_ACTION_ORPHAN,
                        field=f"{path}.sectionId",
                        rule="action-slot-owner",
                        message=(
                            f"'{placement}' action slots must name an existing section; "
                            f"'{section_id}' does not resolve"
                        ),
                    )
                )
            elif placement == "selection":
                owner = by_id[section_id]
                if owner.get("component") not in ASSET_COMPONENTS:
                    out.append(
                        SemanticFinding(
                            code=CODE_ACTION_SELECTION,
                            field=f"{path}.sectionId",
                            rule="selection-on-asset-section",
                            message=(
                                "selection actions require a selectable section; "
                                f"'{section_id}' is a '{owner.get('component')}' and offers "
                                "no selection"
                            ),
                        )
                    )
            elif placement == "row":
                # The sibling of the selection rule above, and it exists for the
                # same reason: without it a row slot on a component that renders no rows
                # published cleanly and then nothing drew it. A silent drop is worse than a
                # refusal — the author sees a saved action and no affordance, with nothing
                # anywhere naming why. See ``ComponentContract.offers_rows`` for why the
                # legal set is the two TABLE components and not every repeating component.
                owner = by_id[section_id]
                if owner.get("component") not in ROW_COMPONENTS:
                    out.append(
                        SemanticFinding(
                            code=CODE_ACTION_ROW,
                            field=f"{path}.sectionId",
                            rule="row-on-row-section",
                            message=(
                                "row actions need a section that renders rows; "
                                f"'{section_id}' is a '{owner.get('component')}' and offers "
                                "no per-row affordance"
                            ),
                        )
                    )

        workflow_id = action.get("workflowId")
        known = inputs.known_workflow_ids
        if isinstance(workflow_id, str) and known is not None and workflow_id not in known:
            out.append(
                SemanticFinding(
                    code=CODE_WORKFLOW_REF,
                    field=f"{path}.workflowId",
                    rule="workflow-exists",
                    message=f"workflow '{workflow_id}' does not exist",
                    # ADVISORY — see the
                    # module doc. With no projection a reference cannot be
                    # refuted, and refusing on an unperformable lookup would
                    # block every definition carrying an action.
                    severity=SEVERITY_WARNING if WORKFLOW_RULE_IS_ADVISORY else SEVERITY_BLOCKING,
                )
            )
    return out


# ---------------------------------------------------------------------------
# The publish gate
# ---------------------------------------------------------------------------


def publish_gate_findings(
    definition: Any,
    inputs: ResolutionInputs | None = None,
) -> list[SemanticFinding]:
    """Publish-only rules, on top of every save-time rule.

    Returns save-time findings PLUS the publish-only ones, so the gate is one
    call and "zero blocking errors" is one predicate. The publish-only rules are
    the ones a DRAFT is allowed to violate while it is being built: an author
    mid-composition legitimately has no content section yet, and blocking their
    save would make the editor unusable.
    """
    inputs = inputs or ResolutionInputs()
    findings = list(validate_semantics(definition, inputs))
    sections = _sections(definition)
    visible = [s for s in sections if _is_visible(s)]

    if len(visible) > MAX_VISIBLE_SECTIONS:
        findings.append(
            SemanticFinding(
                code=CODE_SECTION_BUDGET,
                field="sections",
                rule="visible-section-budget",
                message=(
                    f"{len(visible)} visible sections exceeds the {MAX_VISIBLE_SECTIONS}-section "
                    "budget; hide or remove sections before publishing"
                ),
            )
        )

    if not any(str(s.get("component")) in CONTENT_COMPONENTS for s in visible):
        findings.append(
            SemanticFinding(
                code=CODE_NO_CONTENT,
                field="sections",
                rule="content-section-required",
                message=(
                    "a published view needs at least one visible content section; "
                    "a page of only chrome (graph launcher, help block) shows the reader nothing"
                ),
            )
        )

    findings.extend(_title_binding_findings(definition, inputs))
    return findings


def _title_binding_findings(definition: Any, inputs: ResolutionInputs) -> list[SemanticFinding]:
    """The title binding must RESOLVE, not merely be present.

    Skipped when the field set is unresolvable (never false-flag). Absent is fine
    at publish: the renderer's identity precedence falls back to the type name,
    which is a designed state, not a broken one — so this rule fires only on a
    binding that NAMES a field the type does not have.
    """
    if inputs.field_sets is None:
        return []
    field_set = (inputs.field_sets or {}).get(_entity_type_id(definition))
    if field_set is None:
        return []
    header = (definition or {}).get("header")
    if not isinstance(header, dict):
        return []
    binding = header.get("titleBinding")
    if not isinstance(binding, str) or not binding:
        return []
    if binding in field_set.names:
        return []
    return [
        SemanticFinding(
            code=CODE_TITLE_BINDING,
            field="header.titleBinding",
            rule="title-resolves",
            message=(
                f"the title binding names '{binding}', which this entity type does not "
                "have, so every page would fall back to the type name"
            ),
        )
    ]
