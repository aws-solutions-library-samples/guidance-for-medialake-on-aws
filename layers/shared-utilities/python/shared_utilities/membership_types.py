"""Membership vocabulary: pure enums, importable from domain layers (no AWS SDK).

See :mod:`shared_utilities.membership` for the store that writes these values.
"""

from enum import StrEnum


class MemberRole(StrEnum):
    """A member's baseline role in a tenant."""

    NONE = "none"
    VIEWER = "viewer"
    EDITOR = "editor"
    ADMIN = "admin"


class MembershipStatus(StrEnum):
    """Lifecycle of one membership."""

    INVITED = "invited"
    ACTIVE = "active"
    SUSPENDED = "suspended"
    REMOVING = "removing"
