"""Unit tests for handler 5-step orchestration."""

from unittest.mock import MagicMock, patch

import pytest

# The provisioner's flat sibling imports, and the crhelper / requests_aws4auth
# stubs they need, are set up once in this directory's conftest — including the
# cleanup that keeps those bare names out of the rest of the session.
from constructs.data.opensearch.provisioner.handler import (  # noqa: E402
    create_or_update,
    handler,
)
from constructs.data.opensearch.provisioner.tests._fakes import (  # noqa: E402
    FakeLambdaContext,
)

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture()
def mock_client():
    """Return a MagicMock standing in for the OpenSearch client.

    ``cluster.health()`` must report a usable status: the handler calls
    ``wait_for_cluster_ready`` before provisioning, and a bare MagicMock returns
    another MagicMock, which is never "green"/"yellow" — so the readiness loop
    retried until its deadline expired.
    """
    client = MagicMock()
    client.cluster.health.return_value = {"status": "green"}
    return client


@pytest.fixture()
def _patch_get_client(mock_client):
    """Patch ``_get_client`` so no real OpenSearch connection is attempted."""
    with patch(
        "constructs.data.opensearch.provisioner.handler._get_client",
        return_value=mock_client,
    ):
        yield


@pytest.fixture()
def full_event():
    """CloudFormation event with all 5 payload sections populated."""
    return {
        "RequestType": "Create",
        "ResourceProperties": {
            "ism_policies": [
                {"id": "activity-logs-policy", "body": {"policy": {}}},
                {"id": "audit-logs-policy", "body": {"policy": {}}},
            ],
            "templates": [
                {"name": "activity-logs-template", "body": {"index_patterns": ["activity-logs-*"]}},
            ],
            "rollover_indices": [
                {
                    "name": "activity-logs-000001",
                    "alias_write": "activity-logs-write",
                    "alias_read": "activity-logs-read",
                },
            ],
            "indices": [
                {"name": "assets-0001"},
            ],
            "categories": [
                {
                    "name": "activity-audit",
                    "index_patterns": ["activity-*", "audit-*"],
                    "allowed_actions": ["crud"],
                    "lambda_role_arns": ["arn:aws:iam::123456789012:role/test"],  # noqa
                },
            ],
        },
    }


@pytest.fixture()
def legacy_event():
    """CloudFormation event without the new ISM/template/rollover keys."""
    return {
        "RequestType": "Create",
        "ResourceProperties": {
            "indices": [
                {"name": "assets-0001"},
            ],
            "categories": [
                {
                    "name": "activity-audit",
                    "index_patterns": ["activity-*", "audit-*"],
                    "allowed_actions": ["crud"],
                    "lambda_role_arns": ["arn:aws:iam::123456789012:role/test"],  # noqa
                },
            ],
        },
    }


@pytest.fixture()
def delete_event():
    """CloudFormation delete event."""
    return {
        "RequestType": "Delete",
        "ResourceProperties": {},
    }


# ---------------------------------------------------------------------------
# Tests — Full 5-step execution order
# ---------------------------------------------------------------------------


@pytest.mark.usefixtures("_patch_get_client")
class TestFiveStepOrchestration:
    """Verify all 5 steps execute in the correct dependency order."""

    def test_all_five_steps_called_in_order(self, mock_client, full_event):
        """Each provisioner function is called for every item in the payload."""
        with (
            patch(
                "constructs.data.opensearch.provisioner.handler.create_or_update_ism_policy"
            ) as mock_ism,
            patch(
                "constructs.data.opensearch.provisioner.handler.create_or_update_index_template"
            ) as mock_tpl,
            patch(
                "constructs.data.opensearch.provisioner.handler.create_rollover_index"
            ) as mock_roll,
            patch(
                "constructs.data.opensearch.provisioner.handler.create_index_if_not_exists"
            ) as mock_idx,
            patch("constructs.data.opensearch.provisioner.handler.upsert_fgac_role") as mock_role,
            patch(
                "constructs.data.opensearch.provisioner.handler.upsert_role_mapping"
            ) as mock_mapping,
        ):
            result = create_or_update(full_event, FakeLambdaContext())

            # ISM policies
            assert mock_ism.call_count == 2
            mock_ism.assert_any_call(mock_client, "activity-logs-policy", {"policy": {}})
            mock_ism.assert_any_call(mock_client, "audit-logs-policy", {"policy": {}})

            # Index templates
            mock_tpl.assert_called_once_with(
                mock_client,
                "activity-logs-template",
                {"index_patterns": ["activity-logs-*"]},
            )

            # Rollover indexes
            mock_roll.assert_called_once_with(
                mock_client,
                "activity-logs-000001",
                "activity-logs-write",
                "activity-logs-read",
                None,
            )

            # Regular indexes
            mock_idx.assert_called_once_with(mock_client, "assets-0001", None)

            # FGAC roles + mappings
            mock_role.assert_called_once_with(
                mock_client,
                "activity-audit",
                ["activity-*", "audit-*"],
                ["crud"],
                None,
                None,
                None,
                None,
            )
            mock_mapping.assert_called_once_with(
                mock_client,
                "activity-audit",
                ["arn:aws:iam::123456789012:role/test"],  # noqa
            )

            assert result == "opensearch-provisioner-v2"

    def test_execution_order_is_strict(self, mock_client, full_event):
        """Steps must execute in dependency order: ISM → templates → rollover → indices → FGAC."""
        call_order = []

        with (
            patch(
                "constructs.data.opensearch.provisioner.handler.create_or_update_ism_policy",
                side_effect=lambda *a: call_order.append("ism"),
            ),
            patch(
                "constructs.data.opensearch.provisioner.handler.create_or_update_index_template",
                side_effect=lambda *a: call_order.append("template"),
            ),
            patch(
                "constructs.data.opensearch.provisioner.handler.create_rollover_index",
                side_effect=lambda *a: call_order.append("rollover"),
            ),
            patch(
                "constructs.data.opensearch.provisioner.handler.create_index_if_not_exists",
                side_effect=lambda *a: call_order.append("index"),
            ),
            patch(
                "constructs.data.opensearch.provisioner.handler.upsert_fgac_role",
                side_effect=lambda *a: call_order.append("fgac_role"),
            ),
            patch(
                "constructs.data.opensearch.provisioner.handler.upsert_role_mapping",
                side_effect=lambda *a: call_order.append("fgac_mapping"),
            ),
        ):
            create_or_update(full_event, FakeLambdaContext())

        # 2 ISM policies, 1 template, 1 rollover, 1 index, 1 role + 1 mapping
        assert call_order == [
            "ism",
            "ism",
            "template",
            "rollover",
            "index",
            "fgac_role",
            "fgac_mapping",
        ]


