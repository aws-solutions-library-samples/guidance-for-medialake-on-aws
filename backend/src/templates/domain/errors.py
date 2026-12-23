"""Templates domain errors — pure Python (no AWS imports).

Each error subclasses a shared ``MediaLakeError`` family member so the API's
``register_exception_handlers`` maps it to the standard ``{error, meta}``
envelope, and stamps its stable machine-readable ``error_code`` from the
``TEMPLATE-NNN`` catalog.

**Code allocation.** ``TEMPLATE-001``..``TEMPLATE-020`` is the closed catalog the
service originally registered. Net-new *operations* get new registered codes rather
than reusing an existing one — a reused code means a client cannot tell two
different refusals apart, and a code's documented meaning silently gains a second
one. The allocation, so the next story extends rather than collides:

===============  ===========================================================
``001``..``010``  catalog / authoring / publish (foundation) — defined below
``011``           region / capability / required-service gate
``012``           min-platform-version gate
``013``           required variable unresolved at import
``014``           required integration binding unresolved
``015``           invalid binding declaration (publish)
``016``           partial-package import requested
``017``           destination refused a create mid-import (**never** an HTTP
                  status; recorded per resource on the job)
``018``, ``019``  internal template name conflict / immutable version
``020``           concurrent import limit exceeded
``021``           import job not found
``022``           concurrent action already in progress
``023``           action not available in the job's current state
``024``           ambiguous create needs reconciliation
``025``           importing this entry is administratively disabled
``026``           the park has ended — a resume arrived against a job whose
                  callback is dead, or whose park deadline passed
``027``           a resource was not attempted because a declared dependency
                  failed (**never** an HTTP status; recorded per resource on
                  the job). Allocated rather than folded into ``004`` because
                  "your manifest is wrong" and "the thing this depends on
                  failed" have different remedies and only one of them is the
                  author's problem.
``028``           retired: a different version already running is now an upgrade
                  or a blocked install (shared installations)
``029``           a release drops or renames a ``resource_logical_id`` present in
                  the prior release without declaring it (publish) — the update
                  planner's join key
``030``           a published artifact does not hash to the checksum recorded on
                  its release (**never** an HTTP status; recorded per resource on
                  the job). The two immutable stores disagree, so what the release
                  contains cannot be established — distinct from ``017`` because no
                  destination was involved and no author can fix it
``031``           a listing cursor replayed under a different sort/order than
                  it was minted with — a resume position is only meaningful
                  under the ordering that produced it
``032``           retired: collision renaming was removed with shared installations
``033``           the install's resolution has blockers: a shared resource cannot
                  satisfy every consumer's declared range, or is busy, platform
                  managed, or held by an unmanaged resource (shared installations)
``034``           a shared resource is leased by another job (shared installations)
``035``           a non-major release breaks its predecessor's public contract
                  (publish, shared installations)
``036``           reserved: shared variable conflict (shared installations)
``037``+          **unallocated.**
===============  ===========================================================
"""

from __future__ import annotations

from shared_utilities.exceptions import (
    ConflictError,
    ForbiddenError,
    NotFoundError,
    RateLimitedError,
    UnprocessableEntityError,
    ValidationError,
)


class TemplateNotFoundError(NotFoundError):
    """TEMPLATE-001 — package / standalone resource / internal template not found."""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.error_code = "TEMPLATE-001"


class ReleaseNotFoundError(NotFoundError):
    """TEMPLATE-002 — release / version not found."""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.error_code = "TEMPLATE-002"


class TemplatePermissionError(ForbiddenError):
    """TEMPLATE-003 — caller lacks the required permission."""

    def __init__(self, message: str = "Insufficient permissions") -> None:
        super().__init__(message)
        self.error_code = "TEMPLATE-003"


class InvalidManifestError(ValidationError):
    """TEMPLATE-004 — manifest syntax / schema invalid (publish) or invalid version text."""

    def __init__(self, message: str, field: str | None = None) -> None:
        super().__init__(message, field=field)
        self.error_code = "TEMPLATE-004"


class DuplicateLogicalIdError(ConflictError):
    """TEMPLATE-005 — duplicate ``resource_logical_id`` within a package (publish)."""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.error_code = "TEMPLATE-005"


