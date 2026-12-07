"""Mapping-drift detection on the ``ml-templates`` index.

Before this test, nothing could have caught the bug it covers.
``ml-templates`` had ``required_integrations`` mapped as ``text`` while
``INDEX_BODY`` declares it ``keyword``. Every catalog listing runs a terms
aggregation over the facet axes, OpenSearch refuses to aggregate a text field, so
EVERY request 400ed into the degraded listing — permanently, in an environment
where nothing else was wrong and the only log line was a message with no
exception attached.

``ensure_index`` could not have prevented it: the index existed, so it returned
early. A mapping is fixed at creation, so an index created before a field was
added — or auto-created once while dynamic mapping was still on — keeps the wrong
type for as long as it lives.

"""

from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import MagicMock

_src = str(Path(__file__).resolve().parents[3] / "src")
if _src not in sys.path:
    sys.path.insert(0, _src)

from templates.infra.search_gateway import INDEX_BODY, TemplatesSearchGateway  # noqa: E402

INDEX = "ml-templates"


def _gateway(live_properties: dict) -> tuple[TemplatesSearchGateway, MagicMock]:
    client = MagicMock()
    client.indices.get_mapping.return_value = {INDEX: {"mappings": {"properties": live_properties}}}
    return TemplatesSearchGateway(index_name=INDEX, client=client), client


def _declared_keywords() -> list[str]:
    return sorted(
        name
        for name, spec in INDEX_BODY["mappings"]["properties"].items()
        if spec.get("type") == "keyword"
    )


class TestDriftedAggregatableFields:
    def test_a_matching_mapping_reports_no_drift(self):
        live = {name: {"type": "keyword"} for name in _declared_keywords()}
        gateway, _ = _gateway(live)
        assert gateway.drifted_aggregatable_fields() == []

    def test_the_live_failure_is_detected(self):
        """``required_integrations`` as text — the exact shape that 400ed."""
        live = {name: {"type": "keyword"} for name in _declared_keywords()}
        live["required_integrations"] = {"type": "text"}
        gateway, _ = _gateway(live)
        assert gateway.drifted_aggregatable_fields() == ["required_integrations"]

    def test_every_declared_keyword_is_checked_not_just_one(self):
        """A whitelist of one field would have closed this bug and not the next."""
        live = {name: {"type": "text"} for name in _declared_keywords()}
        gateway, _ = _gateway(live)
        assert gateway.drifted_aggregatable_fields() == _declared_keywords()

    def test_an_absent_field_is_not_drift(self):
        """A field the live index has never seen is mapped on first write, so
        reporting it would make every fresh index look broken."""
        gateway, _ = _gateway({})
        assert gateway.drifted_aggregatable_fields() == []

    def test_a_text_field_declared_as_text_is_not_drift(self):
        """``name`` is deliberately text with a keyword subfield for the sort."""
        assert INDEX_BODY["mappings"]["properties"]["name"]["type"] == "text"
        live = {name: {"type": "keyword"} for name in _declared_keywords()}
        live["name"] = {"type": "text", "fields": {"keyword": {"type": "keyword"}}}
        gateway, _ = _gateway(live)
        assert gateway.drifted_aggregatable_fields() == []

    def test_an_unreadable_mapping_reports_nothing_rather_than_raising(self):
        """This runs on the projector's cold-start path. A drift CHECK that can
        take down the writer would be worse than the drift it looks for."""
        from opensearchpy.exceptions import OpenSearchException

        client = MagicMock()
        client.indices.get_mapping.side_effect = OpenSearchException("boom")
        gateway = TemplatesSearchGateway(index_name=INDEX, client=client)
        assert gateway.drifted_aggregatable_fields() == []


class TestEnsureIndexChecksAnExistingIndex:
    def test_an_existing_index_is_inspected_rather_than_trusted(self):
        live = {name: {"type": "keyword"} for name in _declared_keywords()}
        live["required_integrations"] = {"type": "text"}
        gateway, client = _gateway(live)
        client.indices.exists.return_value = True

        created = gateway.ensure_index()

        assert created is False
        client.indices.create.assert_not_called()
        # The whole point: the existing index was actually looked at.
        client.indices.get_mapping.assert_called_once_with(index=INDEX)

    def test_a_missing_index_is_created_with_the_explicit_body(self):
        gateway, client = _gateway({})
        client.indices.exists.return_value = False

        created = gateway.ensure_index()

        assert created is True
        client.indices.create.assert_called_once_with(index=INDEX, body=INDEX_BODY)
        # Nothing to inspect — the mapping is the one just written.
        client.indices.get_mapping.assert_not_called()
