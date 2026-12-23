"""Which segment lanes the search projection may write, derived from the registry.

This replaces a hard-coded two-namespace allowlist in the segment indexer
(``SEGMENT_NAMESPACES``). That literal had drifted badly: the namespace seeder
governs FOUR lanes — ``audio.transcript``, ``audio.speaker-turns``,
``appearances.people``, ``video.shots`` — and the allowlist admitted two, so a
shipped face pipeline and a shipped shot pipeline wrote lanes that were silently
never searchable. Nothing failed; the rows simply were not there.

TWO GATES, NOT ONE
------------------
The single most important thing here is that *eligible* and *indexed* are
different questions, and collapsing them is what made the old allowlist wrong.

**Eligible** — this lane is a real, governed, active segment lane on an asset with
at least one queryable field. It means "search is allowed to know about this".

**Indexed** — eligible AND the lane nominates at least one field as a retrieval
TEXT surface. It means "search actually writes documents for this".

Why the second gate keys on text rather than on any queryable field: a segment row
is the retrieval unit. Rows enter a result set by being *retrieved* by a channel,
and a lexical channel needs an analyzed text surface. A lane with queryable
keywords but no text surface can therefore never be retrieved — its rows could
only ever narrow a candidate set they can never join. Writing them buys nothing
and costs real volume: ``video.shots`` at ~5 s average shot length is ~1,440
documents for a two-hour broadcast against ~240 transcript units at a 30 s target,
so indexing it would multiply the segment corpus ~6× for rows no query can reach.

WHY NOT "HAS A SEARCHABLE FIELD"
--------------------------------
Tempting, and wrong. ``_SEGMENT_DEFAULTS`` in the type seeder injects ``label``
and ``notes`` as ``searchable=True`` into EVERY seeded segment schema, including
``video.shots``. So "declares a searchable field" is true of every lane that
exists and can never exclude anything — a gate that always passes. The honest
discriminator is the granularity policy's ``text_fields`` role, which is an
explicit authoring statement that a field's text is a retrieval surface, made per
lane and independent of whether the lane coalesces (a disabled policy still
assembles ``phrase_text`` from ``text_fields``).

That is also what makes this promise true: the day ``video.shots``
gains a ``summary`` and names it in ``text_fields``, it becomes searchable with no
code change and no mapping change.

FAILURE IS LOUD, NEVER SILENT
-----------------------------
An absent projection is NOT treated as "index nothing" and NOT as "index
everything". Both are silent corpus-wide wrongness — the first empties search, the
second floods it. :class:`NamespaceEligibilityUnknown` is raised instead, so the
stream record fails, retries, and alarms. "I cannot know whether this lane belongs
in the index" is a real state and it must look like one.
"""

from __future__ import annotations

from dataclasses import dataclass, field

#: The one (scope, grain) pair the SEGMENT projection concerns itself with.
#:
#: Deliberately narrower than the schema domain's ``GOVERNED_NAMESPACE_SCOPES``
#: rather than a copy of it: this is not a restatement of which pairs host
#: versioned metadata (that is the registry's business), it is a statement of what
#: a segment indexer indexes. Copying the governed set here would create a second
#: place for the registry's rules to drift.
_SEGMENT_SCOPE = "asset"
_SEGMENT_GRAIN = "segment"

#: The status a namespace record must carry to be searchable at all.
_ACTIVE = "active"


class NamespaceEligibilityUnknown(RuntimeError):
    """The projection could not answer whether a namespace is indexed.

    Raised rather than defaulted. See the module docstring: every default is a
    silent lie about the whole corpus.
    """


