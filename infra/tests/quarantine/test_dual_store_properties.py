"""Property-based tests for dual-store transactional consistency.

**Dual-Store Transactional Consistency**

For any group creation or member addition, if the DynamoDB operation fails
after Cognito succeeds, the system SHALL rollback by reversing the Cognito
operation, leaving both stores in a consistent state.
"""

from unittest.mock import MagicMock

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from shared.exceptions import ConflictError, RollbackFailedError

# Strategies for generating test data
group_id_strategy = st.from_regex(r"^[a-zA-Z0-9_]{1,50}$", fullmatch=True)

group_name_strategy = st.text(
    min_size=1,
    max_size=100,
    alphabet=st.characters(whitelist_categories=("L", "N", "P", "Z")),
).filter(lambda x: x and not x.isspace())

user_id_strategy = st.uuids().map(str)

tenant_id_strategy = st.from_regex(r"^[a-zA-Z0-9\-]{1,50}$", fullmatch=True)


class TestDualStoreTransactionalConsistency:
    """Property tests for dual-store transactional consistency.

    **Dual-Store Transactional Consistency**
    """

    @settings(max_examples=100)
    @given(
        group_id=group_id_strategy,
        group_name=group_name_strategy,
        tenant_id=tenant_id_strategy,
        user_id=user_id_strategy,
    )
    def test_group_creation_rollback_on_dynamodb_failure(
        self,
        group_id: str,
        group_name: str,
        tenant_id: str,
        user_id: str,
    ) -> None:
        """If DynamoDB fails after Cognito succeeds, Cognito group is deleted.

        Property: For any group creation where DynamoDB fails after Cognito
        succeeds, the system SHALL rollback by deleting the Cognito group.
        """
        from groups.cognito_client import CognitoGroupsClient
        from groups.models import CreateGroupRequest
        from groups.repository import GroupsRepository
        from groups.service import GroupsService

        # Mock Cognito client - succeeds
        mock_cognito = MagicMock(spec=CognitoGroupsClient)
        mock_cognito.create_group.return_value = {"Group": {"GroupName": group_id}}
        mock_cognito.delete_group.return_value = None

        # Mock repository - fails
        mock_repo = MagicMock(spec=GroupsRepository)
        mock_repo.tenant_id = tenant_id
        mock_repo.create_group.side_effect = Exception("DynamoDB error")

        # Mock event publisher
        mock_events = MagicMock()

        service = GroupsService(
            repository=mock_repo,
            cognito_client=mock_cognito,
            event_publisher=mock_events,
        )

        request = CreateGroupRequest(
            id=group_id,
            name=group_name,
        )

        # Should raise the original exception after rollback
        with pytest.raises(Exception, match="DynamoDB error"):
            service.create_group(request, user_id)

        # Verify Cognito group was created then deleted (rollback)
        mock_cognito.create_group.assert_called_once_with(group_id, "")
        mock_cognito.delete_group.assert_called_once_with(group_id)

    @settings(max_examples=100)
    @given(
        group_id=group_id_strategy,
        group_name=group_name_strategy,
        tenant_id=tenant_id_strategy,
        user_id=user_id_strategy,
    )
    def test_rollback_failed_error_on_cognito_rollback_failure(
        self,
        group_id: str,
        group_name: str,
        tenant_id: str,
        user_id: str,
    ) -> None:
        """If rollback fails, RollbackFailedError is raised.

        Property: For any group creation where both DynamoDB and rollback fail,
        the system SHALL raise RollbackFailedError with the original error.
        """
        from groups.cognito_client import CognitoGroupsClient
        from groups.models import CreateGroupRequest
        from groups.repository import GroupsRepository
        from groups.service import GroupsService

        # Mock Cognito client - create succeeds, delete fails
        mock_cognito = MagicMock(spec=CognitoGroupsClient)
        mock_cognito.create_group.return_value = {"Group": {"GroupName": group_id}}
        mock_cognito.delete_group.side_effect = Exception("Cognito rollback failed")

        # Mock repository - fails
        mock_repo = MagicMock(spec=GroupsRepository)
        mock_repo.tenant_id = tenant_id
        mock_repo.create_group.side_effect = Exception("DynamoDB error")

        # Mock event publisher
        mock_events = MagicMock()

        service = GroupsService(
            repository=mock_repo,
            cognito_client=mock_cognito,
            event_publisher=mock_events,
        )

        request = CreateGroupRequest(
            id=group_id,
            name=group_name,
        )

        # Should raise RollbackFailedError
        with pytest.raises(RollbackFailedError) as exc_info:
            service.create_group(request, user_id)

        # Verify error contains original error info
        assert "DynamoDB error" in str(exc_info.value.original_error)

    @settings(max_examples=100)
    @given(
        group_id=group_id_strategy,
        group_name=group_name_strategy,
        tenant_id=tenant_id_strategy,
        user_id=user_id_strategy,
    )
    def test_successful_creation_no_rollback(
        self,
        group_id: str,
        group_name: str,
        tenant_id: str,
        user_id: str,
    ) -> None:
        """Successful creation does not trigger rollback.

        Property: For any successful group creation, the Cognito delete
        operation SHALL NOT be called.
        """
        from groups.cognito_client import CognitoGroupsClient
        from groups.models import CreateGroupRequest, GroupMetadata
        from groups.repository import GroupsRepository
        from groups.service import GroupsService

        # Mock Cognito client - succeeds
        mock_cognito = MagicMock(spec=CognitoGroupsClient)
        mock_cognito.create_group.return_value = {"Group": {"GroupName": group_id}}

        # Mock repository - succeeds
        mock_repo = MagicMock(spec=GroupsRepository)
        mock_repo.tenant_id = tenant_id
        mock_repo.create_group.return_value = GroupMetadata(
            tenant_id=tenant_id,
            id=group_id,
            name=group_name,
            created_at="2024-01-01T00:00:00Z",
            created_by=user_id,
            updated_at="2024-01-01T00:00:00Z",
            updated_by=user_id,
        )

        # Mock event publisher
        mock_events = MagicMock()

        service = GroupsService(
            repository=mock_repo,
            cognito_client=mock_cognito,
            event_publisher=mock_events,
        )

        request = CreateGroupRequest(
            id=group_id,
            name=group_name,
        )

        result = service.create_group(request, user_id)

        # Verify no rollback occurred
        mock_cognito.delete_group.assert_not_called()
        assert result.id == group_id
        assert result.name == group_name

    @settings(max_examples=100)
    @given(
        group_id=group_id_strategy,
        member_user_id=user_id_strategy,
        tenant_id=tenant_id_strategy,
        added_by=user_id_strategy,
    )
    def test_member_addition_rollback_on_dynamodb_failure(
        self,
        group_id: str,
        member_user_id: str,
        tenant_id: str,
        added_by: str,
    ) -> None:
        """If DynamoDB fails after Cognito member add, membership is removed.

        Property: For any member addition where DynamoDB fails after Cognito
        succeeds, the system SHALL rollback by removing the user from the
        Cognito group.
        """
        from groups.cognito_client import CognitoGroupsClient
        from groups.models import GroupMetadata
        from groups.repository import GroupsRepository
        from groups.service import GroupsService

        # Mock Cognito client - succeeds
        mock_cognito = MagicMock(spec=CognitoGroupsClient)
        mock_cognito.add_user_to_group.return_value = None
        mock_cognito.remove_user_from_group.return_value = None

        # Mock repository - get_group succeeds, add_member fails
        mock_repo = MagicMock(spec=GroupsRepository)
        mock_repo.tenant_id = tenant_id
        mock_repo.get_group.return_value = GroupMetadata(
            tenant_id=tenant_id,
            id=group_id,
            name="Test Group",
        )
        mock_repo.add_member.side_effect = Exception("DynamoDB error")

        # Mock event publisher
        mock_events = MagicMock()

        service = GroupsService(
            repository=mock_repo,
            cognito_client=mock_cognito,
            event_publisher=mock_events,
        )

        # Should raise the original exception after rollback
        with pytest.raises(Exception, match="DynamoDB error"):
            service.add_member(group_id, member_user_id, added_by)

        # Verify Cognito membership was added then removed (rollback)
        mock_cognito.add_user_to_group.assert_called_once_with(group_id, member_user_id)
        mock_cognito.remove_user_from_group.assert_called_once_with(group_id, member_user_id)

    @settings(max_examples=100)
    @given(
        group_id=group_id_strategy,
        member_user_id=user_id_strategy,
        tenant_id=tenant_id_strategy,
        added_by=user_id_strategy,
    )
    def test_member_rollback_failed_error(
        self,
        group_id: str,
        member_user_id: str,
        tenant_id: str,
        added_by: str,
    ) -> None:
        """If member rollback fails, RollbackFailedError is raised.

        Property: For any member addition where both DynamoDB and rollback fail,
        the system SHALL raise RollbackFailedError.
        """
        from groups.cognito_client import CognitoGroupsClient
        from groups.models import GroupMetadata
        from groups.repository import GroupsRepository
        from groups.service import GroupsService

        # Mock Cognito client - add succeeds, remove fails
        mock_cognito = MagicMock(spec=CognitoGroupsClient)
        mock_cognito.add_user_to_group.return_value = None
        mock_cognito.remove_user_from_group.side_effect = Exception("Cognito rollback failed")

        # Mock repository - get_group succeeds, add_member fails
        mock_repo = MagicMock(spec=GroupsRepository)
        mock_repo.tenant_id = tenant_id
        mock_repo.get_group.return_value = GroupMetadata(
            tenant_id=tenant_id,
            id=group_id,
            name="Test Group",
        )
        mock_repo.add_member.side_effect = Exception("DynamoDB error")

        # Mock event publisher
        mock_events = MagicMock()

        service = GroupsService(
            repository=mock_repo,
            cognito_client=mock_cognito,
            event_publisher=mock_events,
        )

        # Should raise RollbackFailedError
        with pytest.raises(RollbackFailedError) as exc_info:
            service.add_member(group_id, member_user_id, added_by)

        assert "DynamoDB error" in str(exc_info.value.original_error)


