"""SCHEMA-NNN error code catalog for the Schema Service.

Each error maps to a shared_utilities.exceptions base exception class
(NotFoundError, ConflictError, ForbiddenError, UnprocessableEntityError,
ValidationError) and is registered in the platform Error Code Catalog.
"""

from shared_utilities.exceptions import (
    ConflictError,
    ForbiddenError,
    MediaLakeError,
    NotFoundError,
    UnprocessableEntityError,
    ValidationError,
)


class SchemaError(MediaLakeError):
    """Base exception for all Schema Service errors."""

    pass


class SchemaValidationError(SchemaError):
    """Schema validation failed."""

    def __init__(
        self, message: str, error_code: str = "SCHEMA_VALIDATION_ERROR", field: str | None = None
    ) -> None:
        super().__init__(message, error_code=error_code, status_code=422, field=field)


class SchemaNotFoundError(NotFoundError):
    """Schema not found (SCHEMA-001)."""

    def __init__(self, message: str = "Schema not found") -> None:
        super().__init__(message)
        self.error_code = "SCHEMA-001"


class SchemaNameCollisionError(ConflictError):
    """Schema name already exists for this tenant/scope (SCHEMA-004)."""

    def __init__(self, message: str = "Schema name already exists") -> None:
        super().__init__(message)
        self.error_code = "SCHEMA-004"


class FieldNameCollisionError(ConflictError):
    """Field name collision within the schema (SCHEMA-005)."""

    def __init__(self, message: str = "Field name collision") -> None:
        super().__init__(message)
        self.error_code = "SCHEMA-005"


class PublishedVersionImmutableError(UnprocessableEntityError):
    """Published version is immutable (SCHEMA-006)."""

    def __init__(self, message: str = "Published version is immutable") -> None:
        super().__init__(message)
        self.error_code = "SCHEMA-006"


class SystemDefinedImmutableError(ForbiddenError):
    """Cannot modify a system-defined field (SCHEMA-007)."""

    def __init__(self, message: str = "Cannot modify system-defined field") -> None:
        super().__init__(message)
        self.error_code = "SCHEMA-007"


class TenantMayNotMutateSystemRecordError(SystemDefinedImmutableError):
    """A tenant tried to mutate a SYSTEM-origin catalog record (SCHEMA-007).

    A subclass rather than a reuse of the parent, and rather than a new code. The *rule* is
    identical to SCHEMA-007 — system-defined records are not editable by tenants — so giving it
    a second code would make one rule answer two ways depending on which record type refused,
    and a client cannot reasonably branch on that. What the subclass buys is that the fence
    protecting the whole shared catalog (see :mod:`domain.origin_fence`) is greppable and
    testable as its own thing, rather than indistinguishable from the original field-level check
    it generalizes.
    """


class MaxFieldsExceededError(UnprocessableEntityError):
    """Resolved schema exceeds 200 fields (SCHEMA-011)."""

    def __init__(self, message: str = "Resolved schema exceeds 200 fields") -> None:
        super().__init__(message)
        self.error_code = "SCHEMA-011"


class ObjectDepthExceededError(UnprocessableEntityError):
    """Nested object field exceeds depth 5 (SCHEMA-012)."""

    def __init__(self, message: str = "Object nesting exceeds depth 5") -> None:
        super().__init__(message)
        self.error_code = "SCHEMA-012"


class ZeroResolvedFieldsError(UnprocessableEntityError):
    """Resolved schema has zero fields (SCHEMA-015)."""

    def __init__(self, message: str = "Resolved schema has zero fields") -> None:
        super().__init__(message)
        self.error_code = "SCHEMA-015"


