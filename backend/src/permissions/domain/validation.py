"""Permissions domain validation — pure Python, no AWS imports."""

from shared_utilities.permissions import ACTIONS, RESOURCES, SCHEMA_VERSION, parse_permission
from shared_utilities.space_manifest import SPACE_ID_MAX_LENGTH, SPACE_ID_MIN_LENGTH, SPACE_ID_RE


def _resource_is_valid(resource: str) -> bool:
    """Return True if ``resource`` is a valid capability-string resource part.

    Accepted forms (mirrors ``matches_resource`` inputs):

    * ``"*"`` — the global resource wildcard.
    * A registered resource (exact member of ``RESOURCES``).
    * ``spaces.<id>`` — the entry permission of one Space (``<id>`` matches the
      Space id pattern).
    * A **hierarchy pattern** ``"<prefix>.*"`` where ``<prefix>`` is itself a
      registered resource — e.g. ``platform.*`` (prefix ``platform``) or
      ``teams.*`` (prefix ``teams``). This is the resource part of a
      hierarchy-wildcard capability such as ``platform.*:*`` (seeded on the
      platform-operators set) or ``teams.*:read``.

    **Decision (AC #3 / #4):** hierarchy patterns ARE valid *inputs* to
    validation, not merely to matching. The registry catalogs concrete
    resources; a ``prefix.*`` grant is well-formed iff its prefix names a
    catalogued resource. This keeps every seeded/issued capability
    (including ``platform.*:*``) validatable without enumerating every
    ``prefix.*`` combination as a separate catalog entry.
    """
    if resource == "*":
        return True
    if resource in RESOURCES:
        return True
    if resource.endswith(".*"):
        prefix = resource[:-2]  # strip trailing ".*"
        return prefix in RESOURCES
    # Entry permission of one Space: ``spaces.<id>``. It does not consult a registry
    # of Spaces; a set naming a Space no longer in the build grants nothing.
    head, _, space_id = resource.partition(".")
    if head == "spaces":
        return (
            SPACE_ID_MIN_LENGTH <= len(space_id) <= SPACE_ID_MAX_LENGTH
            and SPACE_ID_RE.fullmatch(space_id) is not None
        )
    return False


def validate_permission_string(permission: str) -> None:
    """Validate a single permission string against the shared constants registry.

    Splits on colon, checks the resource is ``*``, a registered resource, or a
    ``<registered-prefix>.*`` hierarchy pattern; checks the action is in
    ACTIONS or is ``*``.

    Args:
        permission: A permission string in ``resource:action`` format.

    Raises:
        ValueError: If the resource or action is not registered.
    """
    resource, action = parse_permission(permission)

    if not _resource_is_valid(resource):
        raise ValueError(
            f"Invalid resource {resource!r} in permission {permission!r}. "
            f"Resource must be a registered resource, a '<registered>.*' "
            f"hierarchy pattern, or '*'."
        )

    if action != "*" and action not in ACTIONS:
        raise ValueError(
            f"Invalid action {action!r} in permission {permission!r}. "
            f"Action must be one of the registered actions or '*'."
        )


def validate_schema_version(schema_version: int) -> None:
    """Validate a caller-supplied registry ``schema_version`` (fail-closed).

    Forward-compatibility rule (fail-closed): a version at or below the current registry ``SCHEMA_VERSION`` is
    interpretable and accepted; an **unknown future** version (greater than the
    current one) is rejected rather than optimistically accepted. Prior versions
    remain interpretable because the string-shape/wildcard contract is stable
    and the catalog only grows additively within a schema version.

    Args:
        schema_version: The registry schema version the caller is pinning to.

    Raises:
        ValueError: If ``schema_version`` is not a positive int, or is newer
            than the current registry ``SCHEMA_VERSION``.
    """
    if not isinstance(schema_version, int) or isinstance(schema_version, bool):
        raise ValueError(f"Invalid schema_version {schema_version!r}: expected an integer.")
    if schema_version < 1:
        raise ValueError(f"Invalid schema_version {schema_version!r}: must be >= 1.")
    if schema_version > SCHEMA_VERSION:
        raise ValueError(
            f"Unsupported schema_version {schema_version!r}: newer than the "
            f"current registry version {SCHEMA_VERSION}. Rejecting fail-closed."
        )


def validate_permission_string_versioned(
    permission: str, schema_version: int | None = None
) -> None:
    """Validate a capability string and, if supplied, its schema version.

    Convenience entry point for callers that pin a registry version: it first
    checks version compatibility (fail-closed on an unknown future version),
    then validates the capability string itself. When ``schema_version`` is
    ``None`` the behaviour is identical to :func:`validate_permission_string`.

    Args:
        permission: A capability string in ``resource:action`` format.
        schema_version: Optional registry schema version the caller pins to.

    Raises:
        ValueError: If the version is incompatible or the string is invalid.
    """
    if schema_version is not None:
        validate_schema_version(schema_version)
    validate_permission_string(permission)


def validate_permit_only(permissions: dict[str, bool]) -> None:
    """Reject any deny entry — v2 permission sets are permit-only.

    The ``PermissionSet`` data model reserves a ``False`` (deny) effect in
    ``permissions: dict[str, bool]`` for a possible future v3, but nothing in v2
    may **author** it. A capability that is granted is present with value
    ``True``; a capability that is not granted is simply **absent** from the map.
    A stored ``False`` is not inert — the resolution worker treats it as a deny
    to subtract from the additive union — so it must be rejected at author time
    rather than silently dropped, so the author sees the error explicitly.

    Args:
        permissions: Mapping of permission strings to allow/deny booleans.

    Raises:
        ValueError: Naming every scope whose value is ``False``.
    """
    deny_scopes = sorted(scope for scope, granted in permissions.items() if granted is False)
    if deny_scopes:
        offending = ", ".join(repr(scope) for scope in deny_scopes)
        raise ValueError(
            f"Deny entries are not permitted — v2 permission sets are permit-only. "
            f"Offending scope(s): {offending}. Grant a capability with value true, "
            f"or omit it to leave it ungranted."
        )


def validate_permissions_dict(permissions: dict[str, bool]) -> None:
    """Validate all keys in a permissions dict.

    Args:
        permissions: Mapping of permission strings to allow/deny booleans.

    Raises:
        ValueError: If any permission string is invalid.
    """
    for key in permissions:
        validate_permission_string(key)
