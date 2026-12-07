"""Account facts come from the fields Cognito actually populates for this pool."""

from __future__ import annotations

from datetime import UTC, datetime
from unittest.mock import MagicMock, patch

import pytest

CREATED = datetime(2025, 1, 2, tzinfo=UTC)


def _admin_get_user(**overrides):
    response = {
        "Username": "u-1",
        "Enabled": True,
        "UserStatus": "CONFIRMED",
        "UserCreateDate": CREATED,
        "UserLastModifiedDate": datetime(2026, 6, 1, tzinfo=UTC),
        "UserAttributes": [
            {"Name": "email", "Value": "u@example.com"},
            {"Name": "email_verified", "Value": "true"},
        ],
        # The legacy SMS-only field. Empty for a TOTP user, which is how the old
        # code concluded that every user had MFA off.
        "MFAOptions": [],
    }
    response.update(overrides)
    return response


@pytest.fixture
def facts(monkeypatch):
    monkeypatch.setenv("COGNITO_USER_POOL_ID", "us-east-1_TEST")
    import infra.account_facts as cognito_account

    client = MagicMock()
    with patch.object(cognito_account, "cognito_client", return_value=client):
        yield cognito_account.get_account_facts, client


def test_totp_user_is_reported_as_mfa_enabled(facts):
    get, client = facts
    client.admin_get_user.return_value = _admin_get_user(
        UserMFASettingList=["SOFTWARE_TOKEN_MFA"], PreferredMfaSetting="SOFTWARE_TOKEN_MFA"
    )
    result = get("u-1")
    assert result.mfa_enabled is True
    assert result.mfa_type == "SOFTWARE_TOKEN_MFA"


def test_user_without_factors_is_mfa_off(facts):
    get, client = facts
    client.admin_get_user.return_value = _admin_get_user()
    result = get("u-1")
    assert result.mfa_enabled is False
    assert result.mfa_type is None


def test_disabled_user_is_reported_as_disabled(facts):
    get, client = facts
    client.admin_get_user.return_value = _admin_get_user(Enabled=False)
    assert get("u-1").enabled is False


def test_cognito_failure_is_not_reported_as_mfa_off(facts):
    from botocore.exceptions import ClientError

    get, client = facts
    client.admin_get_user.side_effect = ClientError(
        {"Error": {"Code": "TooManyRequestsException", "Message": "slow"}}, "AdminGetUser"
    )
    with pytest.raises(ClientError):
        get("u-1")


def test_no_pool_configured_means_no_facts(monkeypatch):
    monkeypatch.delenv("COGNITO_USER_POOL_ID", raising=False)
    import infra.account_facts as cognito_account

    assert cognito_account.get_account_facts("u-1") is None


def test_account_route_reports_no_fabricated_last_login(facts):
    get, client = facts
    client.admin_get_user.return_value = _admin_get_user(
        Enabled=False, UserMFASettingList=["SOFTWARE_TOKEN_MFA"]
    )
    import json

    from routes import me_account as account

    ctx = MagicMock(user_id="u-1")
    # Patch the route's own reference: other tests reload the infra modules.
    with (
        patch.object(account, "get_current_context", return_value=ctx),
        patch.object(account, "get_account_facts", get),
    ):
        body = json.loads(account.get_account().body)["data"]
    assert body["status"] == "disabled"
    assert body["mfaEnabled"] is True
    assert "lastLogin" not in body  # None fields are omitted from the envelope
    assert body["createdAt"].startswith("2025-01-02")


class UserNotFoundException(Exception):  # named like the boto3 modeled error
    pass


SSO_SUB = "0a1b2c3d-1111-2222-3333-444455556666"


def _sso_client():
    client = MagicMock()
    client.exceptions.UserNotFoundException = UserNotFoundException

    def admin_get_user(UserPoolId, Username):  # noqa: N803 — boto3 parameter names
        if Username == "AcmeSSO_person@example.com":
            return _admin_get_user(Username=Username, UserMFASettingList=["SOFTWARE_TOKEN_MFA"])
        raise UserNotFoundException()

    client.admin_get_user.side_effect = admin_get_user
    client.list_users.return_value = {"Users": [{"Username": "AcmeSSO_person@example.com"}]}
    return client


def test_a_federated_user_is_found_by_sub(monkeypatch):
    """An SSO user's username is {Provider}_{id}; AdminGetUser by sub misses."""
    monkeypatch.setenv("COGNITO_USER_POOL_ID", "us-east-1_TEST")
    import infra.account_facts as account_facts

    client = _sso_client()
    with patch.object(account_facts, "cognito_client", return_value=client):
        facts = account_facts.get_account_facts(SSO_SUB)
    assert facts is not None and facts.mfa_enabled is True
    client.list_users.assert_called_once_with(
        UserPoolId="us-east-1_TEST", Filter=f'sub = "{SSO_SUB}"', Limit=1
    )


@pytest.mark.parametrize("user_id", [SSO_SUB, 'x" or sub ^= "'])
def test_an_unknown_user_has_no_facts_and_odd_ids_never_reach_the_filter(monkeypatch, user_id):
    monkeypatch.setenv("COGNITO_USER_POOL_ID", "us-east-1_TEST")
    import infra.account_facts as account_facts

    client = _sso_client()
    client.list_users.return_value = {"Users": []}
    with patch.object(account_facts, "cognito_client", return_value=client):
        assert account_facts.get_account_facts(user_id) is None
    if user_id != SSO_SUB:
        client.list_users.assert_not_called()
