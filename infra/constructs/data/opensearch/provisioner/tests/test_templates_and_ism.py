"""Tests for template and ISM-policy skip-when-already-configured behavior."""

import json
from unittest.mock import MagicMock

from opensearchpy.exceptions import NotFoundError

from constructs.data.opensearch.provisioner.ism_policies import create_or_update_ism_policy
from constructs.data.opensearch.provisioner.templates import create_or_update_index_template

_TEMPLATE_BODY = {
    "index_patterns": ["activity-logs-*"],
    "template": {"settings": {"number_of_shards": 1}},
}


class TestCreateOrUpdateIndexTemplate:
    def test_creates_when_absent(self):
        client = MagicMock()
        client.transport.perform_request.side_effect = [
            NotFoundError(404, "not_found", {}),
            {"acknowledged": True},
        ]

        result = create_or_update_index_template(client, "tpl", _TEMPLATE_BODY)

        assert result == "created"
        put_call = client.transport.perform_request.call_args_list[1]
        assert put_call.args == ("PUT", "/_index_template/tpl")
        assert put_call.kwargs == {"body": json.dumps(_TEMPLATE_BODY)}

    def test_skips_when_live_template_matches(self):
        client = MagicMock()
        client.transport.perform_request.return_value = {
            "index_templates": [
                {
                    "name": "tpl",
                    "index_template": {
                        "index_patterns": ["activity-logs-*"],
                        # OpenSearch normalizes settings values to strings.
                        "template": {"settings": {"number_of_shards": "1"}},
                        "composed_of": [],
                    },
                }
            ]
        }

        result = create_or_update_index_template(client, "tpl", _TEMPLATE_BODY)

        assert result == "unchanged"
        client.transport.perform_request.assert_called_once_with("GET", "/_index_template/tpl")

    def test_updates_when_live_template_drifts(self):
        client = MagicMock()
        client.transport.perform_request.side_effect = [
            {
                "index_templates": [
                    {
                        "name": "tpl",
                        "index_template": {
                            "index_patterns": ["old-pattern-*"],
                            "template": {"settings": {"number_of_shards": "1"}},
                        },
                    }
                ]
            },
            {"acknowledged": True},
        ]

        result = create_or_update_index_template(client, "tpl", _TEMPLATE_BODY)

        assert result == "updated"
        assert client.transport.perform_request.call_count == 2

    def test_read_failure_falls_through_to_upsert(self):
        """A comparison-read hiccup must never break the idempotent PUT path."""
        client = MagicMock()
        client.transport.perform_request.side_effect = [
            RuntimeError("boom"),
            {"acknowledged": True},
        ]

        result = create_or_update_index_template(client, "tpl", _TEMPLATE_BODY)

        assert result == "created"
        assert client.transport.perform_request.call_count == 2


class TestCreateOrUpdateIsmPolicy:
    POLICY = {"policy": {"default_state": "hot", "states": []}}

    def test_creates_when_absent(self):
        client = MagicMock()
        client.transport.perform_request.side_effect = [
            NotFoundError(404, "not_found", {}),
            {"acknowledged": True},
        ]

        result = create_or_update_ism_policy(client, "p1", self.POLICY)

        assert result == "created"
        put_call = client.transport.perform_request.call_args_list[1]
        assert put_call.args == ("PUT", "/_plugins/_ism/policies/p1")

    def test_skips_when_live_policy_matches(self):
        client = MagicMock()
        client.transport.perform_request.return_value = {
            "_seq_no": 7,
            "_primary_term": 1,
            "policy": {
                "default_state": "hot",
                "states": [],
                "last_updated_time": 1234,  # server-added — ignored
            },
        }

        result = create_or_update_ism_policy(client, "p1", self.POLICY)

        assert result == "unchanged"
        client.transport.perform_request.assert_called_once()

    def test_updates_with_occ_when_policy_drifts(self):
        client = MagicMock()
        client.transport.perform_request.side_effect = [
            {"_seq_no": 7, "_primary_term": 1, "policy": {"default_state": "cold", "states": []}},
            {"acknowledged": True},
        ]

        result = create_or_update_ism_policy(client, "p1", self.POLICY)

        assert result == "updated"
        put_call = client.transport.perform_request.call_args_list[1]
        assert put_call.args == ("PUT", "/_plugins/_ism/policies/p1?if_seq_no=7&if_primary_term=1")