class DeprecatedArchivedAssignmentError(UnprocessableEntityError):
    """Cannot assign to a deprecated or archived schema (SCHEMA-017).

    **Nothing in this service raises it, and it is kept deliberately.** SCHEMA-017 is a
    LIVE contract code that this service defines and CONSUMERS enforce: the rule is
    "archived rejects every write; deprecated rejects a NEW assignment but lets an
    existing one keep writing with a warning", and the enforcement point is necessarily
    the writer -- ``assets/domain/schema_validator.py`` emits it as a field-level error or
    warning, ``prompts/infra/schema_gateway.py`` applies it as a reject-new switch at
    publish, ``domain/capabilities.py`` keeps deprecated types listed because of it, and
    ``domain/lifecycle.json`` and ``docs/api/schema.yaml``'s
    ``deprecateBlockVersion`` both cite the number.

    So this class is the code's OWNER, not its raiser. Deleting it for having no caller
    leaves a documented number unowned in the registry that ``test_origin_fence``'s
    "one code, one meaning" guard reads -- which is precisely how -017 would later be
    re-minted for something unrelated while every consumer still spells it in a message.
    """

    def __init__(self, message: str = "Schema is deprecated or archived") -> None:
        super().__init__(message)
        self.error_code = "SCHEMA-017"


class SecondDraftError(ConflictError):
    """Only one draft per schema at a time (SCHEMA-021)."""

    def __init__(self, message: str = "Only one draft per schema at a time") -> None:
        super().__init__(message)
        self.error_code = "SCHEMA-021"


class InvalidEndpointTypeError(UnprocessableEntityError):
    """Invalid endpoint type format (SCHEMA-023)."""

    def __init__(self, message: str = "Invalid endpoint type format") -> None:
        super().__init__(message)
        self.error_code = "SCHEMA-023"


class InvalidOriginTypeKeyError(ValidationError):
    """Invalid origin or type-key format (SCHEMA-025)."""

    def __init__(self, message: str = "Invalid origin or type-key format") -> None:
        super().__init__(message)
        self.error_code = "SCHEMA-025"


class SchemaScopeRuleError(UnprocessableEntityError):
    """Scope-rule violation on a typed sub-collection (SCHEMA-026).

    Raised when a request tries to declare a capability that is not permitted
    on the requested route's scope — e.g. a ``presentation`` block on an
    asset-schema route (only entity-type / collection-type definitions carry
    ``presentation``), or a namespace scope/grain/bindings mismatch handled
    elsewhere by :func:`domain.namespace.validate_namespace_scope`.
    """

    def __init__(self, message: str = "Scope-rule violation") -> None:
        super().__init__(message)
        self.error_code = "SCHEMA-026"


class InvalidTemporalSpatialConfigError(UnprocessableEntityError):
    """Invalid temporal or spatial field configuration (SCHEMA-027)."""

    def __init__(self, message: str = "Invalid temporal/spatial field config") -> None:
        super().__init__(message)
        self.error_code = "SCHEMA-027"


# SCHEMA-022, SCHEMA-024 and SCHEMA-028 are RETIRED with the legacy schema model: the two
# composition errors, the cardinality error and ``ArchiveScheduleError`` (the deleted
# ``infra/scheduler.py``). The entity service keeps raising its own SCHEMA-024 for link
# cardinality.
#
# SCHEMA-016, 019, 020, 049, 051 to 058 and 070 are RETIRED with profiles, mounts, axes and
# compositions. A retired number is not recycled.
#
# SCHEMA-013/014/018/029/030 are RETIRED, not free. They belonged to the retired model
# migration orchestration, whose entry point was
# ``POST /schemas/{typedSchema}/{schemaId}/migrations``. An error code
# is part of the wire contract, so a retired number is not recycled — a client with
# stored handling for "migration already running" must not start receiving a
# different meaning under the same code.


# ---------------------------------------------------------------------------
# blocks and fields (SCHEMA-040 … SCHEMA-062)
# ---------------------------------------------------------------------------
# The normative catalog is ``docs/api/schema.yaml``; the lifecycle edges that
# raise these are in ``contracts/schema/lifecycle.json``.
#
# Numbering note: the block starts at -040 and the two If-Match
# codes are -060/-061, NOT -030/-031. -030 was ``MigrationStopError`` (now retired
# with the retired migration subsystem, and retired is not free — see the note above) and
# -031 is ``InvalidGranularityPolicy`` in ``domain/granularity_policy.py``, which
# SURVIVES into the current model on the ``BlockVersion`` record. Reusing either would give one code
# two meanings in the same service.


class OpaqueIdRequiredError(ValidationError):
    """A supplied id is derivable, readable, or not permitted here (SCHEMA-040).

    Two rejections share this code because they share a cause — a caller
    reaching past the id contract:

    * the supplied id's body is not opaque (a readable slug rather than a
      UUID), so downstream code could come to parse or compose it, which is
      exactly what the portable-id rule removed;
    * an id was supplied in the **system** partition by a principal without
      platform schema authority, which is impersonation of a system field.
    """

    def __init__(self, message: str = "Supplied id must be opaque") -> None:
        super().__init__(message)
        self.error_code = "SCHEMA-040"


