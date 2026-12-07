"""Unit tests for composable index template create-or-update."""

import json
from unittest.mock import MagicMock

import pytest

from constructs.data.opensearch.provisioner.templates import (
    create_or_update_index_template,
)


@pytest.fixture()
def mock_client():
    """Return an OpenSearch client mock with transport.perform_request.

    ``create_or_update_index_template`` reads the live template before writing,
    so the GET must return a well-formed "no such template" response. A bare
    MagicMock would look like an existing template and take the skip path.
    """
    client = MagicMock()
    client.transport = MagicMock()
    client.transport.perform_request.return_value = {"index_templates": []}
    return client


@pytest.fixture()
def sample_template_body():
    """Minimal index template body for testing."""
    return {
        "index_patterns": ["activity-logs-*"],
        "template": {
            "settings": {
                "number_of_shards": 1,
                "number_of_replicas": 1,
                "index.plugins.index_state_management.rollover_alias": "activity-logs-write",
                "index.codec": "zstd_no_dict",
                "index.refresh_interval": "30s",
            },
            "mappings": {
                "dynamic": "strict",
                "properties": {},
            },
        },
        "priority": 200,
    }


class TestIdempotentPut:
    """Tests for the idempotent PUT /_index_template/{name}."""

    def test_puts_template_with_correct_url(self, mock_client, sample_template_body):
        """PUT is sent to /_index_template/{name}."""
        create_or_update_index_template(mock_client, "activity-logs-template", sample_template_body)

        mock_client.transport.perform_request.assert_any_call(
            "PUT",
            "/_index_template/activity-logs-template",
            body=json.dumps(sample_template_body),
        )

    def test_body_serialized_as_json(self, mock_client, sample_template_body):
        """The body kwarg must be the JSON-serialized template body."""
        mock_client.transport.perform_request.return_value = None

        create_or_update_index_template(mock_client, "tpl", sample_template_body)

        put_body = mock_client.transport.perform_request.call_args.kwargs["body"]
        assert json.loads(put_body) == sample_template_body

    def test_does_not_raise_on_success(self, mock_client, sample_template_body):
        """Function completes without raising when PUT succeeds."""
        mock_client.transport.perform_request.return_value = None

        create_or_update_index_template(mock_client, "tpl", sample_template_body)

    def test_uses_put_method(self, mock_client, sample_template_body):
        """The HTTP method must be PUT (not POST)."""
        mock_client.transport.perform_request.return_value = None

        create_or_update_index_template(mock_client, "tpl", sample_template_body)

        method = mock_client.transport.perform_request.call_args.args[0]
        assert method == "PUT"

    def test_exactly_one_write_request_made(self, mock_client, sample_template_body):
        """Exactly one PUT is issued; the preceding GET is a read, not a write."""
        create_or_update_index_template(mock_client, "tpl", sample_template_body)

        calls = mock_client.transport.perform_request.call_args_list
        methods = [c.args[0] for c in calls]
        assert methods == ["GET", "PUT"]
        assert methods.count("PUT") == 1

    def test_propagates_exception_on_failure(self, mock_client, sample_template_body):
        """If PUT raises, the exception propagates to the caller."""
        mock_client.transport.perform_request.side_effect = Exception("cluster unavailable")

        with pytest.raises(Exception, match="cluster unavailable"):
            create_or_update_index_template(mock_client, "tpl", sample_template_body)

    def test_template_name_in_url_path(self, mock_client, sample_template_body):
        """The template name is correctly interpolated into the URL path."""
        mock_client.transport.perform_request.return_value = None

        create_or_update_index_template(mock_client, "audit-logs-template", sample_template_body)

        url = mock_client.transport.perform_request.call_args.args[1]
        assert url == "/_index_template/audit-logs-template"


class TestTemplateBody:
    """Templates arrive as `body_json`; a rollback can still replay the legacy `body`."""

    def test_body_json_is_parsed_with_its_types(self):
        from constructs.data.opensearch.provisioner.templates import template_body

        body = template_body(
            {"name": "t", "body_json": '{"template": {"mappings": {"x": {"dimension": 1024}}}}'}
        )
        assert body["template"]["mappings"]["x"]["dimension"] == 1024

    def test_legacy_body_is_still_honoured(self):
        from constructs.data.opensearch.provisioner.templates import template_body

        assert template_body({"name": "t", "body": {"priority": "100"}}) == {"priority": "100"}

    def test_missing_body_is_empty(self):
        from constructs.data.opensearch.provisioner.templates import template_body

        assert template_body({"name": "t"}) == {}
