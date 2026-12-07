"""Search index domain validation — pure Python, no AWS imports."""

from .models import VALID_STATUS_TRANSITIONS, IndexStatus


def validate_status_transition(current_status: IndexStatus, target_status: IndexStatus) -> None:
    """Validate that a status transition is allowed by the state machine.

    Args:
        current_status: The current status of the index.
        target_status: The desired target status.

    Raises:
        ValueError: If the transition is not permitted.
    """
    allowed = VALID_STATUS_TRANSITIONS.get(current_status, set())
    if target_status not in allowed:
        raise ValueError(f"Invalid status transition from '{current_status}' to '{target_status}'")


def validate_physical_name_no_sys(name: str) -> None:
    """Reject physical index names containing the reserved 'sys' segment.

    System indexes use the naming pattern ``{tenantId}-sys-{type}-{purpose}``.
    Admin-created indexes must not include the ``sys`` segment so that the two
    namespaces remain distinguishable.

    A name is rejected when it starts with ``sys-`` or contains ``-sys-``.

    Args:
        name: The physical index name to validate.

    Raises:
        ValueError: If the name contains the reserved 'sys' segment.
    """
    if name.startswith("sys-") or "-sys-" in name:
        raise ValueError(f"Physical index name '{name}' contains the reserved 'sys' segment")
