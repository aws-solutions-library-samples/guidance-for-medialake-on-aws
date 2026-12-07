"""Permissions domain services — orchestration layer.

Contains use cases for permission set lifecycle management.
Pure orchestration — delegates to infra repositories for DynamoDB operations.
"""

from collections.abc import Callable, Iterable
from datetime import UTC, datetime, timedelta
from typing import Any

from aws_lambda_powertools import Logger
from domain.events import (
    PermissionSetCreated,
    PermissionSetDeleted,
    PermissionSetUpdated,
    PrincipalPermissionSetAssigned,
    PrincipalPermissionSetUnassigned,
    TeamPermissionSetAssigned,
    TeamPermissionSetUnassigned,
)
from domain.models import PermissionSet, PermissionSetStatus, PrincipalType
from domain.validation import (
    validate_permissions_dict,
    validate_permit_only,
)

from shared_utilities import new_id
from shared_utilities.events import publish_event
from shared_utilities.exceptions import ForbiddenError, NotFoundError, ValidationError
from shared_utilities.metadata_grants import (
    MAX_METADATA_GRANTS,
    MAX_NAMESPACES_PER_GRANT,
    MAX_UNIQUE_NAMESPACES,
    NAMESPACE_WILDCARD,
    MetadataGrant,
    is_prefix_entry,
    namespace_under_prefix,
    prefix_of,
    validate_metadata_grants,
)
from shared_utilities.permissions import parse_permission, permission_granted
from shared_utilities.pipeline_grants import PipelineGrant, validate_pipeline_grants
from shared_utilities.tenant_admins import TENANT_WILDCARD, Change

logger = Logger(child=True)

# Soft-delete retention period
_ARCHIVE_RETENTION_DAYS = 90

# The dedicated, delegable capability required to MUTATE ``metadata_grants`` on
# any permission set. Held by ``tenant-administrators`` (via its
# ``*:*`` action wildcard) by default and itself grantable to other roles, so a
# tenant admin can delegate metadata-grants administration. Bare
# ``permissions:update`` is NEVER sufficient — this action is checked separately
# whenever a create/update payload touches ``metadata_grants``.
_MANAGE_METADATA_GRANTS_CAPABILITY = "permissions:manage_metadata_grants"


# ---------------------------------------------------------------------------
# Namespace-existence lookup.
#
# A non-wildcard namespace on a metadata grant is validated against the schema
# table's ``NAMESPACE#`` records at permission-set write time. This used to be a
# permissive stub that accepted every name and logged a warning, which meant a
# grant could name a namespace that does not exist — and would silently start
# matching if someone later created one with that name.
#
# The port stays injectable so tests can drive both outcomes without DynamoDB,
# but the DEFAULT now really reads the schema table:
#     PK = TENANT#{tenant_id},  SK = NAMESPACE#{namespace}
# keyed exactly as ``schema.infra.repositories`` writes it.
#
# Fails CLOSED on an infrastructure fault. An unreachable schema table means the
# name cannot be shown to exist, and accepting it on that basis is how an
# unvalidated grant gets persisted permanently — a write-time check that degrades
# to "allow" under load is not a check. A misconfigured table name is likewise a
# deny, not a pass.
#
# Signature: ``(tenant_id, namespace) -> bool`` (True iff the namespace exists).
# ---------------------------------------------------------------------------

NamespaceLookup = Callable[[str, str], bool]
#: Batched port: ``(tenant_id, {names}) -> {names that exist}``. Production
#: injects ``infra.namespace_lookup.existing_namespaces``; the domain layer
#: never touches DynamoDB itself. Absent = every exact name is treated
#: as missing, i.e. the grant is refused (fail closed).
ExistingNamespaces = Callable[[str, set[str]], set[str]]


# The platform-plane capability required to modify (update/archive/restore) a
# system or platform permission set. A tenant ``*:*``
# wildcard does NOT satisfy it — the platform carve-out lives in
# ``permission_granted`` (a global ``*`` never grants a ``platform``-namespaced
# requirement), so system/platform sets are immutable to tenants yet mutable to
# a platform-authority holder (e.g. the seeded ``platform.*:*`` grant). Registry
# entry added to both byte-identical copies (``platform.permissions`` resource);
# additive, no ``SCHEMA_VERSION`` bump.
_SYSTEM_SET_MODIFY_CAPABILITY = "platform.permissions:manage"


