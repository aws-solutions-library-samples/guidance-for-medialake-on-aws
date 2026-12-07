"""The identity projection on a membership row: the tenant users list row.

The tenant users list reads GSI1 (``GSI1PK = TENANT#{t}``) and filters on the
identity attributes copied onto each membership row, because a DynamoDB filter
can only see attributes on the row it reads. A row without ``email`` is hidden
from the list. GSI1 reads are always eventually consistent, so a list that
repairs a row and then queries the index can miss the row it just repaired.
The fix is for every writer to store the complete row in the write that creates
or changes it.

Several domains write membership rows (users, tenants, sign-up, provisioning,
the bootstrap seed). This module is the one definition of the projection's
shape, so they cannot drift apart. It is pure: no AWS SDK, no I/O. Each domain
reads the identity from Cognito through its own adapter and passes the result
here; :class:`shared_utilities.membership.MembershipStore` does the write.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

#: Cognito user statuses the UI reports as "pending" (invited, not yet signed in).
PENDING_USER_STATUSES: tuple[str, ...] = ("FORCE_CHANGE_PASSWORD", "RESET_REQUIRED")

# Shape version of the identity mirror on a membership row.
#
# Bumping this invalidates every mirror: rows carrying an older (or absent)
# version are picked up by the users list's read-repair and rewritten from
# Cognito on the next list. That is the mechanism for changing what the mirror
# stores, or for correcting values already written, instead of teaching the read
# path to tolerate each old shape, which is how `created_at` ended up being
# normalised on every single read.
#
# A bump does not rewrite `enabled`: the enable/disable path owns it, and every
# other writer sets it only when the row has none (see the users repository's
# `update_user_read_model`).
#
# 2: `created_at` is written as ISO-8601 and refreshed rather than preserved.
#    v1 rows held `str(datetime)` ("2026-08-22 20:33:09+00:00", space instead of
#    the ISO "T"), because the Cognito client stringified a datetime.
MIRROR_VERSION = 2


def _now() -> str:
    return datetime.now(UTC).isoformat()


def search_text(given_name: str | None, family_name: str | None, email: str | None) -> str:
    """Lowercase haystack for substring search on the membership row.

    DynamoDB's ``contains()`` is case-sensitive, so free-text search needs a
    pre-lowercased field rather than a filter over the display attributes. The
    parts mirror what the UI searches (display name + email) so a server-side
    match and the old client-side match agree.
    """
    return " ".join(p for p in (given_name, family_name, email) if p).lower()


def iso_timestamp(value: Any) -> str:
    """Render a Cognito timestamp as ISO-8601, or pass a string through.

    boto3 returns ``datetime`` objects, and ``str(datetime)`` puts a space where
    ISO-8601 has a ``T``. None or an empty value gives ``""``.
    """
    if value is None or value == "":
        return ""
    if isinstance(value, datetime):
        return value.isoformat()
    return str(value)


def identity_projection(
    *,
    email: str | None,
    given_name: str | None,
    family_name: str | None,
    enabled: bool,
    user_status: str,
    created_at: str | None = None,
) -> dict[str, Any]:
    """The complete projection for a membership row that already exists.

    Stamps ``identity_synced_at`` (the read-repair re-reads a pending row whose
    stamp is old). ``created_at`` is included only when given.
    """
    fields: dict[str, Any] = {
        "email": email,
        "given_name": given_name,
        "family_name": family_name,
        "enabled": enabled,
        "user_status": user_status,
        "search_text": search_text(given_name, family_name, email),
        "mirror_version": MIRROR_VERSION,
        "identity_synced_at": _now(),
    }
    if created_at:
        fields["created_at"] = created_at
    return fields


def new_membership_projection(
    *,
    email: str | None,
    given_name: str | None,
    family_name: str | None,
    enabled: bool,
    user_status: str,
    created_at: str | None = None,
) -> dict[str, Any]:
    """The complete projection for a membership row being created.

    ``created_at`` defaults to now. A pending row (``FORCE_CHANGE_PASSWORD``,
    ``RESET_REQUIRED``) gets no ``identity_synced_at``: the read-repair re-reads
    a pending row only when the stamp is absent or old, and that re-read is what
    flips a new user to ``CONFIRMED`` on the first list after their first
    sign-in. The row is listable without the stamp because it has ``email``.
    """
    fields = identity_projection(
        email=email,
        given_name=given_name,
        family_name=family_name,
        enabled=enabled,
        user_status=user_status,
        created_at=created_at or _now(),
    )
    if user_status in PENDING_USER_STATUSES:
        fields.pop("identity_synced_at")
    return fields


def new_membership_projection_from_cognito(record: Mapping[str, Any]) -> dict[str, Any]:
    """The creation projection from a Cognito user record, or ``{}`` without an email.

    Accepts an ``AdminGetUser`` response (attributes under ``UserAttributes``)
    or a ``User`` entry from ``AdminCreateUser`` or ``ListUsers`` (under
    ``Attributes``).
    """
    raw = record.get("UserAttributes")
    if raw is None:
        raw = record.get("Attributes") or []
    attrs = {a.get("Name"): a.get("Value") for a in raw}
    email = attrs.get("email")
    if not email:
        return {}
    return new_membership_projection(
        email=email,
        given_name=attrs.get("given_name"),
        family_name=attrs.get("family_name"),
        enabled=bool(record.get("Enabled", True)),
        user_status=str(record.get("UserStatus") or ""),
        created_at=iso_timestamp(record.get("UserCreateDate")) or None,
    )