class FieldSemanticsImmutableError(UnprocessableEntityError):
    """A semantic attribute was changed on a referenced field (SCHEMA-041).

    A ``Field``'s semantic attributes — ``type``, ``constraints``,
    ``unit``, enum values, capability floor — freeze the moment a published
    (``active``) ``BlockVersion`` references it, because those attributes are
    covered by that major's ``contentHash`` and its published field snapshot.
    Presentation attributes stay mutable. A semantic change mints a **new
    field id**; it never edits the old one.
    """

    def __init__(self, message: str = "Field semantics are immutable once referenced") -> None:
        super().__init__(message)
        self.error_code = "SCHEMA-041"


class FieldIdCollisionError(ConflictError):
    """The supplied ``fieldId`` already exists (SCHEMA-042).

    Raised from the **conditional put**, never from a preceding read: a
    check-then-write would let two concurrent creates supplying one id both
    succeed.
    """

    def __init__(self, message: str = "Field id already exists") -> None:
        super().__init__(message)
        self.error_code = "SCHEMA-042"


class BlockNamespaceCollisionError(ConflictError):
    """The block namespace is already claimed (SCHEMA-043).

    Two rules, one code, because a client can act on both the same way — pick another namespace,
    or copy or extend the block that already holds it:

    * another block **in this tenant** holds it (the claim row's conditional put), or
    * the **platform catalog** holds it, which is checked explicitly because the claim row's key
      includes the tenant and so its conditional put constrains one partition only.
    """

    def __init__(self, message: str = "Block namespace already exists") -> None:
        super().__init__(message)
        self.error_code = "SCHEMA-043"


class BlockAttributeImmutableError(UnprocessableEntityError):
    """An immutable ``Block`` attribute was submitted (SCHEMA-044).

    ``namespace`` and ``plane`` are identity, not settings:
    the namespace is the ``_block`` stamp, the grant vocabulary, the storage
    key and the mapping path, and the plane decides which index a write lands
    in. There is no rename and no plane change — a different namespace or a
    different plane is a different block.
    """

    def __init__(self, message: str = "Attribute is immutable on a block") -> None:
        super().__init__(message)
        self.error_code = "SCHEMA-044"


class DuplicateFieldNameError(UnprocessableEntityError):
    """Two field references share one wire name in this major (SCHEMA-045).

    **422, not 409**, and the frozen contract says so. A 409 asserts a conflict with existing
    server state; this duplicate is entirely within the submitted body — the caller sent two
    references under one name — so nothing on the server is in conflict. The class was a
    ``ConflictError`` until the create route and the contract-vs-code
    disagreement surfaced. Safe to correct rather than document: SCHEMA-045 is in the
    current-model range and nothing is deployed.

    Uniqueness is ``(blockId, major, name)`` and is validated **inside the
    single BlockVersion item write** — a GSI is neither unique nor
    strongly consistent, so a check-then-write against one would admit two
    field ids under one name on concurrent creates.
    """

    def __init__(self, message: str = "Duplicate field name in this major") -> None:
        super().__init__(message)
        self.error_code = "SCHEMA-045"


class MissingGranularityPolicyError(UnprocessableEntityError):
    """A segment-plane block published without a granularity policy (SCHEMA-046).

    The policy decides which documents exist, so a segment-plane major without
    one has no defined unit of storage.
    """

    def __init__(self, message: str = "Segment-plane block requires a granularityPolicy") -> None:
        super().__init__(message)
        self.error_code = "SCHEMA-046"


class UnexpectedGranularityPolicyError(UnprocessableEntityError):
    """An asset-plane block carries a granularity policy (SCHEMA-047).

    Granularity is segment-plane only. Accepting it on the asset plane would
    store a policy nothing reads, which reads as configured behaviour.
    """

    def __init__(self, message: str = "Granularity policy is segment-plane only") -> None:
        super().__init__(message)
        self.error_code = "SCHEMA-047"


