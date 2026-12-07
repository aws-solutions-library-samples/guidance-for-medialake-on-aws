"""Cognito's daily email limit is a clear 429, not an unmapped 500.

Every users call that sends email (create's invitation, re-invite, password reset)
answers ``LimitExceededException`` once the pool's built-in sender has spent its 50
emails for the day. Without the mapping, the call returned ``500 INTERNAL_ERROR``.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import pytest
from botocore.exceptions import ClientError

_USERS_ROOT = str(Path(__file__).resolve().parents[2] / "src" / "users")
if _USERS_ROOT not in sys.path:
    sys.path.insert(0, _USERS_ROOT)

from infra.cognito_client import CognitoUsersClient, EmailQuotaExceededError  # noqa: E402

EMAIL_LIMIT = ClientError(
    {
        "Error": {
            "Code": "LimitExceededException",
            "Message": "Exceeded daily email limit for the operation or the account.",
        }
    },
    "AdminCreateUser",
)
OTHER_LIMIT = ClientError(
    {"Error": {"Code": "LimitExceededException", "Message": "Too many groups."}},
    "AdminCreateUser",
)


class _Raising:
    def __init__(self, error: Exception) -> None:
        self._error = error

    def __getattr__(self, name: str) -> Any:
        def call(**_: Any) -> Any:
            raise self._error

        return call


def _client(error: Exception) -> CognitoUsersClient:
    return CognitoUsersClient("us-east-1_pool", cognito_client=_Raising(error))


@pytest.mark.parametrize(
    "action",
    [
        lambda c: c.create_user("a@b.test", "default"),
        lambda c: c.resend_invitation("a@b.test"),
        lambda c: c.reset_user_password("a@b.test"),
    ],
    ids=["create", "resend", "reset"],
)
def test_email_limit_is_a_429_with_its_own_code(action):
    with pytest.raises(EmailQuotaExceededError) as raised:
        action(_client(EMAIL_LIMIT))
    assert raised.value.status_code == 429
    assert raised.value.error_code == "EMAIL_QUOTA_EXCEEDED"
    assert "SES" in raised.value.message


def test_other_limits_are_not_reported_as_the_email_limit():
    with pytest.raises(ClientError):
        _client(OTHER_LIMIT).create_user("a@b.test", "default")