class CircularDependencyError(UnprocessableEntityError):
    """TEMPLATE-006 — circular dependency edge detected (publish)."""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.error_code = "TEMPLATE-006"


class UnresolvableRangeError(UnprocessableEntityError):
    """TEMPLATE-007 — unresolvable SemVer range (publish / import)."""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.error_code = "TEMPLATE-007"


class MissingReferencedResourceError(ConflictError):
    """TEMPLATE-008 — referenced standalone resource missing (publish)."""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.error_code = "TEMPLATE-008"


class SnapshotKindMismatchError(ValidationError):
    """TEMPLATE-009 — snapshot content does not match declared kind / version (publish)."""

    def __init__(self, message: str, field: str | None = None) -> None:
        super().__init__(message, field=field)
        self.error_code = "TEMPLATE-009"


class ImmutableArtifactError(ConflictError):
    """TEMPLATE-010 — attempt to modify an immutable artifact / release."""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.error_code = "TEMPLATE-010"


class InvalidBindingDeclarationError(ValidationError):
    """TEMPLATE-015 — invalid integration binding requirement declaration (publish)."""

    def __init__(self, message: str, field: str | None = None) -> None:
        super().__init__(message, field=field)
        self.error_code = "TEMPLATE-015"


class TemplateNameConflictError(ConflictError):
    """TEMPLATE-018 — internal template name already exists in tenant / domain scope."""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.error_code = "TEMPLATE-018"


class ImmutableVersionError(ConflictError):
    """TEMPLATE-019 — published internal version is immutable."""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.error_code = "TEMPLATE-019"


class LogicalIdStabilityError(UnprocessableEntityError):
    """TEMPLATE-029 — a release changes the update planner's join key (publish).

    ``resource_logical_id`` is how the update planner decides that a tenant's live
    resource and a resource in a newer release are **the same thing**. Nothing else
    can: the runtime id is minted by the destination, the standalone resource id and
    version both legitimately change across releases, and the display name is a
    tenant-substituted variable. The logical id is the only stable identity, and it
    is stable only because publish makes it so.

    So a release that drops a logical id the prior release had, or renames one
    without saying so, is refused. Not because the manifest is malformed — it reads
    perfectly — but because the planner would then see a removal plus an addition,
    leave the tenant's live resource orphaned and unmaintained, and create a second
    copy beside it. That is silent, it is per-tenant, and it is unrecoverable
    without hand work.

    A 422 rather than a 409: the manifest is well-formed and the conflict is not
    with a concurrent writer, it is that the content asks for something whose
    consequences the platform will not accept. The remedy is always an author
    edit — declare ``renamed_from`` on the resource that inherited the id, or list
    the id in ``spec.removed_resources`` with a reason — which is what makes this
    an unprocessable entity rather than a state conflict.
    """

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.error_code = "TEMPLATE-029"


# ---------------------------------------------------------------------------
# Import engine
# ---------------------------------------------------------------------------


class ConcurrencyLimitError(RateLimitedError):
    """TEMPLATE-020 — tenant is at its concurrent-import cap (429).

    A 429 rather than a 409 because the condition is transient and the remedy is to
    wait or cancel — the concurrency rule is explicit that the eleventh import is *rejected*, not
    queued, so the client is the thing that retries.
    """

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.error_code = "TEMPLATE-020"


class EnvironmentGateError(ConflictError):
    """TEMPLATE-011 — region, capability or required-service gate not satisfied (409).

    A 409 rather than a 422: the request is well-formed and the entry exists — the
    *deployment* is the thing that does not match, and that is a state conflict rather
    than a bad payload. The message names the gate and its specifics, because
    "ineligible" alone leaves a user with nothing to act on.
    """

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.error_code = "TEMPLATE-011"


class PlatformVersionError(UnprocessableEntityError):
    """TEMPLATE-012 — the entry needs a newer platform than this deployment (422).

    Separate from ``TEMPLATE-011`` deliberately: "update the platform" and "this
    region/capability is unavailable" are different remedies, and a client that cannot
    tell them apart cannot tell the user what to do.
    """

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.error_code = "TEMPLATE-012"


class ImportDisabledError(ConflictError):
    """TEMPLATE-025 — importing this entry is administratively disabled (409).

    Distinct from an environment gate because the remedy is entirely different: no
    amount of changing the deployment helps, and the user needs to know to ask an
    administrator rather than an infrastructure owner.
    """

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.error_code = "TEMPLATE-025"


