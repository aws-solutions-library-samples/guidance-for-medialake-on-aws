"""Admin actions find SSO users, whose Cognito username is not their sub.

AdminGetUser accepts a sub only for local users. A federated user's username
is ``{Provider}_{id}``, so every admin action (enable, disable, rename, reset,
delete) used to answer 404 for them. ``get_user`` now falls back to finding
the username by sub, and the actions use the username it returns.
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from botocore.exceptions import ClientError

from users.infra.cognito_client import CognitoUsersClient

SUB = "0a1b2c3d-1111-2222-3333-444455556666"
FEDERATED = "AcmeSSO_person@example.com"


class _NotFound(Exception):
    pass


def _client(*, local: bool, listed: list[dict] | None = None, list_error: bool = False):
    raw = MagicMock()
    raw.exceptions.UserNotFoundException = _NotFound

    def admin_get_user(UserPoolId, Username):  # noqa: N803 — boto3 kwargs
        if Username == SUB and local:
            return {"Username": SUB, "UserAttributes": [{"Name": "sub", "Value": SUB}]}
        if Username == FEDERATED:
            return {
                "Username": FEDERATED,
                "UserAttributes": [
                    {"Name": "sub", "Value": SUB},
                    {"Name": "email", "Value": "person@example.com"},
                ],
                "UserStatus": "EXTERNAL_PROVIDER",
            }
        raise _NotFound()

    raw.admin_get_user.side_effect = admin_get_user
    if list_error:
        raw.list_users.side_effect = ClientError(
            {"Error": {"Code": "TooManyRequestsException"}}, "ListUsers"
        )
    else:
        raw.list_users.return_value = {"Users": listed if listed is not None else []}
    return CognitoUsersClient("pool", raw), raw


def test_local_user_is_read_by_sub_without_a_list_call():
    client, raw = _client(local=True)
    user = client.get_user(SUB)
    assert user["username"] == SUB
    raw.list_users.assert_not_called()


def test_federated_user_is_found_through_their_sub():
    client, raw = _client(local=False, listed=[{"Username": FEDERATED}])
    user = client.get_user(SUB)
    assert user["username"] == FEDERATED
    assert user["sub"] == SUB
    assert raw.list_users.call_args.kwargs["Filter"] == f'sub = "{SUB}"'


def test_unknown_sub_is_none():
    client, _ = _client(local=False, listed=[])
    assert client.get_user(SUB) is None


def test_non_uuid_is_never_put_in_the_filter():
    client, raw = _client(local=False)
    assert client.get_user('x" or email ^= "') is None
    raw.list_users.assert_not_called()


def test_a_failed_sub_lookup_raises_instead_of_reading_as_absent():
    from shared_utilities.exceptions import DependencyUnavailableError

    client, _ = _client(local=False, list_error=True)
    with pytest.raises(DependencyUnavailableError):
        client.get_user(SUB)