@dataclass(frozen=True)
class NamespaceEligibility:
    """One namespace's searchability, as derived from its registry record.

    ``queryable_fields`` and ``text_fields`` are carried as names rather than
    counts so a support question ("why is this lane not searchable?") is answerable
    from the stored row alone, without re-deriving anything.
    """

    namespace: str
    scope: str = ""
    grain: str = ""
    status: str = ""
    is_output_contract: bool = False
    queryable_fields: tuple[str, ...] = ()
    text_fields: tuple[str, ...] = ()
    #: Monotonic ordering key for last-writer-wins. The schema's resolved version.
    revision: int = 0
    #: ``{field name: declared type}`` of every field the live version names, and whether the
    #: version is open and the block's loose-blob switch is on. The asset indexer splits a stored
    #: value into named and loose keys with them (``shared_utilities.loose_index``).
    field_types: dict[str, str] = field(default_factory=dict)
    open: bool = False
    loose_blob_index: bool = False

    @property
    def is_segment_lane(self) -> bool:
        """Whether this is a segment lane on an asset at all."""
        return self.scope == _SEGMENT_SCOPE and self.grain == _SEGMENT_GRAIN

    @property
    def is_eligible(self) -> bool:
        """Whether search may know about this lane."""
        return (
            self.is_segment_lane
            and self.status == _ACTIVE
            and not self.is_output_contract
            and bool(self.queryable_fields)
        )

    @property
    def is_indexed(self) -> bool:
        """Whether search writes documents for this lane."""
        return self.is_eligible and bool(self.text_fields)

    def why_not_indexed(self) -> str | None:
        """The single reason this lane is not indexed, or None when it is.

        Exists so the skip is EXPLAINABLE. The allowlist this replaces logged
        "outside the projected set", which named no cause and pointed at no fix.
        """
        if not self.is_segment_lane:
            return (
                f"scope/grain is {self.scope!r}/{self.grain!r}, not "
                f"{_SEGMENT_SCOPE!r}/{_SEGMENT_GRAIN!r}"
            )
        if self.is_output_contract:
            return "the schema is a producer output contract, so it stores nothing"
        if self.status != _ACTIVE:
            return f"the namespace status is {self.status!r}, not {_ACTIVE!r}"
        if not self.queryable_fields:
            return "the namespace declares no queryable field"
        if not self.text_fields:
            return (
                "the granularity policy nominates no text_fields, so the lane has no "
                "retrieval text surface and its rows could never be retrieved"
            )
        return None


@dataclass(frozen=True)
class NamespaceEligibilityProjection:
    """Every namespace the assets domain has been told about, keyed by namespace."""

    entries: dict[str, NamespaceEligibility] = field(default_factory=dict)

    def get(self, namespace: str) -> NamespaceEligibility | None:
        return self.entries.get(namespace)

    def is_indexed(self, namespace: str) -> bool:
        """Whether ``namespace`` is indexed.

        Raises:
            NamespaceEligibilityUnknown: When the namespace has no entry. An
                unknown lane is not a not-indexed lane — see the module docstring.
        """
        entry = self.entries.get(namespace)
        if entry is None:
            raise NamespaceEligibilityUnknown(
                f"no eligibility record for namespace {namespace!r}; refusing to guess "
                "whether its segments belong in the index"
            )
        return entry.is_indexed

    def indexed_namespaces(self) -> tuple[str, ...]:
        """Every indexed namespace, in stable order."""
        return tuple(sorted(ns for ns, e in self.entries.items() if e.is_indexed))

    def eligible_namespaces(self) -> tuple[str, ...]:
        """Every eligible namespace, in stable order — a superset of the indexed."""
        return tuple(sorted(ns for ns, e in self.entries.items() if e.is_eligible))


#: An empty projection. Explicitly NOT a usable default: every read against it
#: raises. It exists so a caller can hold "nothing loaded yet" without inventing a
#: sentinel that a later refactor mistakes for "nothing is indexed".
EMPTY_ELIGIBILITY = NamespaceEligibilityProjection()


#: The V2 plane string that means "this block's fields live on segments".
_SEGMENT_PLANE = "segment"

#: The mapping type that makes a lane retrievable by a lexical channel.
_ANALYZED = "text"


def eligibility_from_block_publish(
    *,
    namespace: str,
    plane: str,
    revision: int,
    mapping: dict | None,
    queryable_fields: object,
    status: str = _ACTIVE,
    field_types: object = None,
    open: bool = False,  # noqa: A002 - the block's own word for it
    loose_blob_index: bool = False,
) -> NamespaceEligibility:
    """Build one entry from a V2 ``BlockVersionPublished`` payload.

    **Why V2 needs its own builder rather than reusing the V1 one.** A V1
    ``SchemaVersionPublished`` carries a ``segment`` block that states ``textFields``
    directly — an authoring statement in the granularity policy. A V2 block states no such
    thing: a field declares a TYPE and a capability, and the physical mapping is *derived*
    from that declaration by ``schema.mapping_generator``. So the V2 equivalent of "this lane
    has a retrieval text surface" is not a declaration to copy, it is a property of the
    generated mapping.

    ``text_fields`` is therefore read from the MAPPING — every leaf generated as an analyzed
    ``text`` field — for the same reason bindings are derived from the mapping and not from
    the declared capability: the mapping is what the index can actually serve, and a capability
    the mapping cannot serve is not a capability. A declaration-derived answer here could say
    a lane is retrievable while its only text leaf came out as a ``keyword``, which no lexical
    channel can match.

    **A non-segment plane still yields an entry**, one that reads as not a segment lane. That
    is deliberate and matches the V1 builder's posture on a malformed segment block: a lane
    nothing has ever said anything about must raise
    :class:`NamespaceEligibilityUnknown` at read time, and a lane that has been described and
    found inapplicable must be explainable. Writing the row is what keeps those two states
    distinguishable. The caller decides whether an asset-plane block is worth a write at all.
    """
    is_segment = plane == _SEGMENT_PLANE
    return NamespaceEligibility(
        namespace=namespace,
        scope=_SEGMENT_SCOPE if is_segment else "",
        grain=_SEGMENT_GRAIN if is_segment else plane,
        status=status,
        # A V2 block is never a producer output contract: output contracts are a V1 schema
        # kind, and V2 replaced them with node manifests, which mint no namespace at all.
        is_output_contract=False,
        queryable_fields=_names(queryable_fields),
        text_fields=analyzed_leaves(mapping),
        revision=revision,
        field_types=_types(field_types),
        open=bool(open),
        loose_blob_index=bool(loose_blob_index),
    )


