"""Localized node text end to end in the nodes service.

- the three catalog routes return translation maps with their keys verbatim: a text path
  holds a parameter name with an underscore (``parameters.fail_on_error.help``), which a
  case conversion would rename;
- the node record carries the summary, the list translations and the README translations;
- the search index stores the list translations and reads them back;
- the seeder reads ``locales/*.json`` and ``README.<locale>.md``.
"""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock, patch

import nodes.api.routes.get_node_version
import nodes.api.routes.list_node_versions
import nodes.api.routes.list_nodes  # noqa: F401 — patch targets must be imported first
from nodes.domain.models import NodeDefinition, NodeVersion, list_translations

FR = {
    "fr": {
        "title": "Envoyer un webhook",
        "summary": "Publie l'entrée de l'étape vers une URL.",
        "parameters.fail_on_error.help": "Échoue sur un statut 4xx ou 5xx.",
        "connections.inputs.input_payload.label": "Charge utile",
        "connections.outputs.response.output_schema.status_code.description": "Statut HTTP",
    }
}


def _event(path: str) -> dict:
    from .test_routes import _api_event

    return _api_event("GET", path)


def _body(resp: dict) -> dict:
    return json.loads(resp["body"])


def _definition() -> NodeDefinition:
    return NodeDefinition(
        node_id="send-webhook",
        category="integration",
        title="Send Webhook",
        summary="Posts the step input to a URL.",
        latest_version="1.0.1",
        readme_translations={"fr": "# Envoyer un webhook"},
        summary_translations=list_translations(FR),
    )


def _version() -> NodeVersion:
    return NodeVersion(
        node_id="send-webhook",
        version="1.0.1",
        title="Send Webhook",
        summary="Posts the step input to a URL.",
        sections=[{"id": "request", "title": "Request"}],
        translations=FR,
    )


class TestRoutesKeepTranslationKeys:
    @patch("nodes.api.routes.get_node_version._repo")
    def test_get_node_version(self, mock_repo) -> None:
        mock_repo.get_node.return_value = _definition()
        mock_repo.get_version.return_value = _version()
        from nodes.api.routes.get_node_version import app

        data = _body(app.resolve(_event("/nodes/send-webhook/versions/1.0.1"), None))["data"]
        assert data["translations"] == FR
        assert data["readmeTranslations"] == {"fr": "# Envoyer un webhook"}
        assert data["summary"] == "Posts the step input to a URL."
        assert data["sections"] == [{"id": "request", "title": "Request"}]

    @patch("nodes.api.routes.list_node_versions._repo")
    def test_list_node_versions(self, mock_repo) -> None:
        mock_repo.get_node.return_value = _definition()
        mock_repo.list_versions.return_value = [_version()]
        from nodes.api.routes.list_node_versions import app

        items = _body(app.resolve(_event("/nodes/send-webhook/versions"), None))["data"]["items"]
        assert items[0]["translations"]["fr"]["parameters.fail_on_error.help"]
        assert items[0]["readmeTranslations"] == {"fr": "# Envoyer un webhook"}

    @patch("nodes.api.routes.list_nodes._gateway")
    def test_list_nodes(self, mock_gw) -> None:
        mock_gw.search_nodes.return_value = ([_definition()], None)
        from nodes.api.routes.list_nodes import app

        item = _body(app.resolve(_event("/nodes"), None))["data"]["items"][0]
        assert item["summary"] == "Posts the step input to a URL."
        # Cut to what the list shows: title, summary, port text; no help, no output fields.
        assert item["summaryTranslations"] == {
            "fr": {
                "title": "Envoyer un webhook",
                "summary": "Publie l'entrée de l'étape vers une URL.",
                "connections.inputs.input_payload.label": "Charge utile",
            }
        }


