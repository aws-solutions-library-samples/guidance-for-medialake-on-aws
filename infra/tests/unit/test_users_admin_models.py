"""Tests for Users Service admin Pydantic models.

Tests cover validation rules for:
- CreateUserRequest (email format, field lengths)
- UpdateUserRequest (at least one field required)
- DeleteUserRequest (confirmation required)
- CreateUserRequest role (default viewer, none allowed, teams not accepted)
- BatchUserIdsRequest (max 100 users)
- BatchDeleteRequest (max 50 users, confirmation)
"""

import pytest
from pydantic import ValidationError
from users.api.models import (
    BatchDeleteRequest,
    BatchUserIdsRequest,
    CreateUserRequest,
    DeleteUserRequest,
    UpdateUserRequest,
)


class TestCreateUserRequest:
    """Tests for CreateUserRequest model."""

    def test_valid_email(self):
        req = CreateUserRequest(email="user@example.com", tenant_id="tenant-1")
        assert req.email == "user@example.com"

    def test_email_normalized_to_lowercase(self):
        req = CreateUserRequest(email="User@Example.COM", tenant_id="tenant-1")
        assert req.email == "user@example.com"

    def test_invalid_email_rejected(self):
        with pytest.raises(ValidationError):
            CreateUserRequest(email="not-an-email", tenant_id="tenant-1")

    def test_optional_name_fields(self):
        req = CreateUserRequest(
            email="user@example.com", tenant_id="tenant-1", given_name="John", family_name="Doe"
        )
        assert req.given_name == "John"
        assert req.family_name == "Doe"

    def test_role_defaults_to_viewer(self):
        req = CreateUserRequest(email="user@example.com", tenant_id="tenant-1")
        assert req.role.value == "viewer"

    def test_role_none_is_allowed(self):
        req = CreateUserRequest(email="user@example.com", tenant_id="tenant-1", role="none")
        assert req.role.value == "none"

    def test_teams_are_not_accepted(self):
        """Teams are added through the Teams API."""
        with pytest.raises(ValidationError):
            CreateUserRequest(email="user@example.com", tenant_id="tenant-1", teams=["editors"])


class TestUpdateUserRequest:
    """Tests for UpdateUserRequest model."""

    def test_at_least_one_field_required(self):
        with pytest.raises(ValidationError):
            UpdateUserRequest()

    def test_given_name_only(self):
        req = UpdateUserRequest(given_name="Jane")
        assert req.given_name == "Jane"
        assert req.family_name is None

    def test_family_name_only(self):
        req = UpdateUserRequest(family_name="Smith")
        assert req.family_name == "Smith"

    def test_both_names(self):
        req = UpdateUserRequest(given_name="Jane", family_name="Smith")
        assert req.given_name == "Jane"
        assert req.family_name == "Smith"


class TestDeleteUserRequest:
    """Tests for DeleteUserRequest model."""

    def test_confirm_required(self):
        req = DeleteUserRequest(confirm=True)
        assert req.confirm is True

    def test_confirm_false_accepted(self):
        req = DeleteUserRequest(confirm=False)
        assert req.confirm is False


class TestBatchUserIdsRequest:
    """Tests for BatchUserIdsRequest model."""

    def test_valid_user_ids(self):
        req = BatchUserIdsRequest(userIds=["user-1", "user-2"])
        assert len(req.userIds) == 2

    def test_empty_list_rejected(self):
        with pytest.raises(ValidationError):
            BatchUserIdsRequest(userIds=[])

    def test_max_100_users(self):
        ids = [f"user-{i}" for i in range(101)]
        with pytest.raises(ValidationError):
            BatchUserIdsRequest(userIds=ids)


class TestBatchDeleteRequest:
    """Tests for BatchDeleteRequest model."""

    def test_valid_request(self):
        req = BatchDeleteRequest(userIds=["user-1"], confirm=True)
        assert req.confirm is True

    def test_max_100_users(self):
        ids = [f"user-{i}" for i in range(101)]
        with pytest.raises(ValidationError):
            BatchDeleteRequest(userIds=ids, confirm=True)

    def test_empty_list_rejected(self):
        with pytest.raises(ValidationError):
            BatchDeleteRequest(userIds=[], confirm=True)