# ---------------------------------------------------------------------------
# Tests — Physical resource ID
# ---------------------------------------------------------------------------


@pytest.mark.usefixtures("_patch_get_client")
class TestPhysicalResourceId:
    """Verify the physical resource ID returned by the handler."""

    def test_returns_opensearch_provisioner_v2(self, full_event):
        """create_or_update must return 'opensearch-provisioner-v2'."""
        with (
            patch("constructs.data.opensearch.provisioner.handler.create_or_update_ism_policy"),
            patch("constructs.data.opensearch.provisioner.handler.create_or_update_index_template"),
            patch("constructs.data.opensearch.provisioner.handler.create_rollover_index"),
            patch("constructs.data.opensearch.provisioner.handler.create_index_if_not_exists"),
            patch("constructs.data.opensearch.provisioner.handler.upsert_fgac_role"),
            patch("constructs.data.opensearch.provisioner.handler.upsert_role_mapping"),
        ):
            result = create_or_update(full_event, FakeLambdaContext())

        assert result == "opensearch-provisioner-v2"

    def test_returns_v2_even_with_empty_payload(self):
        """Physical resource ID is constant regardless of payload content."""
        event = {"RequestType": "Create", "ResourceProperties": {}}
        with (
            patch("constructs.data.opensearch.provisioner.handler.create_or_update_ism_policy"),
            patch("constructs.data.opensearch.provisioner.handler.create_or_update_index_template"),
            patch("constructs.data.opensearch.provisioner.handler.create_rollover_index"),
            patch("constructs.data.opensearch.provisioner.handler.create_index_if_not_exists"),
            patch("constructs.data.opensearch.provisioner.handler.upsert_fgac_role"),
            patch("constructs.data.opensearch.provisioner.handler.upsert_role_mapping"),
        ):
            result = create_or_update(event, FakeLambdaContext())

        assert result == "opensearch-provisioner-v2"


# ---------------------------------------------------------------------------
# Tests — Backward compatibility
# ---------------------------------------------------------------------------