def analyzed_leaves(mapping: dict | None, *, prefix: str = "") -> tuple[str, ...]:
    """Every leaf in a generated sub-mapping typed as analyzed ``text``, dotted and sorted.

    Recurses through ``properties`` so a nested object's leaves are found — a block's fields
    may be one level down (``properties.mood``) or several (``properties.scene.properties.mood``)
    depending on how the namespace was authored, and stopping at the first level would report
    a lane with only nested text as having no text surface.

    A ``text`` field's ``fields`` sub-mappings (``mood.keyword``) are NOT descended into. A
    sub-field is not a separate retrieval surface — it is the same field, indexed a second way
    — and counting it would double the reported surface for one authored field.
    """
    properties = (mapping or {}).get("properties")
    if not isinstance(properties, dict):
        return ()
    found: set[str] = set()
    for name, spec in properties.items():
        if not isinstance(spec, dict):
            continue
        path = f"{prefix}{name}"
        if spec.get("type") == _ANALYZED:
            found.add(path)
            continue
        found.update(analyzed_leaves(spec, prefix=f"{path}."))
    return tuple(sorted(found))


def _names(raw: object) -> tuple[str, ...]:
    """Coerce a wire list of field names, dropping anything unusable.

    Sorted for a stable stored row: an unordered list would make two projections
    of the same publish differ byte for byte and look like a real change.
    """
    if not isinstance(raw, list):
        return ()
    return tuple(sorted({str(name) for name in raw if isinstance(name, str) and name}))


def _types(raw: object) -> dict[str, str]:
    """Coerce a wire ``{name: type}`` map, dropping anything unusable."""
    if not isinstance(raw, dict):
        return {}
    return {
        str(name): str(declared)
        for name, declared in raw.items()
        if isinstance(name, str) and name and isinstance(declared, str)
    }


def load_eligibility(rows: list[dict]) -> NamespaceEligibilityProjection:
    """Build a projection from stored rows.

    A row missing its namespace is dropped rather than raising: one malformed row must
    not make every OTHER lane unanswerable, which is what an exception here would do.
    The dropped lane then reads as unknown, which fails loudly on its own next record —
    the failure stays attached to the lane that caused it.
    """
    entries: dict[str, NamespaceEligibility] = {}
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        namespace = row.get("namespace")
        if not isinstance(namespace, str) or not namespace:
            continue
        entries[namespace] = NamespaceEligibility(
            namespace=namespace,
            scope=str(row.get("scope") or ""),
            grain=str(row.get("grain") or ""),
            status=str(row.get("status") or ""),
            is_output_contract=bool(row.get("is_output_contract")),
            queryable_fields=_names(list(row.get("queryable_fields") or [])),
            text_fields=_names(list(row.get("text_fields") or [])),
            revision=int(row.get("revision") or 0),
            field_types=_types(row.get("field_types")),
            open=bool(row.get("open")),
            loose_blob_index=bool(row.get("loose_blob_index")),
        )
    return NamespaceEligibilityProjection(entries=entries)


def eligibility_row(entry: NamespaceEligibility) -> dict:
    """The stored shape of one entry — snake_case, DynamoDB-safe.

    ``is_eligible``/``is_indexed`` are written alongside the inputs even though they are
    derived. Duplication on purpose: an operator reading the table has the ANSWER without
    re-deriving the rule, and a rule change becomes visible as a diff on the next publish
    instead of silently reinterpreting stored rows.
    """
    return {
        "namespace": entry.namespace,
        "scope": entry.scope,
        "grain": entry.grain,
        "status": entry.status,
        "is_output_contract": entry.is_output_contract,
        "queryable_fields": list(entry.queryable_fields),
        "text_fields": list(entry.text_fields),
        "revision": entry.revision,
        "field_types": dict(entry.field_types),
        "open": entry.open,
        "loose_blob_index": entry.loose_blob_index,
        "is_eligible": entry.is_eligible,
        "is_indexed": entry.is_indexed,
        "not_indexed_reason": entry.why_not_indexed(),
    }