class UnresolvedVariableError(UnprocessableEntityError):
    """TEMPLATE-013 — a required variable has no value at import time (422).

    Raised by substitution when a body references a variable nothing resolved. It is
    a *plan-time* failure by design: an unresolved ``${...}`` token must never reach
    a destination, because what it would mean there is undefined.
    """

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.error_code = "TEMPLATE-013"


class UnresolvedBindingError(UnprocessableEntityError):
    """TEMPLATE-014 — a required integration binding is unresolved (422)."""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.error_code = "TEMPLATE-014"


class PartialImportError(ConflictError):
    """TEMPLATE-016 — a package-referenced resource was imported directly (409).

    Packages declare ``whole-package-only``: a resource meant to be usable alone is
    also published standalone, so a direct request for a package member is a
    request for something the catalog deliberately does not offer.
    """

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.error_code = "TEMPLATE-016"


class ResourceCreationError(UnprocessableEntityError):
    """TEMPLATE-017 — a destination refused to create a resource mid-import.

    **Never a synchronous HTTP status.** It is recorded per resource on the job item
    and surfaces as ``partial_failed`` / ``failed``. The class exists so the code has
    one definition; raising it out of a route would contradict the per-resource status rule.
    """

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.error_code = "TEMPLATE-017"


class DependencyNotCreatedError(UnprocessableEntityError):
    """TEMPLATE-027 — a resource was not attempted because a dependency did not land.

    **Never a synchronous HTTP status**, like ``TEMPLATE-017``: recorded per resource on
    the job item, where a user reads it.

    Exists to stop this being reported as ``TEMPLATE-004``. A resource that references a
    sibling has no runtime id to substitute when that sibling fails, and the create is
    correctly refused — but the two reasons a reference can be unresolvable are not the
    same fact and do not have the same remedy:

    * the manifest never declared the dependency, or names a logical id that does not
      exist → ``TEMPLATE-004``, the package is wrong and the author must fix it;
    * the dependency **was** declared, was ordered first, and *failed* → this code. The
      package is correct. Nothing about the manifest needs changing, and the remedy is to
      clear whatever failed the dependency and retry.

    This is how a correct package can look malformed: a
    ``sports-review-suite`` re-import failed its prompt on a tenant-unique name
    collision, and the pipeline that consumes the prompt was then recorded as
    ``TEMPLATE-004 · Declare a `depends_on`/`references` dependency on each so it is
    created first``. The frozen plan for that very job held
    ``pipeline.review.main dependsOn ['prompt.review.system', 'schema.review.output']``
    at level 2 against the prompt's level 1 — the dependency was declared and the
    ordering was honoured. The message sent the reader to correct a manifest with no
    fault in it.
    """

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.error_code = "TEMPLATE-027"


class ArtifactIntegrityError(UnprocessableEntityError):
    """TEMPLATE-030 — a published artifact does not match its release's checksum.

    **Never a synchronous HTTP status**, like ``TEMPLATE-017`` and ``TEMPLATE-027``:
    recorded per resource on the job item.

    Allocated rather than folded into ``TEMPLATE-017`` because the two say opposite
    things about where the fault is. ``017`` means a destination looked at a payload
    and refused it — the content or the tenant's state is wrong, and there is
    something a person can change. This means the artifact store and the catalog row
    **disagree about what a published release contains**, so nothing was sent
    anywhere and no author edit can help. The remedy is an operator's: establish
    which store is wrong.

    It matters most to the update planner. A reconstructed base is the reference
    point for every field verdict in a three-way reconcile, so an unverified base
    does not fail visibly — it produces confident wrong answers, marking the author's
    changes as tenant drift and the tenant's as converged. That is why the planner
    marks such a resource ``REFUSED`` and never merges it,
    and why the verification is not optional.
    """

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.error_code = "TEMPLATE-030"


class JobNotFoundError(NotFoundError):
    """TEMPLATE-021 — import job not found (404).

    Distinct from ``TEMPLATE-001``: that code means a *catalog entry* is absent, and
    collapsing the two would make "the thing you imported no longer exists" and "the
    record of your import no longer exists" the same message.
    """

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.error_code = "TEMPLATE-021"