def _is_platform_scope(capability: str) -> bool:
    """Return True iff a capability key targets the ``platform`` namespace.

    Parses the capability with the shared ``parse_permission`` (no hand-splitting
    on ``:``) and checks whether its resource is exactly ``platform`` or a
    ``platform.*`` sub-resource. A malformed key (no colon) is treated as
    non-platform — the author gate already rejects such keys, and this guard
    fails safe by not mistaking garbage for a platform grant.
    """
    try:
        resource, _action = parse_permission(capability)
    except ValueError:
        return False
    return resource == "platform" or resource.startswith("platform.")


class PermissionsService:
    """Orchestrates permission set operations."""

    def __init__(
        self,
        repository: Any,
        namespace_lookup: NamespaceLookup | None = None,
        namespace_list: Callable[[str], Iterable[str]] | None = None,
        existing_namespaces: ExistingNamespaces | None = None,
        admins: Any = None,
    ) -> None:
        self.repository = repository
        # Shared tenant-admin directory (shared_utilities.tenant_admins). When
        # given, an unassign, archive or edit that would leave the tenant
        # without an active holder of *:* is refused (the last-admin rule).
        self.admins = admins
        # A custom single-name port remains convenient for domain tests. Production
        # injects ``existing_namespaces`` (infra.namespace_lookup) so repeated names
        # are deduplicated and DynamoDB reads are batched rather than one network
        # round-trip per list entry.
        self._namespace_lookup = namespace_lookup
        self._existing_namespaces = existing_namespaces
        # Prefix grants need a DIFFERENT question answered: "does anything
        # under this prefix exist". That has no key to fetch, so it cannot ride the
        # batched keyed lookup and needs its own seam. Absent = no prefix grant can be
        # validated, and the grant is refused — the same fail-closed posture
        # the batched lookup already takes when the table is unconfigured.
        self._namespace_list = namespace_list

    def create_permission_set(
        self,
        tenant_id: str,
        name: str,
        description: str,
        permissions: dict[str, bool],
        user_id: str,
        pipeline_grants: list[dict[str, Any]] | None = None,
        metadata_grants: list[dict[str, Any]] | None = None,
        actor_scopes: list[str] | None = None,
    ) -> PermissionSet:
        """Create a new permission set with validation.

        If the create carries ``metadata_grants``, the actor must hold the
        dedicated ``permissions:manage_metadata_grants`` action —
        bare ``permissions:update``/create authority is not sufficient. Grants
        are validated (vocabulary + non-wildcard namespaces against existing
        NAMESPACE records via the injectable seam).
        """
        validate_permissions_dict(permissions)
        self._reject_deny_entries(permissions)
        grants = self._validate_pipeline_grants(pipeline_grants)

        touches_metadata_grants = bool(metadata_grants)
        if touches_metadata_grants:
            self._enforce_metadata_grants_guard(actor_scopes or [])
        meta_grants = self._validate_metadata_grants(tenant_id, metadata_grants)

        existing = self.repository.get_permission_set_by_name(tenant_id, name)
        if existing and existing.status == PermissionSetStatus.ACTIVE:
            raise ValidationError(f"Permission set with name {name!r} already exists", field="name")

        now = datetime.now(UTC).isoformat()
        ps = PermissionSet(
            permission_set_id=new_id(),
            tenant_id=tenant_id,
            name=name,
            description=description,
            permissions=permissions,
            pipeline_grants=grants,
            metadata_grants=meta_grants,
            version=1,
            created_by=user_id,
            updated_by=user_id,
            created_at=now,
            updated_at=now,
        )

        self.repository.create_permission_set(ps)
        self._publish_event(
            PermissionSetCreated(
                tenant_id=tenant_id,
                permission_set_id=ps.permission_set_id,
                name=ps.name,
                metadata_grants_mutated=touches_metadata_grants,
            )
        )
        return ps

    def get_permission_set(self, tenant_id: str, ps_id: str) -> PermissionSet:
        """Get a permission set or raise NotFoundError."""
        ps = self.repository.get_permission_set(tenant_id, ps_id)
        if not ps:
            raise NotFoundError(f"Permission set '{ps_id}' not found")
        return ps

    def update_permission_set(
        self,
        tenant_id: str,
        ps_id: str,
        name: str | None,
        description: str | None,
        permissions: dict[str, bool] | None,
        user_id: str,
        actor_scopes: list[str] | None = None,
        pipeline_grants: list[dict[str, Any]] | None = None,
        metadata_grants: list[dict[str, Any]] | None = None,
    ) -> PermissionSet:
        """Update a permission set with validation.

        System/platform sets are immutable *to tenants* but mutable *to
        platform*: if the target is a system/platform set the
        actor must hold platform authority (``actor_scopes``), else
        ``ForbiddenError`` (``403``). See ``_enforce_system_set_modify_guard``.

        **Escalation guard:** if the payload touches
        ``metadata_grants`` (``metadata_grants is not None``), the actor must
        hold the dedicated ``permissions:manage_metadata_grants`` action — bare
        ``permissions:update`` is never sufficient. The same actor may still
        update every other field (name/description/permissions/pipeline_grants)
        without that action; the guard fires ONLY when the mutation touches
        ``metadata_grants``.
        """
        ps = self.get_permission_set(tenant_id, ps_id)

        self._enforce_system_set_modify_guard(ps, actor_scopes or [])

        touches_metadata_grants = metadata_grants is not None
        if touches_metadata_grants:
            self._enforce_metadata_grants_guard(actor_scopes or [])

        if permissions is not None:
            validate_permissions_dict(permissions)
            self._reject_deny_entries(permissions)
            if (
                ps.permissions.get(TENANT_WILDCARD) is True
                and permissions.get(TENANT_WILDCARD) is not True
            ):
                self._guard_last_admin(tenant_id, Change(permission_set=ps_id))
            ps.permissions = permissions
        if pipeline_grants is not None:
            ps.pipeline_grants = self._validate_pipeline_grants(pipeline_grants)
        if metadata_grants is not None:
            ps.metadata_grants = self._validate_metadata_grants(tenant_id, metadata_grants)
        if name is not None and name != ps.name:
            # Same invariant create enforces: two ACTIVE sets in a tenant
            # must not share a name, or lookups by name resolve either one.
            clash = self.repository.get_permission_set_by_name(
                tenant_id, name, exclude_id=ps.permission_set_id
            )
            if clash and clash.status == PermissionSetStatus.ACTIVE:
                raise ValidationError(
                    f"Permission set with name {name!r} already exists", field="name"
                )
            ps.name = name
        if description is not None:
            ps.description = description

        ps.updated_by = user_id
        ps.updated_at = datetime.now(UTC).isoformat()

        self.repository.update_permission_set(ps)
        self._publish_event(
            PermissionSetUpdated(
                tenant_id=tenant_id,
                permission_set_id=ps.permission_set_id,
                name=ps.name,
                metadata_grants_mutated=touches_metadata_grants,
            )
        )
        return ps

    def archive_permission_set(
        self,
        tenant_id: str,
        ps_id: str,
        user_id: str,
        actor_scopes: list[str] | None = None,
    ) -> None:
        """Soft-delete (archive) a permission set.

        Platform-authority guard applies to system/platform sets (AC #2) — a
        tenant actor cannot archive one; a platform-authority holder can.
        """
        ps = self.get_permission_set(tenant_id, ps_id)

        self._enforce_system_set_modify_guard(ps, actor_scopes or [])
        self._guard_last_admin(tenant_id, Change(permission_set=ps_id))

        now = datetime.now(UTC)
        purge_at = now + timedelta(days=_ARCHIVE_RETENTION_DAYS)

        self.repository.archive_permission_set(
            tenant_id,
            ps_id,
            archived_at=now.isoformat(),
            scheduled_purge_at=purge_at.isoformat(),
            updated_by=user_id,
            updated_at=now.isoformat(),
        )
        self._publish_event(
            PermissionSetDeleted(
                tenant_id=tenant_id,
                permission_set_id=ps_id,
            )
        )

    def restore_permission_set(
        self,
        tenant_id: str,
        ps_id: str,
        user_id: str,
        actor_scopes: list[str] | None = None,
    ) -> PermissionSet:
        """Restore an archived permission set.

        Restore previously had **no** system-set protection at
        all (an asymmetry / gap vs. update+archive). Apply the same
        platform-authority guard so restore of a system/platform set is
        protected symmetrically — a tenant actor cannot restore one; a
        platform-authority holder can.

        Returns the AUTHORITATIVE post-write permission set (re-read from the
        store), so callers report the real persisted ``version``/``status``/
        ``updated_at`` instead of synthesizing ``version = ps.version + 1`` from a
        pre-write snapshot (which drifts if the write path differs / on a
        concurrent update).
        """
        ps = self.get_permission_set(tenant_id, ps_id)

        self._enforce_system_set_modify_guard(ps, actor_scopes or [])

        now = datetime.now(UTC).isoformat()
        self.repository.restore_permission_set(tenant_id, ps_id, updated_by=user_id, updated_at=now)
        # Close the restore propagation gap. A restore is a
        # status archived→active mutation: the set's capabilities become live
        # again, so every principal holding it must re-resolve. Reuse the
        # existing ``PermissionSetUpdated`` detail-type (the worker already fans
        # out on it — and now to USER principals too); we
        # deliberately do NOT invent a ``PermissionSetRestored`` type because the
        # recompute is byte-identical to any other update. ``_publish_event`` is
        # fire-and-forget (a publish failure only warns, never breaks the
        # restore); the worker-side DLQ covers delivery/processing.
        self._publish_event(
            PermissionSetUpdated(
                tenant_id=tenant_id,
                permission_set_id=ps_id,
            )
        )

        # Read back the persisted record so the caller returns the authoritative
        # version/status rather than a synthesized value.
        return self.get_permission_set(tenant_id, ps_id)

    def assign_principal(
        self,
        tenant_id: str,
        ps_id: str,
        principal_type: PrincipalType,
        principal_id: str,
        user_id: str,
        assigner_scopes: list[str] | None = None,
    ) -> None:
        """Assign a permission set to a principal (user or team), guarded.

        Subject-type-agnostic core: both USER and TEAM
        assignment flow through here, so the platform self-escalation guard
        (AC #2) applies uniformly.

        Guard (closes the self-escalation hole): if the target
        set is **platform-granting** (any capability whose resource is
        ``platform`` or ``platform.*``), the *assigner* must already hold each
        such platform scope, checked through the shared ``permission_granted``
        matcher. A tenant ``*:*`` wildcard does **not** satisfy a ``platform.*``
        requirement (the platform carve-out lives in ``permission_granted`` — we do
        not re-implement or shortcut it). Any failure raises ``ForbiddenError``
        (``403``) naming the offending scope. An assigner can therefore never
        grant a platform scope they do not themselves hold — including the
        seeded ``platform-operators`` set, whose ``platform.*`` keys are
        caught by the generic detection (no id special-casing).

        Args:
            assigner_scopes: The assigner's own capability scopes
                (``ctx.permissions``), passed in from the route — the domain
                layer is AWS-free and never reads request context itself.
        """
        ps = self.get_permission_set(tenant_id, ps_id)

        self._enforce_platform_assignment_guard(ps, assigner_scopes or [])

        now = datetime.now(UTC).isoformat()
        principal_type_value = str(principal_type)

        self.repository.assign_principal_permission_set(
            tenant_id, principal_type_value, principal_id, ps_id, user_id, now
        )

        self._publish_event(
            PrincipalPermissionSetAssigned(
                tenant_id=tenant_id,
                principal_type=principal_type_value,
                principal_id=principal_id,
                permission_set_id=ps_id,
            )
        )
        # Also emit the team-specific event for TEAM assignments so existing
        # EventBridge rules and the permission propagation contract keep working.
        if principal_type == PrincipalType.TEAM:
            self._publish_event(
                TeamPermissionSetAssigned(
                    tenant_id=tenant_id,
                    permission_set_id=ps_id,
                    team_name=principal_id,
                )
            )

    def unassign_principal(
        self,
        tenant_id: str,
        ps_id: str,
        principal_type: PrincipalType,
        principal_id: str,
    ) -> None:
        """Unassign a permission set from a principal (user or team)."""
        principal_type_value = str(principal_type)
        self._guard_last_admin(
            tenant_id, Change(assignment=(principal_type_value, principal_id, ps_id))
        )
        self.repository.unassign_principal_permission_set(
            tenant_id, principal_type_value, principal_id, ps_id
        )
        self._publish_event(
            PrincipalPermissionSetUnassigned(
                tenant_id=tenant_id,
                principal_type=principal_type_value,
                principal_id=principal_id,
                permission_set_id=ps_id,
            )
        )
        if principal_type == PrincipalType.TEAM:
            self._publish_event(
                TeamPermissionSetUnassigned(
                    tenant_id=tenant_id,
                    permission_set_id=ps_id,
                    team_name=principal_id,
                )
            )

    def assign_team(
        self,
        tenant_id: str,
        ps_id: str,
        team_name: str,
        user_id: str,
        assigner_scopes: list[str] | None = None,
    ) -> None:
        """Assign a team to a permission set (delegates to the generalized path)."""
        self.assign_principal(
            tenant_id=tenant_id,
            ps_id=ps_id,
            principal_type=PrincipalType.TEAM,
            principal_id=team_name,
            user_id=user_id,
            assigner_scopes=assigner_scopes,
        )

    def unassign_team(
        self,
        tenant_id: str,
        ps_id: str,
        team_name: str,
    ) -> None:
        """Unassign a team from a permission set (delegates to the generalized path)."""
        self.unassign_principal(
            tenant_id=tenant_id,
            ps_id=ps_id,
            principal_type=PrincipalType.TEAM,
            principal_id=team_name,
        )

    def _guard_last_admin(self, tenant_id: str, change: Change) -> None:
        if self.admins is not None:
            self.admins.guard(tenant_id, change)

    @staticmethod
    def _enforce_platform_assignment_guard(ps: PermissionSet, assigner_scopes: list[str]) -> None:
        """Block assigning a platform-granting set unless the assigner holds it.

        Detects every ``platform`` / ``platform.*`` capability key in the set
        (via ``parse_permission`` — no hand-splitting on ``:``) and requires the
        assigner to satisfy each one through the shared ``permission_granted``
        matcher. Fail-closed: the first unsatisfied platform scope raises
        ``ForbiddenError`` (``403``). Non-platform sets pass through untouched.
        """
        platform_keys = [
            key for key in ps.permissions if ps.permissions[key] and _is_platform_scope(key)
        ]
        for key in platform_keys:
            if not permission_granted(assigner_scopes, key):
                raise ForbiddenError(
                    f"Assigning permission set {ps.permission_set_id!r} requires platform "
                    f"authority: you do not hold the platform scope {key!r} it grants. "
                    f"(Self-escalation to platform authority via assignment is blocked.)"
                )

    @staticmethod
    def _enforce_system_set_modify_guard(ps: PermissionSet, actor_scopes: list[str]) -> None:
        """Block modifying a system/platform set unless the actor holds platform authority.

        AC #2 (the security core) — replaces the old absolute
        ``check_system_set_protection`` block (which denied *everyone* with a
        ``400``). System/platform sets are immutable *to tenants* but mutable *to
        platform*:

        * A **non**-system/platform set passes through untouched (tenant admins
          with ``permissions:update`` keep editing their own custom sets).
        * A system/platform set (``ps.is_system_set``) requires the actor to
          hold ``platform.permissions:manage`` via the shared
          ``permission_granted`` matcher. A tenant ``*:*`` wildcard does **not**
          satisfy it (the platform carve-out lives in ``permission_granted`` — we
          reuse it verbatim, no ``if "*:*": return True`` shortcut). On failure
          raise ``ForbiddenError`` (``403``) naming the set — an
          authenticated-but-unauthorized request, not a malformed one.
        """
        if not ps.is_system_set:
            return
        if not permission_granted(actor_scopes, _SYSTEM_SET_MODIFY_CAPABILITY):
            raise ForbiddenError(
                f"Permission set {ps.permission_set_id!r} is a system/platform set and "
                f"can only be modified by a platform-authority holder "
                f"(requires {_SYSTEM_SET_MODIFY_CAPABILITY!r}). A tenant wildcard does not "
                f"grant platform authority (platform carve-out)."
            )

    @staticmethod
    def _reject_deny_entries(permissions: dict[str, bool]) -> None:
        """Run the permit-only author gate, surfacing a 400 ValidationError.

        Delegates to the pure-domain ``validate_permit_only`` rule (the single
        source of truth shared by create and update) and re-raises its
        ``ValueError`` as a ``ValidationError`` scoped to the ``permissions``
        field, so it maps to a ``400 VALIDATION_ERROR`` through
        ``register_exception_handlers`` — mirroring the duplicate-name pattern.
        """
        try:
            validate_permit_only(permissions)
        except ValueError as exc:
            raise ValidationError(str(exc), field="permissions") from exc

    @staticmethod
    def _enforce_metadata_grants_guard(actor_scopes: list[str]) -> None:
        """Block a ``metadata_grants`` mutation unless the actor holds the action.

        Escalation guard — mutating ``metadata_grants`` on ANY
        permission set requires the dedicated, delegable
        ``permissions:manage_metadata_grants`` action, checked through the shared
        ``permission_granted`` matcher. Bare ``permissions:update`` is never
        sufficient. Fail-closed: an actor without the action raises
        ``ForbiddenError`` (``403``). ``tenant-administrators`` satisfies it via
        its ``*:*`` action wildcard; the action is itself grantable so a tenant
        admin can delegate grant administration.
        """
        if not permission_granted(actor_scopes, _MANAGE_METADATA_GRANTS_CAPABILITY):
            raise ForbiddenError(
                f"Mutating metadata_grants requires the dedicated "
                f"{_MANAGE_METADATA_GRANTS_CAPABILITY!r} action. "
                f"A bare 'permissions:update' capability is not sufficient."
            )

    def _validate_metadata_grants(
        self,
        tenant_id: str,
        metadata_grants: list[dict[str, Any]] | None,
    ) -> list[MetadataGrant]:
        """Validate + hydrate author-supplied metadata grants.

        Delegates vocabulary/shape checks to the shared ``validate_metadata_grants``
        rule (the single matcher module scope owners also evaluate), then
        enforces that every **non-wildcard** namespace name exists (via the
        injectable ``_namespace_lookup`` seam). Re-raises any failure as a 400
        ``ValidationError`` scoped to the ``metadataGrants`` field — mirroring
        ``_validate_pipeline_grants``.
        """
        if not metadata_grants:
            return []
        if len(metadata_grants) > MAX_METADATA_GRANTS:
            raise ValidationError(
                f"metadataGrants may contain at most {MAX_METADATA_GRANTS} grants",
                field="metadataGrants",
            )
        try:
            grants = [MetadataGrant.model_validate(g) for g in metadata_grants]
            validate_metadata_grants(grants)
        except ValueError as exc:
            raise ValidationError(str(exc), field="metadataGrants") from exc

        first_index: dict[str, int] = {}
        for i, grant in enumerate(grants):
            if len(grant.namespaces) > MAX_NAMESPACES_PER_GRANT:
                raise ValidationError(
                    f"metadata_grants[{i}].namespaces may contain at most "
                    f"{MAX_NAMESPACES_PER_GRANT} entries",
                    field="metadataGrants",
                )
            for namespace in grant.namespaces:
                if namespace != NAMESPACE_WILDCARD:
                    first_index.setdefault(namespace, i)

        if len(first_index) > MAX_UNIQUE_NAMESPACES:
            raise ValidationError(
                f"metadataGrants may reference at most {MAX_UNIQUE_NAMESPACES} unique namespaces",
                field="metadataGrants",
            )

        # -------------------------------------------------------------------
        # Existence checking, split by entry kind
        # -------------------------------------------------------------------
        # The check's stated purpose is ANTI-PRE-AUTHORIZATION, and a prefix grant *is*
        # pre-authorization by design: `acme.editorial.*` is meant to cover namespaces
        # that do not exist yet. So the two features contradict each other for prefix
        # entries specifically, and applying the exact-name rule to a prefix would make
        # prefix grants useless — every one would be refused.
        #
        # The rule chosen: exact entries keep exact existence checking; a prefix entry
        # requires **at least one existing namespace under the prefix**. That retains
        # what the check actually buys — a typo like `acme.editrial.*` matches nothing
        # and is rejected — while permitting the forward coverage prefix matching exists
        # for. It narrows pre-authorization from "any namespace anyone ever creates" to
        # "a subtree this tenant demonstrably already uses".
        #
        # REJECTED: dropping the check for prefix entries. `acme.payroll` could then be
        # pre-authorized before it exists, so whoever later creates that namespace
        # silently inherits a grant nobody reviewed.
        exact_entries = {ns for ns in first_index if not is_prefix_entry(ns)}
        prefix_entries = {ns for ns in first_index if is_prefix_entry(ns)}

        existing = self._resolve_existing(tenant_id, exact_entries, prefix_entries)

        missing_exact = sorted(exact_entries - existing)
        if missing_exact:
            namespace = missing_exact[0]
            i = first_index[namespace]
            raise ValidationError(
                f"metadata_grants[{i}]: namespace {namespace!r} does not exist in "
                f"this tenant — a grant cannot pre-authorize a namespace "
                f"that has not been created.",
                field="metadataGrants",
            )

        for entry in sorted(prefix_entries):
            prefix = prefix_of(entry)
            if not any(namespace_under_prefix(name, entry) for name in existing):
                i = first_index[entry]
                raise ValidationError(
                    f"metadata_grants[{i}]: prefix {entry!r} covers no namespace that "
                    f"exists in this tenant. A prefix grant deliberately covers "
                    f"namespaces created later, so it is not required to name one that "
                    f"exists — but it must sit over a subtree already in use, or a "
                    f"misspelled prefix would grant nothing while appearing to grant a "
                    f"whole team's namespaces. Create a namespace under {prefix!r} "
                    f"first, or correct the spelling.",
                    field="metadataGrants",
                )
        return grants

    def _resolve_existing(
        self,
        tenant_id: str,
        exact_entries: set[str],
        prefix_entries: set[str],
    ) -> set[str]:
        """Existing namespace names relevant to this validation.

        A prefix entry cannot be answered by a keyed ``BatchGetItem`` — there is no key
        to fetch, because the question is "does anything under this prefix exist". So
        prefix entries are answered by listing the tenant's namespaces, and exact
        entries keep the existing batched path. Two mechanisms because the two questions
        are different shapes, not because one is an optimisation of the other.
        """
        if self._namespace_lookup is not None:
            found = {
                namespace
                for namespace in exact_entries
                if self._namespace_lookup(tenant_id, namespace)
            }
            if prefix_entries:
                found |= {
                    namespace
                    for namespace in self._list_namespaces(tenant_id)
                    if any(namespace_under_prefix(namespace, entry) for entry in prefix_entries)
                }
            return found

        found = self._batched_existing(tenant_id, exact_entries) if exact_entries else set()
        if prefix_entries:
            found |= {
                namespace
                for namespace in self._list_namespaces(tenant_id)
                if any(namespace_under_prefix(namespace, entry) for entry in prefix_entries)
            }
        return found

    def _batched_existing(self, tenant_id: str, names: set[str]) -> set[str]:
        """Exact-name existence via the injected batched port; fails closed."""
        if self._existing_namespaces is None:
            logger.error(
                "No namespace lookup configured — cannot verify namespaces, refusing the grant",
                extra={"tenant_id": tenant_id, "namespace_count": len(names)},
            )
            return set()
        return self._existing_namespaces(tenant_id, names)

    def _list_namespaces(self, tenant_id: str) -> set[str]:
        """Every namespace name in the tenant, for prefix resolution.

        Returns an empty set when no lister is configured, which makes an unresolvable
        prefix grant **refused** rather than waved through — the same fail-closed
        posture the batched lookup already takes for exact entries when the table is
        unconfigured.
        """
        if self._namespace_list is None:
            return set()
        return set(self._namespace_list(tenant_id))

    @staticmethod
    def _validate_pipeline_grants(
        pipeline_grants: list[dict[str, Any]] | None,
    ) -> list[PipelineGrant]:
        """Validate + hydrate author-supplied pipeline grants.

        Delegates to the shared ``validate_pipeline_grants`` rule (the single
        vocabulary/matcher module the pipelines domain also evaluates) and
        re-raises its ``ValueError`` as a 400 ``ValidationError`` scoped to the
        ``pipelineGrants`` field — mirroring ``_reject_deny_entries``.
        """
        if not pipeline_grants:
            return []
        try:
            grants = [PipelineGrant.model_validate(g) for g in pipeline_grants]
            validate_pipeline_grants(grants)
        except ValueError as exc:
            raise ValidationError(str(exc), field="pipelineGrants") from exc
        return grants

    def _publish_event(self, event: Any) -> None:
        """Publish domain event, logging failures as warnings."""
        try:
            publish_event(event)
        except Exception as e:
            logger.warning("Failed to publish event", extra={"error": str(e)})
