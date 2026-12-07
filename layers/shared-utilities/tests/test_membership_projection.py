"""The shared shape of the identity projection on a membership row."""

from __future__ import annotations

from datetime import UTC, datetime

from shared_utilities.membership import PROJECTION_FIELDS
from shared_utilities.membership_projection import (
    MIRROR_VERSION,
    identity_projection,
    iso_timestamp,
    new_membership_projection,
    new_membership_projection_from_cognito,
    search_text,
)

_CREATED = datetime(2026, 8, 22, 20, 33, 9, tzinfo=UTC)


def _attrs(**values):
    return [{"Name": k, "Value": v} for k, v in values.items()]


def test_a_confirmed_new_row_carries_every_projection_field():
    fields = new_membership_projection(
        email="Ada@Example.com",
        given_name="Ada",
        family_name="Lovelace",
        enabled=True,
        user_status="CONFIRMED",
    )
    assert set(fields) == PROJECTION_FIELDS
    assert fields["search_text"] == "ada lovelace ada@example.com"
    assert fields["mirror_version"] == MIRROR_VERSION
    assert fields["created_at"]


def test_a_pending_new_row_has_no_sync_stamp():
    fields = new_membership_projection(
        email="a@x.com",
        given_name=None,
        family_name=None,
        enabled=True,
        user_status="FORCE_CHANGE_PASSWORD",
    )
    assert "identity_synced_at" not in fields
    assert set(fields) == PROJECTION_FIELDS - {"identity_synced_at"}


def test_an_update_projection_omits_created_at_unless_given():
    fields = identity_projection(
        email="a@x.com", given_name=None, family_name=None, enabled=False, user_status="CONFIRMED"
    )
    assert "created_at" not in fields
    assert fields["identity_synced_at"]
    assert fields["enabled"] is False


def test_parses_an_admin_get_user_response():
    fields = new_membership_projection_from_cognito(
        {
            "Username": "u-1",
            "UserAttributes": _attrs(email="a@x.com", given_name="Ada", family_name="Admin"),
            "UserStatus": "FORCE_CHANGE_PASSWORD",
            "Enabled": True,
            "UserCreateDate": _CREATED,
        }
    )
    assert fields["email"] == "a@x.com"
    assert (fields["given_name"], fields["family_name"]) == ("Ada", "Admin")
    assert fields["user_status"] == "FORCE_CHANGE_PASSWORD"
    assert fields["created_at"] == _CREATED.isoformat()
    assert "identity_synced_at" not in fields


def test_parses_a_list_users_entry():
    fields = new_membership_projection_from_cognito(
        {
            "Username": "Okta_1",
            "Attributes": _attrs(email="b@x.com"),
            "UserStatus": "EXTERNAL_PROVIDER",
            "Enabled": False,
        }
    )
    assert fields["email"] == "b@x.com"
    assert fields["enabled"] is False
    assert fields["identity_synced_at"]


def test_a_record_without_an_email_gives_no_projection():
    assert new_membership_projection_from_cognito({"UserAttributes": _attrs(sub="s")}) == {}
    assert new_membership_projection_from_cognito({}) == {}


def test_iso_timestamp():
    assert iso_timestamp(_CREATED) == "2026-08-22T20:33:09+00:00"
    assert iso_timestamp("2026-08-22T20:33:09+00:00") == "2026-08-22T20:33:09+00:00"
    assert iso_timestamp(None) == ""
    assert iso_timestamp("") == ""


def test_search_text_skips_missing_parts():
    assert search_text(None, "Admin", "A@X.com") == "admin a@x.com"