class TestDualStoreConsistencyInvariants:
    """Additional invariant tests for dual-store consistency."""

    @settings(max_examples=50)
    @given(
        group_id=group_id_strategy,
        tenant_id=tenant_id_strategy,
    )
    def test_cognito_conflict_does_not_create_dynamodb_record(
        self,
        group_id: str,
        tenant_id: str,
    ) -> None:
        """If Cognito creation fails with conflict, DynamoDB is not touched.

        Property: For any group creation where Cognito fails with ConflictError,
        the DynamoDB create operation SHALL NOT be called.
        """
        from groups.cognito_client import CognitoGroupsClient
        from groups.models import CreateGroupRequest
        from groups.repository import GroupsRepository
        from groups.service import GroupsService

        # Mock Cognito client - fails with conflict
        mock_cognito = MagicMock(spec=CognitoGroupsClient)
        mock_cognito.create_group.side_effect = ConflictError(f"Group '{group_id}' already exists")

        # Mock repository
        mock_repo = MagicMock(spec=GroupsRepository)
        mock_repo.tenant_id = tenant_id

        # Mock event publisher
        mock_events = MagicMock()

        service = GroupsService(
            repository=mock_repo,
            cognito_client=mock_cognito,
            event_publisher=mock_events,
        )

        request = CreateGroupRequest(
            id=group_id,
            name="Test Group",
        )

        with pytest.raises(ConflictError):
            service.create_group(request, "user-123")

        # DynamoDB should never be called
        mock_repo.create_group.assert_not_called()
