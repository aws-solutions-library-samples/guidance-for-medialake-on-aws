"""Users domain events — pure Python, no AWS imports."""

from dataclasses import dataclass, field
from typing import ClassVar


@dataclass
class UserCreated:
    """Published when a new user is provisioned."""

    user_id: str = ""
    tenant_id: str = ""
    email: str = ""
    created_by: str = ""
    source: str = field(default="media-lake.users", init=False)
    detail_type: str = field(default="UserCreated", init=False)
    activity: ClassVar[dict] = {
        "action": "created",
        "resource_type": "user",
        "resource_id": "user_id",
        "resource_label": "email",
        "actor_id": "created_by",
    }


@dataclass
class UserUpdated:
    """Published when user attributes are changed."""

    user_id: str = ""
    tenant_id: str = ""
    updated_fields: list[str] = field(default_factory=list)
    updated_by: str = ""
    source: str = field(default="media-lake.users", init=False)
    detail_type: str = field(default="UserUpdated", init=False)
    activity: ClassVar[dict] = {
        "action": "updated",
        "resource_type": "user",
        "resource_id": "user_id",
        "actor_id": "updated_by",
    }


@dataclass
class UserDeleted:
    """Published when a user is permanently removed."""

    user_id: str = ""
    tenant_id: str = ""
    deleted_by: str = ""
    #: True when the Cognito identity was deleted (the person is gone everywhere);
    #: False when only this tenant's rows were removed. The Me service erases the
    #: person's own preferences only in the first case.
    identity_deleted: bool = True
    source: str = field(default="media-lake.users", init=False)
    detail_type: str = field(default="UserDeleted", init=False)
    activity: ClassVar[dict] = {
        "action": "deleted",
        "resource_type": "user",
        "resource_id": "user_id",
        "actor_id": "deleted_by",
    }


@dataclass
class UserEnabled:
    """Published when a disabled user is re-enabled."""

    user_id: str = ""
    tenant_id: str = ""
    enabled_by: str = ""
    source: str = field(default="media-lake.users", init=False)
    detail_type: str = field(default="UserEnabled", init=False)
    activity: ClassVar[dict] = {
        "action": "enabled",
        "resource_type": "user",
        "resource_id": "user_id",
        "actor_id": "enabled_by",
    }


@dataclass
class UserDisabled:
    """Published when a user account is disabled."""

    user_id: str = ""
    tenant_id: str = ""
    disabled_by: str = ""
    source: str = field(default="media-lake.users", init=False)
    detail_type: str = field(default="UserDisabled", init=False)
    activity: ClassVar[dict] = {
        "action": "disabled",
        "resource_type": "user",
        "resource_id": "user_id",
        "actor_id": "disabled_by",
    }


@dataclass
class UserPasswordReset:
    """Published when a password reset is initiated."""

    user_id: str = ""
    tenant_id: str = ""
    initiated_by: str = ""
    source: str = field(default="media-lake.users", init=False)
    detail_type: str = field(default="UserPasswordReset", init=False)
    activity: ClassVar[dict] = {
        "action": "password_reset",
        "resource_type": "user",
        "resource_id": "user_id",
        "actor_id": "initiated_by",
    }


@dataclass
class TenantDataErased:
    """Erasure-completion ack for the tenant-deletion cascade.

    Published by the users deprovision worker after it erases a deleted tenant's
    memberships (and any orphaned principals' external identities) in response to
    ``TenantDeletionRequested``. The ``domain`` + counts let the 8.5 verification
    confirm each subscriber completed its erasure against the contract version.
    """

    tenant_id: str = ""
    domain: str = "users"
    memberships_deleted: int = 0
    principals_erased: int = 0
    erasure_contract_version: str = "1"
    source: str = field(default="media-lake.users", init=False)
    detail_type: str = field(default="TenantDataErased", init=False)
    activity: ClassVar[dict] = {
        "action": "erased",
        "resource_type": "tenant",
        "resource_id": "tenant_id",
        "severity": "critical",
    }


# The signed-in user's own identity routes (/me profile, account, tenant).


@dataclass
class ProfileUpdated:
    """Published when a user updates their profile."""

    user_id: str = ""
    tenant_id: str = ""
    updated_fields: list[str] = field(default_factory=list)
    source: str = field(default="media-lake.users", init=False)
    detail_type: str = field(default="ProfileUpdated", init=False)
    activity: ClassVar[dict] = {
        "action": "updated",
        "resource_type": "profile",
        "resource_id": "user_id",
    }


@dataclass
class PasswordChanged:
    """Published when a user changes their password."""

    user_id: str = ""
    tenant_id: str = ""
    source: str = field(default="media-lake.users", init=False)
    detail_type: str = field(default="PasswordChanged", init=False)
    activity: ClassVar[dict] = {
        "action": "password_changed",
        "resource_type": "user",
        "resource_id": "user_id",
    }


@dataclass
class ActiveTenantChanged:
    """Published when a user switches their active tenant.

    ``tenant_id`` is the tenant being entered. Without it the envelope took the
    caller's current tenant, which files the switch under the tenant being left,
    and a switch out of the lobby (no current tenant) had no tenant at all, which
    the audit indexer rejects.
    """

    user_id: str = ""
    tenant_id: str = ""
    previous_tenant_id: str = ""
    new_tenant_id: str = ""
    source: str = field(default="media-lake.users", init=False)
    detail_type: str = field(default="ActiveTenantChanged", init=False)
    activity: ClassVar[dict] = {
        "action": "switched",
        "resource_type": "tenant",
        "resource_id": "new_tenant_id",
    }
