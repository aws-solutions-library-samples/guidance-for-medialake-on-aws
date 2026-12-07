"""Tests for OpenSearch FGAC role and role-mapping helpers.

The upserts are read-compare-write: a GET establishes the live state, the
PUT is skipped when the desired state is already present, and the returned
result string ("created" / "updated" / "unchanged") feeds the run summary.
"""

import json
from unittest.mock import MagicMock

from opensearchpy.exceptions import NotFoundError

from constructs.data.opensearch.provisioner.roles import upsert_fgac_role, upsert_role_mapping

_ROLE_BODY = {
    "cluster_permissions": ["cluster_composite_ops"],
    "index_permissions": [{"index_patterns": ["idx-*"], "allowed_actions": ["read", "write"]}],
}


def _not_found() -> NotFoundError:
    return NotFoundError(404, "not_found", {})


class TestUpsertFgacRole:
    def test_creates_role_when_absent(self):
        client = MagicMock()
        client.transport.perform_request.side_effect = [_not_found(), {"status": "CREATED"}]

        result = upsert_fgac_role(client, "test-role", ["idx-*"], ["read", "write"])

        assert result == "created"
        put_call = client.transport.perform_request.call_args_list[1]
        assert put_call.args == ("PUT", "/_plugins/_security/api/roles/test-role")
        assert put_call.kwargs == {"body": json.dumps(_ROLE_BODY)}

    def test_skips_write_when_role_already_configured(self):
        """A re-invoked custom resource must not touch correct security config."""
        client = MagicMock()
        client.transport.perform_request.return_value = {
            "test-role": {
                "reserved": False,  # server-added field — ignored by comparison
                "cluster_permissions": ["cluster_composite_ops"],
                "index_permissions": [
                    {
                        "index_patterns": ["idx-*"],
                        "allowed_actions": ["read", "write"],
                        "fls": [],  # server-added field
                    }
                ],
            }
        }

        result = upsert_fgac_role(client, "test-role", ["idx-*"], ["read", "write"])

        assert result == "unchanged"
        client.transport.perform_request.assert_called_once_with(
            "GET", "/_plugins/_security/api/roles/test-role"
        )

    def test_updates_role_when_permissions_drift(self):
        client = MagicMock()
        client.transport.perform_request.side_effect = [
            {
                "test-role": {
                    "cluster_permissions": ["cluster_composite_ops"],
                    "index_permissions": [
                        {"index_patterns": ["idx-*"], "allowed_actions": ["read"]}
                    ],
                }
            },
            {"status": "OK"},
        ]

        result = upsert_fgac_role(client, "test-role", ["idx-*"], ["read", "write"])

        assert result == "updated"
        assert client.transport.perform_request.call_count == 2

    def test_custom_cluster_permissions_in_body(self):
        client = MagicMock()
        client.transport.perform_request.side_effect = [_not_found(), {"status": "CREATED"}]

        upsert_fgac_role(
            client, "console", ["*"], ["read"], ["cluster_composite_ops", "cluster_monitor"]
        )

        put_body = json.loads(client.transport.perform_request.call_args_list[1].kwargs["body"])
        assert put_body["cluster_permissions"] == ["cluster_composite_ops", "cluster_monitor"]

    def test_read_only_patterns_add_second_index_permissions_entry(self):
        """read_only_index_patterns → a second entry with allowed_actions=["read"] ONLY.

        The cross-domain grant: the entities category reads assets-*
        for its read-plane projections without gaining write access.
        """
        client = MagicMock()
        client.transport.perform_request.side_effect = [_not_found(), {"status": "CREATED"}]

        upsert_fgac_role(
            client,
            "entities",
            ["entities-*"],
            ["create_index", "write", "read"],
            None,
            ["assets-*"],
        )

        put_body = json.loads(client.transport.perform_request.call_args_list[1].kwargs["body"])
        assert put_body["index_permissions"] == [
            {
                "index_patterns": ["entities-*"],
                "allowed_actions": ["create_index", "write", "read"],
            },
            {"index_patterns": ["assets-*"], "allowed_actions": ["read"]},
        ]

    def test_adding_read_only_patterns_converges_existing_role(self):
        """A live role with only the primary entry gets rewritten (length differs)."""
        client = MagicMock()
        client.transport.perform_request.side_effect = [
            {
                "entities": {
                    "cluster_permissions": ["cluster_composite_ops"],
                    "index_permissions": [
                        {
                            "index_patterns": ["entities-*"],
                            "allowed_actions": ["create_index", "write", "read"],
                        }
                    ],
                }
            },
            {"status": "OK"},
        ]

        result = upsert_fgac_role(
            client,
            "entities",
            ["entities-*"],
            ["create_index", "write", "read"],
            None,
            ["assets-*"],
        )

        assert result == "updated"


class TestUpsertRoleMapping:
    ARNS = ["arn:aws:iam::123456789012:role/MyRole"]  # noqa

    def test_creates_mapping_when_absent(self):
        client = MagicMock()
        client.transport.perform_request.side_effect = [_not_found(), {"status": "CREATED"}]

        result = upsert_role_mapping(client, "test-role", self.ARNS)

        assert result == "created"
        put_call = client.transport.perform_request.call_args_list[1]
        assert put_call.args == ("PUT", "/_plugins/_security/api/rolesmapping/test-role")
        assert put_call.kwargs == {"body": json.dumps({"backend_roles": self.ARNS})}

    def test_skips_write_when_mapping_matches(self):
        client = MagicMock()
        client.transport.perform_request.return_value = {
            "test-role": {"backend_roles": list(self.ARNS), "hosts": [], "users": []}
        }

        result = upsert_role_mapping(client, "test-role", self.ARNS)

        assert result == "unchanged"
        client.transport.perform_request.assert_called_once_with(
            "GET", "/_plugins/_security/api/rolesmapping/test-role"
        )

    def test_rewrites_mapping_when_stale_arn_present(self):
        """PUT replaces wholesale — stale extras must trigger convergence."""
        client = MagicMock()
        client.transport.perform_request.side_effect = [
            {
                "test-role": {
                    "backend_roles": [*self.ARNS, "arn:aws:iam::123456789012:role/Stale"]  # noqa
                }
            },
            {"status": "OK"},
        ]

        result = upsert_role_mapping(client, "test-role", self.ARNS)

        assert result == "updated"
        put_body = json.loads(client.transport.perform_request.call_args_list[1].kwargs["body"])
        assert put_body == {"backend_roles": self.ARNS}