@pytest.mark.usefixtures("_patch_get_client")
class TestBackwardCompatibility:
    """Verify handler works with legacy payloads missing new keys."""

    def test_legacy_payload_without_ism_policies(self, mock_client, legacy_event):
        """Missing ism_policies key should not cause errors."""
        with (
            patch(
                "constructs.data.opensearch.provisioner.handler.create_or_update_ism_policy"
            ) as mock_ism,
            patch(
                "constructs.data.opensearch.provisioner.handler.create_or_update_index_template"
            ) as mock_tpl,
            patch(
                "constructs.data.opensearch.provisioner.handler.create_rollover_index"
            ) as mock_roll,
            patch(
                "constructs.data.opensearch.provisioner.handler.create_index_if_not_exists"
            ) as mock_idx,
            patch("constructs.data.opensearch.provisioner.handler.upsert_fgac_role"),
            patch("constructs.data.opensearch.provisioner.handler.upsert_role_mapping"),
        ):
            result = create_or_update(legacy_event, FakeLambdaContext())

        mock_ism.assert_not_called()
        mock_tpl.assert_not_called()
        mock_roll.assert_not_called()
        assert mock_idx.call_count == 1
        assert result == "opensearch-provisioner-v2"

    def test_legacy_payload_without_templates(self, mock_client):
        """Missing templates key should not cause errors."""
        event = {
            "RequestType": "Create",
            "ResourceProperties": {
                "ism_policies": [{"id": "p1", "body": {}}],
                "indices": [{"name": "idx-0001"}],
                "categories": [],
            },
        }
        with (
            patch(
                "constructs.data.opensearch.provisioner.handler.create_or_update_ism_policy"
            ) as mock_ism,
            patch(
                "constructs.data.opensearch.provisioner.handler.create_or_update_index_template"
            ) as mock_tpl,
            patch(
                "constructs.data.opensearch.provisioner.handler.create_rollover_index"
            ) as mock_roll,
            patch("constructs.data.opensearch.provisioner.handler.create_index_if_not_exists"),
            patch("constructs.data.opensearch.provisioner.handler.upsert_fgac_role"),
            patch("constructs.data.opensearch.provisioner.handler.upsert_role_mapping"),
        ):
            result = create_or_update(event, FakeLambdaContext())

        assert mock_ism.call_count == 1
        mock_tpl.assert_not_called()
        mock_roll.assert_not_called()
        assert result == "opensearch-provisioner-v2"

    def test_legacy_payload_without_rollover_indices(self, mock_client):
        """Missing rollover_indices key should not cause errors."""
        event = {
            "RequestType": "Create",
            "ResourceProperties": {
                "templates": [{"name": "t1", "body": {}}],
                "indices": [],
                "categories": [],
            },
        }
        with (
            patch(
                "constructs.data.opensearch.provisioner.handler.create_or_update_ism_policy"
            ) as mock_ism,
            patch(
                "constructs.data.opensearch.provisioner.handler.create_or_update_index_template"
            ) as mock_tpl,
            patch(
                "constructs.data.opensearch.provisioner.handler.create_rollover_index"
            ) as mock_roll,
            patch("constructs.data.opensearch.provisioner.handler.create_index_if_not_exists"),
            patch("constructs.data.opensearch.provisioner.handler.upsert_fgac_role"),
            patch("constructs.data.opensearch.provisioner.handler.upsert_role_mapping"),
        ):
            result = create_or_update(event, FakeLambdaContext())

        mock_ism.assert_not_called()
        assert mock_tpl.call_count == 1
        mock_roll.assert_not_called()
        assert result == "opensearch-provisioner-v2"

    def test_completely_empty_resource_properties(self, mock_client):
        """Empty ResourceProperties should complete without errors."""
        event = {"RequestType": "Create", "ResourceProperties": {}}
        with (
            patch(
                "constructs.data.opensearch.provisioner.handler.create_or_update_ism_policy"
            ) as mock_ism,
            patch(
                "constructs.data.opensearch.provisioner.handler.create_or_update_index_template"
            ) as mock_tpl,
            patch(
                "constructs.data.opensearch.provisioner.handler.create_rollover_index"
            ) as mock_roll,
            patch(
                "constructs.data.opensearch.provisioner.handler.create_index_if_not_exists"
            ) as mock_idx,
            patch("constructs.data.opensearch.provisioner.handler.upsert_fgac_role") as mock_role,
            patch(
                "constructs.data.opensearch.provisioner.handler.upsert_role_mapping"
            ) as mock_mapping,
        ):
            result = create_or_update(event, FakeLambdaContext())

        mock_ism.assert_not_called()
        mock_tpl.assert_not_called()
        mock_roll.assert_not_called()
        mock_idx.assert_not_called()
        mock_role.assert_not_called()
        mock_mapping.assert_not_called()
        assert result == "opensearch-provisioner-v2"


# ---------------------------------------------------------------------------
# Tests — Delete event
# ---------------------------------------------------------------------------


class TestDeleteEvent:
    """Verify a Delete event is a no-op that performs no operations.


    Routed through ``handler`` rather than a ``delete`` entry point: the
    provisioner is now CDK Provider-framework native, so there is one onEvent
    handler that dispatches on ``RequestType`` instead of the crhelper-decorated
    ``@helper.delete`` function this suite was written against. The contract
    under test is unchanged — a Delete retains indices and roles and never
    touches OpenSearch — so both assertions are preserved against the new
    entry point.
    """

    def test_delete_returns_successfully(self, delete_event):
        """Delete handler should return without error."""
        result = handler(delete_event, FakeLambdaContext())
        # The framework owns the CloudFormation response; the handler returns
        # the physical id it wants preserved.
        assert result == {"PhysicalResourceId": "opensearch-provisioner-v2"}

    def test_delete_does_not_call_opensearch(self, delete_event):
        """Delete handler must not attempt any OpenSearch operations."""
        with patch("constructs.data.opensearch.provisioner.handler._get_client") as mock_get_client:
            handler(delete_event, FakeLambdaContext())
            mock_get_client.assert_not_called()
