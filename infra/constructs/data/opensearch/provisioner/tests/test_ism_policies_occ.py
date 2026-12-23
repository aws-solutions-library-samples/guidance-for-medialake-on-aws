"""Unit tests for ISM policy create-or-update with OCC."""

import json
from unittest.mock import MagicMock, call

import pytest

from constructs.data.opensearch.provisioner.ism_policies import (
    create_or_update_ism_policy,
)


@pytest.fixture()
def mock_client():
    """Return an OpenSearch client mock with transport.perform_request."""
    client = MagicMock()
    client.transport = MagicMock()
    return client


@pytest.fixture()
def sample_policy_body():
    """Minimal ISM policy body for testing."""
    return {
        "policy": {
            "description": "test policy",
            "default_state": "hot",
            "states": [
                {
                    "name": "hot",
                    "actions": [{"rollover": {"min_index_age": "90d"}}],
                    "transitions": [],
                }
            ],
        }
    }


class TestCreatePath:
    """Tests for the create path — GET raises (404), PUT without OCC."""

    def test_creates_policy_when_get_raises_exception(self, mock_client, sample_policy_body):
        """When GET raises (404), the except block creates the policy."""
        mock_client.transport.perform_request.side_effect = [
            Exception("404 Not Found"),  # GET raises
            None,  # except-block PUT succeeds
        ]

        create_or_update_ism_policy(mock_client, "test-policy", sample_policy_body)

        calls = mock_client.transport.perform_request.call_args_list
        assert len(calls) == 2
        # GET attempt
        assert calls[0] == call("GET", "/_plugins/_ism/policies/test-policy")
        # Create PUT — no OCC query params
        assert calls[1] == call(
            "PUT",
            "/_plugins/_ism/policies/test-policy",
            body=json.dumps(sample_policy_body),
        )

    def test_create_put_url_has_no_occ_query_string(self, mock_client, sample_policy_body):
        """The create-path PUT must not include if_seq_no or if_primary_term."""
        mock_client.transport.perform_request.side_effect = [
            Exception("not found"),
            None,
        ]

        create_or_update_ism_policy(mock_client, "new-policy", sample_policy_body)

        put_url = mock_client.transport.perform_request.call_args_list[1].args[1]
        assert "if_seq_no" not in put_url
        assert "if_primary_term" not in put_url


class TestUpdatePath:
    """Tests for the update path — GET returns 200 with OCC tokens, PUT with OCC."""

    def test_updates_policy_with_occ_tokens(self, mock_client, sample_policy_body):
        """When GET succeeds, PUT includes seq_no and primary_term."""
        mock_client.transport.perform_request.side_effect = [
            {"_seq_no": 7, "_primary_term": 1},  # GET returns existing
            None,  # PUT with OCC succeeds
        ]

        create_or_update_ism_policy(mock_client, "existing-policy", sample_policy_body)

        calls = mock_client.transport.perform_request.call_args_list
        assert len(calls) == 2
        # GET
        assert calls[0] == call("GET", "/_plugins/_ism/policies/existing-policy")
        # PUT with OCC
        assert calls[1] == call(
            "PUT",
            "/_plugins/_ism/policies/existing-policy?if_seq_no=7&if_primary_term=1",
            body=json.dumps(sample_policy_body),
        )

    def test_update_put_url_contains_occ_params(self, mock_client, sample_policy_body):
        """The update-path PUT URL must contain both OCC query params."""
        mock_client.transport.perform_request.side_effect = [
            {"_seq_no": 42, "_primary_term": 3},
            None,
        ]

        create_or_update_ism_policy(mock_client, "p1", sample_policy_body)

        put_url = mock_client.transport.perform_request.call_args_list[1].args[1]
        assert "if_seq_no=42" in put_url
        assert "if_primary_term=3" in put_url

    def test_policy_body_serialized_as_json(self, mock_client, sample_policy_body):
        """The body kwarg must be the JSON-serialized policy body."""
        mock_client.transport.perform_request.side_effect = [
            {"_seq_no": 0, "_primary_term": 1},
            None,
        ]

        create_or_update_ism_policy(mock_client, "p1", sample_policy_body)

        put_body = mock_client.transport.perform_request.call_args_list[1].kwargs["body"]
        assert json.loads(put_body) == sample_policy_body


class TestOccConflict:
    """Tests for OCC conflict — PUT with OCC raises, falls through to except block."""

    def test_occ_conflict_falls_through_to_create_put(self, mock_client, sample_policy_body):
        """When the OCC PUT raises (409 conflict), the except block retries without OCC."""
        mock_client.transport.perform_request.side_effect = [
            {"_seq_no": 5, "_primary_term": 2},  # GET succeeds
            Exception("409 version_conflict"),  # OCC PUT raises
            None,  # except-block PUT succeeds
        ]

        create_or_update_ism_policy(mock_client, "conflict-policy", sample_policy_body)

        calls = mock_client.transport.perform_request.call_args_list
        assert len(calls) == 3
        # 1. GET
        assert calls[0] == call("GET", "/_plugins/_ism/policies/conflict-policy")
        # 2. OCC PUT (failed)
        assert "if_seq_no=5" in calls[1].args[1]
        # 3. Fallback PUT without OCC
        assert calls[2] == call(
            "PUT",
            "/_plugins/_ism/policies/conflict-policy",
            body=json.dumps(sample_policy_body),
        )

    def test_occ_conflict_fallback_has_no_occ_params(self, mock_client, sample_policy_body):
        """The fallback PUT after OCC conflict must not include OCC query params."""
        mock_client.transport.perform_request.side_effect = [
            {"_seq_no": 10, "_primary_term": 1},
            Exception("conflict"),
            None,
        ]

        create_or_update_ism_policy(mock_client, "p1", sample_policy_body)

        fallback_url = mock_client.transport.perform_request.call_args_list[2].args[1]
        assert "if_seq_no" not in fallback_url
        assert "if_primary_term" not in fallback_url

    def test_raises_when_both_puts_fail(self, mock_client, sample_policy_body):
        """If the except-block PUT also fails, the exception propagates."""
        mock_client.transport.perform_request.side_effect = [
            {"_seq_no": 1, "_primary_term": 1},
            Exception("409 conflict"),
            Exception("cluster unavailable"),
        ]

        with pytest.raises(Exception, match="cluster unavailable"):
            create_or_update_ism_policy(mock_client, "p1", sample_policy_body)
