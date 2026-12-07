"""Unit tests for UsersService.reset_password status-aware behaviour.

Cognito rejects AdminResetUserPassword with NotAuthorizedException for users
still on their temporary password (FORCE_CHANGE_PASSWORD). The service must
re-send the invitation for those users instead of attempting a reset, and use
a real reset (by email, never the UUID) for everyone else.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import pytest

# The users domain uses bare imports (bundled Lambda); add its src root.
_USERS_ROOT = str(Path(__file__).resolve().parents[2] / "src" / "users")
if _USERS_ROOT not in sys.path:
    sys.path.insert(0, _USERS_ROOT)

from domain.services import UsersService  # noqa: E402

from shared_utilities.exceptions import ConflictError, NotFoundError, ValidationError  # noqa: E402
from tests.users._fakes import MembershipRepo  # noqa: E402

TENANT = "default"
UUID_SUB = "00000000-0000-4000-8000-000000000001"
EMAIL = "someone@example.com"


class _FakeCognito:
    """Records which cognito operation the service invoked."""

    def __init__(self, user: dict[str, Any] | None) -> None:
        self._user = user
        self.reset_calls: list[str] = []
        self.resend_calls: list[str] = []

    def get_user(self, user_id: str) -> dict[str, Any] | None:
        return self._user

    def reset_user_password(self, username: str) -> None:
        self.reset_calls.append(username)

    def resend_invitation(self, email: str) -> None:
        self.resend_calls.append(email)


def _service(
    user: dict[str, Any] | None, memberships: dict[str, list[str]] | None = None
) -> tuple[UsersService, _FakeCognito]:
    cognito = _FakeCognito(user)
    repo = MembershipRepo({UUID_SUB: [TENANT]} if memberships is None else memberships)
    return UsersService(repository=repo, cognito_client=cognito), cognito


def _user(status: str, enabled: bool = True, email: str = EMAIL) -> dict[str, Any]:
    return {
        "sub": UUID_SUB,
        "email": email,
        "tenant_id": TENANT,
        "user_status": status,
        "enabled": enabled,
    }


class TestResetPasswordByStatus:
    def test_confirmed_user_gets_real_reset_by_email(self):
        service, cognito = _service(_user("CONFIRMED"))
        result = service.reset_password(UUID_SUB, TENANT)

        assert result == {"invitationResent": False}
        assert cognito.reset_calls == [EMAIL]
        assert cognito.resend_calls == []

    def test_reset_required_user_can_be_reset_again(self):
        service, cognito = _service(_user("RESET_REQUIRED"))
        result = service.reset_password(UUID_SUB, TENANT)

        assert result == {"invitationResent": False}
        assert cognito.reset_calls == [EMAIL]

    def test_pending_user_gets_invitation_resend_not_reset(self):
        service, cognito = _service(_user("FORCE_CHANGE_PASSWORD"))
        result = service.reset_password(UUID_SUB, TENANT)

        assert result == {"invitationResent": True}
        assert cognito.reset_calls == []
        assert cognito.resend_calls == [EMAIL]

    def test_disabled_user_is_rejected(self):
        service, cognito = _service(_user("CONFIRMED", enabled=False))
        with pytest.raises(ValidationError):
            service.reset_password(UUID_SUB, TENANT)
        assert cognito.reset_calls == []
        assert cognito.resend_calls == []

    def test_empty_email_falls_back_to_user_id(self):
        """Defensive: a user record with an empty email still targets a
        non-empty Cognito username rather than failing param validation."""
        service, cognito = _service(_user("CONFIRMED", email=""))
        service.reset_password(UUID_SUB, TENANT)
        assert cognito.reset_calls == [UUID_SUB]


class TestResetPasswordTenantScope:
    """Reset acts on the shared identity, so it is scoped by membership."""

    def test_non_member_is_not_found_and_cognito_is_untouched(self):
        service, cognito = _service(_user("CONFIRMED"), memberships={UUID_SUB: ["other"]})
        with pytest.raises(NotFoundError):
            service.reset_password(UUID_SUB, TENANT)
        assert cognito.reset_calls == []

    def test_multi_tenant_identity_is_refused(self):
        service, cognito = _service(_user("CONFIRMED"), memberships={UUID_SUB: [TENANT, "other"]})
        with pytest.raises(ConflictError):
            service.reset_password(UUID_SUB, TENANT)
        assert cognito.reset_calls == []

    def test_reset_mirrors_reset_required_status(self):
        service, _ = _service(_user("CONFIRMED"))
        service.reset_password(UUID_SUB, TENANT)
        write = service.repository.read_model_writes[-1]
        assert write["user_status"] == "RESET_REQUIRED"
        # The reset owns the status; ``enabled`` was read before it, so it is kept.
        assert write["keep_existing"] == {"enabled"}
        assert write["email"] == EMAIL