class MajorNotDraftError(UnprocessableEntityError):
    """The major is not in ``draft`` (SCHEMA-048)."""

    def __init__(self, message: str = "Major is not in draft") -> None:
        super().__init__(message)
        self.error_code = "SCHEMA-048"


class LastLiveMajorError(ConflictError):
    """Archiving the block's last live major needs ``confirm: true`` (SCHEMA-073).

    Nothing else resolves once the last live major is gone, so the block can no longer
    validate a write. The impact route lists what still uses the major; the caller reads it
    and repeats the request with the confirmation.
    """

    def __init__(self, message: str = "This is the last live major of the block") -> None:
        super().__init__(message)
        self.error_code = "SCHEMA-073"


class BaseVersionNotLiveError(ConflictError):
    """A draft's base major has no ``active`` row to build a minor or patch on (SCHEMA-074)."""

    def __init__(self, message: str = "The base major is not active") -> None:
        super().__init__(message)
        self.error_code = "SCHEMA-074"


class MajorNotDeprecatedError(UnprocessableEntityError):
    """The major is not ``deprecated``, so it cannot be archived (SCHEMA-050)."""

    def __init__(self, message: str = "Major is not deprecated") -> None:
        super().__init__(message)
        self.error_code = "SCHEMA-050"


class IllegalTransitionError(UnprocessableEntityError):
    """The requested lifecycle transition is not legal from here (SCHEMA-059).

    The response carries ``currentStatus`` and the legal transitions from it,
    per ``contracts/schema/lifecycle.json``.
    """

    def __init__(self, message: str = "Illegal lifecycle transition") -> None:
        super().__init__(message)
        self.error_code = "SCHEMA-059"


class StalePreconditionError(SchemaError):
    """The ``If-Match`` value is stale (SCHEMA-060, HTTP 412)."""

    def __init__(self, message: str = "If-Match value is stale") -> None:
        super().__init__(message, error_code="SCHEMA-060", status_code=412)


class PreconditionRequiredError(SchemaError):
    """``If-Match`` is required on this operation and was absent (SCHEMA-061, HTTP 428).

    Required on every mutating block-config operation: a lost update is a silent
    correctness bug, not a merge conflict a caller can see.
    """

    def __init__(self, message: str = "If-Match is required on this operation") -> None:
        super().__init__(message, error_code="SCHEMA-061", status_code=428)


class TenantFieldInSystemBlockError(UnprocessableEntityError):
    """A system block referenced a tenant-origin field (SCHEMA-062).

    **422, not 400.** The request is well-formed; what it asks for is not permissible given
    what those fields *are*. Same category as its sibling ``SCHEMA-041``
    (``FieldSemanticsImmutableError``), which is also unprocessable rather than malformed —
    and a 400 would tell a caller to check its JSON.

    Its own code rather than the generic validation one, because the remedy is
    specific and not guessable from a generic message: the field belongs in the
    tenant's own **extension block**, not in the system block's field list. "Invalid
    field" would send an author looking for a malformed definition.

    The harm is cross-tenant and structural, not cosmetic. A system block is shared
    by every tenant, so one tenant-origin field inside one system block appears in
    every tenant's compiled artifact: the field *name* leaks (it is the JSON
    property, the mapping path and the query key) and every other tenant gains a
    governed path it cannot write and never asked for.

    Numbering: -062, the next free code. -041 reads like the natural choice and
    is already ``ReferencedFieldImmutableError`` above, which is the collision
    the numbering note exists to prevent.
    """

    def __init__(self, message: str = "A system block cannot include a tenant field") -> None:
        super().__init__(message)
        self.error_code = "SCHEMA-062"


class BlockVersionWriteConflictError(ConflictError):
    """A block-version write lost a race (SCHEMA-063, 409).

    Raised when the conditional ``put_block_version`` found the major already
    present (two concurrent creates) or no longer in the status the lifecycle
    transition read (two concurrent publishes, or a publish racing an in-place
    draft edit). Before the write was conditional, the loser silently
    overwrote the winner — including an immutable published major.
    """

    def __init__(self, message: str = "Block version was written concurrently") -> None:
        super().__init__(message)
        self.error_code = "SCHEMA-063"