class TestSearchIndex:
    def test_index_node_writes_and_search_nodes_reads_back(self) -> None:
        from nodes.infra.search_gateway import NodeSearchGateway

        client = MagicMock()
        with patch("nodes.infra.search_gateway._get_client", return_value=client):
            gateway = NodeSearchGateway(index_name="nodes")
            gateway.index_node(_definition())
            doc = client.index.call_args.kwargs["body"]
            assert doc["summary"] == "Posts the step input to a URL."
            # One string, so a dotted text path never becomes a mapped field.
            assert isinstance(doc["summary_translations_json"], str)
            assert "summary_translations" not in doc

            client.search.return_value = {"hits": {"hits": [{"_source": doc, "sort": ["x", "y"]}]}}
            [node], _cursor = gateway.search_nodes()
        assert node.summary_translations == _definition().summary_translations
        assert node.summary == "Posts the step input to a URL."


class TestSeeder:
    def test_reads_locales_and_readme_translations(self, tmp_path: Path) -> None:
        from nodes.workers.seed_catalog.logic import _load_readme_translations, _load_translations

        version = tmp_path / "send-webhook" / "1.0.1"
        (version / "locales").mkdir(parents=True)
        (version / "locales" / "fr.json").write_text(
            json.dumps({**FR["fr"], "presets.default.name": "Par défaut"}), encoding="utf-8"
        )
        (tmp_path / "send-webhook" / "README.md").write_text("# Send Webhook", encoding="utf-8")
        (tmp_path / "send-webhook" / "README.fr.md").write_text("# Envoyer", encoding="utf-8")

        from nodes.workers.seed_catalog.logic import _version_translations
        from nodes.workers.seed_catalog.preset_seeding import preset_translations

        loaded = _load_translations(version)
        # Preset text belongs to the preset rows, not the version.
        assert _version_translations(loaded) == FR
        assert preset_translations(loaded, "default") == {"fr": {"name": "Par défaut"}}
        assert preset_translations(loaded, "other") == {}
        assert _load_readme_translations(tmp_path / "send-webhook") == {"fr": "# Envoyer"}

    def test_refuses_a_locale_file_that_is_not_flat_strings(self, tmp_path: Path) -> None:
        import pytest

        from nodes.workers.seed_catalog.logic import _load_translations

        (tmp_path / "locales").mkdir()
        (tmp_path / "locales" / "fr.json").write_text(json.dumps({"title": {"x": 1}}))
        with pytest.raises(ValueError, match="flat object of strings"):
            _load_translations(tmp_path)

    def test_the_record_stores_summary_and_both_translation_maps(self) -> None:
        from nodes.domain.models import NodeVersionDefinition
        from nodes.infra.repositories import NodeRepository

        definition = NodeVersionDefinition.model_validate(
            {
                "node_id": "send-webhook",
                "version": "1.0.1",
                "runtime": "python3.13",
                "category": "media_processing",
                "title": "Send Webhook",
                "summary": "Posts the step input to a URL.",
                "execution_pattern": "lambda",
                "compute": {"type": "lambda"},
            }
        )
        definition.translations = FR
        definition.readme_translations = {"fr": "# Envoyer"}
        table = MagicMock()
        repo = NodeRepository.__new__(NodeRepository)
        repo._table = table
        repo.upsert_definition(definition)
        item = table.put_item.call_args.kwargs["Item"]
        assert item["summary"] == "Posts the step input to a URL."
        assert item["readme_translations"] == {"fr": "# Envoyer"}
        assert item["summary_translations"] == list_translations(FR)


class TestShippedLocales:
    """The seeder's loaders read every shipped locale file and README translation."""

    def test_every_shipped_locale_loads(self) -> None:
        from nodes.workers.seed_catalog.logic import (
            _load_readme_translations,
            _load_translations,
            _version_translations,
        )

        nodes = Path(__file__).resolve().parents[4] / "extensions" / "nodes"
        versions = sorted(p.parent for p in nodes.glob("*/*/locales"))
        assert {v.parent.name for v in versions} >= {"generate-embeddings", "send-webhook"}
        for version in versions:
            loaded = _version_translations(_load_translations(version))
            manifest = json.loads((version / "node-manifest.json").read_text(encoding="utf-8"))
            assert loaded["fr"]["title"] and loaded["fr"]["title"] != manifest["title"], version
            assert not any(k.startswith("presets.") for k in loaded["fr"]), version
            assert "fr" in _load_readme_translations(version.parent), version.parent
