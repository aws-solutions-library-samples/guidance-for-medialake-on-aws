"""Teams domain validation — pure Python, no AWS imports."""

from shared_utilities.exceptions import ValidationError

_MAX_TEAM_NAME_LENGTH = 255
_MIN_TEAM_NAME_LENGTH = 1
_MAX_PERMISSION_SETS = 25


def validate_team_name(name: str) -> None:
    """Validate team name length and content.

    Args:
        name: Team name to validate.

    Raises:
        ValidationError: If name is invalid.
    """
    if not name or len(name) < _MIN_TEAM_NAME_LENGTH:
        raise ValidationError(
            f"Team name must be at least {_MIN_TEAM_NAME_LENGTH} character(s)",
            field="name",
        )
    if len(name) > _MAX_TEAM_NAME_LENGTH:
        raise ValidationError(
            f"Team name must be at most {_MAX_TEAM_NAME_LENGTH} characters",
            field="name",
        )


def validate_permission_sets(permission_sets: list[str]) -> None:
    """Validate permission set list constraints.

    Args:
        permission_sets: List of permission set IDs.

    Raises:
        ValidationError: If list exceeds maximum.
    """
    if len(permission_sets) > _MAX_PERMISSION_SETS:
        raise ValidationError(
            f"Cannot assign more than {_MAX_PERMISSION_SETS} permission sets",
            field="assignedPermissionSets",
        )


def validate_create_request_fields(name: str, permission_sets: list[str] | None = None) -> None:
    """Validate fields for a team creation request.

    Args:
        name: Team name.
        permission_sets: Optional list of permission set IDs.

    Raises:
        ValidationError: If any field is invalid.
    """
    validate_team_name(name)
    if permission_sets:
        validate_permission_sets(permission_sets)