class UnclassifiedChangeError(UnprocessableEntityError):
    """A draft differs from its base in a way the bump table does not name (SCHEMA-071, 422).

    The classifier refuses to guess a bump. A new attribute of the version model must be
    given a row in the table before a change to it can publish.
    """

    def __init__(
        self, message: str = "The draft changes something the bump table does not name"
    ) -> None:
        super().__init__(message)
        self.error_code = "SCHEMA-071"


class NoChangeError(UnprocessableEntityError):
    """A draft equals its base, so there is nothing to publish (SCHEMA-072, 422)."""

    def __init__(self, message: str = "The draft has no change from its base") -> None:
        super().__init__(message)
        self.error_code = "SCHEMA-072"


class BlockAcceptsNoNewVersionsError(ConflictError):
    """A new major was drafted on a block that is not ``active`` (SCHEMA-064, 409).

    ``contracts/schema/lifecycle.json`` gives the block lineage its own status,
    and ``deprecated`` and ``archived`` both carry ``acceptsNewVersions: false``:
    deprecating a block says the whole concept is going away, so a fresh major
    on it would be a new contract line for a retired idea. The create route used
    to read only the per-major lifecycle and never looked at the block's, so the
    governance signal was recorded and then ignored.
    """

    def __init__(self, message: str = "Block accepts no new versions") -> None:
        super().__init__(message)
        self.error_code = "SCHEMA-064"


class PathTypeChangedError(UnprocessableEntityError):
    """A new major changes the type of a path an earlier major published (SCHEMA-065, 422).

    A path's type never changes within a tenant: a search mapping only grows, so a field
    published as ``string`` can never be re-mapped as ``integer`` in the same index. A
    different type is a different field with a different name, which is what the message
    tells the author.
    """

    def __init__(self, message: str = "A published path cannot change type") -> None:
        super().__init__(message)
        self.error_code = "SCHEMA-065"


class FieldBudgetExceededError(UnprocessableEntityError):
    """A publish would take the tenant past its content-index field budget (SCHEMA-067, 422).

    Each tenant has one physical index per family capped at 12,000 mapped fields, less the
    baseline and system reserves. Refused at publish so the major never becomes active with
    paths the index would refuse to map.
    """

    def __init__(self, message: str = "Publishing would exceed the tenant's field budget") -> None:
        super().__init__(message)
        self.error_code = "SCHEMA-067"


class CatalogTooLargeError(UnprocessableEntityError):
    """A catalog list read hit ``MAX_TENANT_CATALOG_SIZE`` (SCHEMA-066, 422).

    The list routes read a whole record type, filter and sort it in memory, and then slice a
    page. A read that stopped at a ceiling and answered anyway would return a prefix with
    ``hasMore: false``, which is the silent truncation this code replaces. 422 rather than
    500: the request is well-formed and the service is healthy; this tenant's catalog is
    larger than the listing supports, and a narrower request will not help because the
    filters run after the read.
    """

    def __init__(self, message: str = "Catalog is too large to list") -> None:
        super().__init__(message)
        self.error_code = "SCHEMA-066"


class UnmappableBlockError(UnprocessableEntityError):
    """A major cannot be published because no search mapping can be generated (SCHEMA-068, 422).

    The mapping is generated BEFORE the major becomes ``active``. Generating it afterwards
    meant an unknown type or an array without ``items`` was logged and the major published
    anyway: active, pinnable, and never queryable.
    """

    def __init__(self, message: str = "Block major cannot be mapped for search") -> None:
        super().__init__(message)
        self.error_code = "SCHEMA-068"


class OntologyNamespaceFormatError(UnprocessableEntityError):
    """An entity or relationship block's namespace is not ``{scope}.{kebab-name}`` (SCHEMA-069, 422).

    The Entity Service keys its type catalogs by the namespace minus its family qualifier,
    so the namespace must carry exactly that qualifier and one kebab-case name. SCHEMA-064
    (the spec's first choice) was already taken by ``BlockAcceptsNoNewVersionsError``; 065
    and 067 are reserved, and 066 and 068 are taken, so this is the next free code.
    """

    def __init__(self, message: str = "Ontology namespace is malformed") -> None:
        super().__init__(message)
        self.error_code = "SCHEMA-069"
        self.field = "namespace"


