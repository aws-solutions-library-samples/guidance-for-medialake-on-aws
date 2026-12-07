"""UsersService.create_user seeds a PROFILE row.

Regression for the bug where admin-create never wrote a profile, so new users
showed the email-prefix as their name. create_user must persist a display name
derived from given+family (else the email local-part).
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

# The users domain uses bare imports (bundled Lambda); add its src root.
_USERS_ROOT = str(Path(__file__).resolve().parents[2] / "src" / "users")
if _USERS_ROOT not in sys.path:
    sys.path.insert(0, _USERS_ROOT)

from domain.services import UsersService  # noqa: E402


class _FakeCognito:
    def __init__(self, user_id: str = "u-new") -> None:
        self._user_id = user_id

    def create_user(self, email, tenant_id, given_name=None, family_name=None):
        return {
            "user_id": self._user_id,
            "email": email,
            "user_status": "FORCE_CHANGE_PASSWORD",
            "enabled": True,
            "created_at": "2026-01-01T00:00:00Z",
        }


class _RecordingRepo:
    """Captures save_profile calls (membership write is a no-op here — the
    membership contract has its own suite in test_create_user_membership)."""

    def __init__(self) -> None:
        self.saved: list[dict[str, Any]] = []
        self.memberships: list[dict[str, Any]] = []

    def save_profile(self, user_id, display_name, email=None, tenant_id=None):
        self.saved.append(
            {
                "user_id": user_id,
                "display_name": display_name,
                "email": email,
                "tenant_id": tenant_id,
            }
        )
        return {}

    def add_tenant_membership(self, user_id, tenant_id, role="viewer", invited_by=None, **kwargs):
        self.memberships.append({"user_id": user_id, "tenant_id": tenant_id})


def _service(repo):
    return UsersService(repository=repo, cognito_client=_FakeCognito())


def test_create_user_seeds_profile_from_full_name():
    repo = _RecordingRepo()
    _service(repo).create_user(
        email="alice@example.com",
        tenant_id="default",
        admin_user_id="admin-1",
        given_name="Alice",
        family_name="Anderson",
    )
    assert len(repo.saved) == 1
    assert repo.saved[0]["display_name"] == "Alice Anderson"
    assert repo.saved[0]["tenant_id"] == "default"
    assert repo.saved[0]["email"] == "alice@example.com"


def test_create_user_seeds_profile_from_email_prefix_when_no_name():
    repo = _RecordingRepo()
    _service(repo).create_user(
        email="bob.builder@example.com",
        tenant_id="default",
        admin_user_id="admin-1",
    )
    assert len(repo.saved) == 1
    # No given/family → email local-part, NOT blank (which would show the prefix
    # via the me-profile fallback).
    assert repo.saved[0]["display_name"] == "bob.builder"


def test_create_user_profile_failure_does_not_break_create():
    class _FailingRepo(_RecordingRepo):
        def save_profile(self, *a, **k):
            raise RuntimeError("ddb down")

    # Should NOT raise — profile seeding is best-effort.
    result = _service(_FailingRepo()).create_user(
        email="carol@example.com",
        tenant_id="default",
        admin_user_id="admin-1",
        given_name="Carol",
    )
    assert result["user_id"] == "u-new"