class ActionUnavailableError(ConflictError):
    """TEMPLATE-023 — the action is not available in the job's current state (409).

    Covers cancel-on-terminal, retry-on-non-retryable and rollback-on-ineligible with
    one code because they are one fact to a caller: *the server did not offer this*.
    The message carries the state and the action list, which is what distinguishes them
    — three codes would let a client branch on a difference it cannot act on.
    """

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.error_code = "TEMPLATE-023"


class ParkExpiredError(ConflictError):
    """TEMPLATE-026 — the park has ended (409).

    A **distinct** code from ``TEMPLATE-023`` even though both are 409s, because the two
    have different remedies and that is the only thing an error code is for. "The action
    is not available" invites the caller to look at ``availableActions`` and pick another
    one; "the park has ended" means the job is beyond help and the answer is a new
    import. Collapsing them would send a user round a loop that cannot terminate.

    Also a client error rather than a 500: a callback whose execution has timed out or
    been stopped is a normal outcome of a park that waited too long, not a fault.
    """

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.error_code = "TEMPLATE-026"


class JobStateConflictError(ConflictError):
    """TEMPLATE-022 — another action already holds or already changed this job (409).

    Raised when a transition's conditional write fails on either half of its
    guard — the expected prior state or the item ``version``. Both halves mean the
    same thing to a caller (someone else got there first), which is why the action lock's
    concurrent-action code covers the lock rejection and the lost update alike.
    """

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.error_code = "TEMPLATE-022"


class CursorContractError(UnprocessableEntityError):
    """TEMPLATE-031 — a listing cursor does not match the request that replays it (422).

    A catalog cursor is the resume position of a specific ordering: it records the
    sort axis and direction it was minted under. Replayed under a different
    sort/order — or in a shape this service never minted — the position means
    nothing, and resuming from it would silently serve a wrong page. The same
    closed-contract stance ``CatalogQuery`` takes for unknown facet axes, applied
    to pagination: refuse loudly rather than answer wrongly. The remedy is to
    restart the listing without the cursor.
    """

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.error_code = "TEMPLATE-031"


class InstallBlockedError(ConflictError):
    """TEMPLATE-033 — the install's resolution has blockers, so nothing may be created (409).

    Raised when a plan whose resolution is not executable is submitted. Every blocker is
    already in the preview with its remedy ("upgrade package X to 1.3.0"); refusing the
    whole entry rather than creating the unblocked part is the point, because a package
    whose schema could not be installed leaves its pipelines half-imported.
    """

    def __init__(self, message: str, blockers: list[dict] | None = None) -> None:
        super().__init__(message)
        self.error_code = "TEMPLATE-033"
        self.blockers = list(blockers or [])


class ModelRequirementBlockedError(ConflictError):
    """TEMPLATE-036 — the import needs a self-hosted model it cannot install (409).

    Refused before a job exists, like ``TEMPLATE-033``: a pipeline whose model cannot be
    installed would be created and then fail on every run. Each blocker names the model,
    the ranges asked for and the resources that asked.
    """

    def __init__(self, message: str, blockers: list[dict] | None = None) -> None:
        super().__init__(message)
        self.error_code = "TEMPLATE-036"
        self.blockers = list(blockers or [])


class NonMajorBreakingChangeError(UnprocessableEntityError):
    """TEMPLATE-035 — a non-major release breaks its predecessor's public contract (publish).

    A consumer's declared range is its compatibility promise, and shared resources are
    upgraded within it. A breaking change published as a minor or patch would be applied
    to every installed package that accepted the range, so publish refuses it while the
    author is still present.
    """

    def __init__(self, message: str, changes: list[dict] | None = None) -> None:
        super().__init__(message)
        self.error_code = "TEMPLATE-035"
        self.changes = list(changes or [])


class ResourceBusyError(ConflictError):
    """TEMPLATE-034 — another job holds the lease on a shared resource this one must change (409).

    A create or an upgrade of a shared resource is single-writer: the job takes a lease on
    the resource record when its plan is frozen and releases it when the resource lands
    or the job ends. A second job that would write the same resource is refused at
    submission rather than racing the first.
    """

    def __init__(self, message: str, resource_key: str = "") -> None:
        super().__init__(message)
        self.error_code = "TEMPLATE-034"
        self.resource_key = resource_key