class NotDeletableError(ConflictError):
    """The record was published or is pinned, so it cannot be deleted (SCHEMA-075, 409).

    Only what was never published can be deleted: a block with no published version, and a
    field no published version references. Everything else is retired with deprecate and
    archive, because instances validated against it must stay explainable.
    """

    def __init__(
        self, message: str = "This record has been published and cannot be deleted"
    ) -> None:
        super().__init__(message)
        self.error_code = "SCHEMA-075"


class SourceTagError(UnprocessableEntityError):
    """A field's ``source_tag`` is malformed, or sits on a block that is not per-file (SCHEMA-076, 422).

    The tag is ``<standard>:<path>``: it names the raw tag that fills a named field on a
    per-file block, so it is only meaningful on a ``representation``-scope block.
    """

    def __init__(self, message: str = "The source tag is not valid") -> None:
        super().__init__(message)
        self.error_code = "SCHEMA-076"
        self.field = "fields"


class IndexingFieldUnknownError(UnprocessableEntityError):
    """An ``indexing`` entry names a field the block's live version does not have (SCHEMA-077, 422).

    Index flags are set per field NAME and only for a field of the live version: a flag on a
    name nothing declares would map a path no document can fill.
    """

    def __init__(self, message: str = "The indexing setting names an unknown field") -> None:
        super().__init__(message)
        self.error_code = "SCHEMA-077"
        self.field = "indexing"


class IndexingNotAllowedError(UnprocessableEntityError):
    """A flag asks for an index capability the field's type or index level cannot give
    (SCHEMA-078, 422).

    A field's type and its index level are the ceiling: a number is never free-text searchable and
    a loose or structural field has no typed path to filter or sort on.
    """

    def __init__(self, message: str = "The field's type does not allow this index flag") -> None:
        super().__init__(message)
        self.error_code = "SCHEMA-078"
        self.field = "indexing"


class IndexingTurnOffRefusedError(UnprocessableEntityError):
    """A flag that is on was set to off in place (SCHEMA-079, 422).

    A mapping only grows, so a path that is indexed stays indexed. To stop indexing a field, a new
    major leaves it out or names a new field.
    """

    def __init__(self, message: str = "An index flag cannot be turned off in place") -> None:
        super().__init__(message)
        self.error_code = "SCHEMA-079"
        self.field = "indexing"


class LooseBlobOnClosedBlockError(UnprocessableEntityError):
    """The loose-blob switch was turned on for a block that is not open (SCHEMA-080, 422).

    A closed block holds no loose keys, so the switch would index nothing. It is refused rather
    than ignored, so a stored switch always means what it says.
    """

    def __init__(
        self, message: str = "The loose-blob switch needs an open block with a live version"
    ) -> None:
        super().__init__(message)
        self.error_code = "SCHEMA-080"
        self.field = "looseBlobIndex"


class DisplayFieldUnknownError(UnprocessableEntityError):
    """A display list names a field the block does not have (SCHEMA-081, 422).

    ``fieldDisplay`` is display only, so a name that matches nothing would sit there doing
    nothing. It is refused, naming the names.
    """

    def __init__(
        self, message: str = "The display list names a field the block does not have"
    ) -> None:
        super().__init__(message)
        self.error_code = "SCHEMA-081"
        self.field = "presentation.fieldDisplay"


class FieldJobConflictError(UnprocessableEntityError):
    """A display list gives one job to two fields (SCHEMA-082, 422).

    A job is what a field is FOR on a screen, so a block holds each on one field.
    """

    def __init__(self, message: str = "A job is held by two fields of the block") -> None:
        super().__init__(message)
        self.error_code = "SCHEMA-082"
        self.field = "presentation.fieldDisplay"


class FieldJobTypeError(UnprocessableEntityError):
    """A display list gives a job to a field whose type the job does not accept (SCHEMA-083, 422)."""

    def __init__(self, message: str = "The job does not accept the type of this field") -> None:
        super().__init__(message)
        self.error_code = "SCHEMA-083"
        self.field = "presentation.fieldDisplay"


class FieldUnitInvalidError(UnprocessableEntityError):
    """A field's unit is outside the closed set or sits on a type that takes none (SCHEMA-084, 422)."""

    def __init__(self, message: str = "The unit is not valid for this field") -> None:
        super().__init__(message)
        self.error_code = "SCHEMA-084"
        self.field = "unit"
