"""Tests for POST /nodes/update-availability — the shared-shape node route.

Every reference gets a row (unknown nodes answer no_lineage, keeping the page
whole), and the row carries the shared UpdateAvailability shape keyed by
`{nodeId}@{version}`. These are the contracts the pipelines list and canvas zip
against.
"""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

from domain.models import NodeDefinition


def _node(node_id: str, latest_version: str, *, deprecated: bool = False) -> NodeDefinition:
    return NodeDefinition(
        node_id=node_id,
        category="media_processing",
        title=f"Node {node_id}",
        latest_version=latest_version,
        deprecated=deprecated,
    )


def _call(catalog: dict[str, NodeDefinition], refs: list[dict[str, str]]):
    import api.routes.update_availability as route_mod

    mock_repo = MagicMock()
    mock_repo.get_node = MagicMock(side_effect=lambda nid: catalog.get(nid))
    # No migration transform by default; the dedicated test overrides this.
    mock_repo.get_version = MagicMock(return_value=None)

    body = MagicMock()
    body.nodes = refs

    with (
        patch.object(route_mod, "_repo", mock_repo),
        patch.object(route_mod, "parse_request_body", return_value=body),
    ):
        response = route_mod.node_update_availability()

    return json.loads(response.body)["data"]["items"]


def _by_ref(items: list[dict]) -> dict[str, dict]:
    return {item["ref"]: item for item in items}


class TestNodeUpdateAvailabilityRoute:
    def test_up_to_date_node_answers_current(self) -> None:
        items = _call({"a": _node("a", "1.0.0")}, [{"node_id": "a", "version": "1.0.0"}])
        rows = _by_ref(items)
        assert rows["a@1.0.0"]["state"] == "current"
        assert "remedy" not in rows["a@1.0.0"]

    def test_outdated_node_answers_update_available_with_remedy(self) -> None:
        items = _call({"a": _node("a", "2.0.0")}, [{"node_id": "a", "version": "1.0.0"}])
        row = _by_ref(items)["a@1.0.0"]
        assert row["state"] == "update_available"
        assert row["latestVersion"] == "2.0.0"
        assert row["hasBreakingChanges"] is True
        assert row["remedy"]["kind"] == "node_version_bump"
        assert row["remedy"]["suggestedVersion"] == "2.0.0"
        assert row["nodeId"] == "a"

    def test_unknown_node_answers_no_lineage_and_keeps_the_row(self) -> None:
        items = _call({}, [{"node_id": "ghost", "version": "1.0.0"}])
        rows = _by_ref(items)
        assert rows["ghost@1.0.0"]["state"] == "no_lineage"

    def test_every_reference_gets_a_row_and_duplicates_dedupe(self) -> None:
        catalog = {"a": _node("a", "2.0.0"), "b": _node("b", "1.0.0")}
        refs = [
            {"node_id": "a", "version": "1.0.0"},
            {"node_id": "b", "version": "1.0.0"},
            {"node_id": "a", "version": "1.0.0"},  # duplicate
        ]
        items = _call(catalog, refs)
        rows = _by_ref(items)
        assert set(rows) == {"a@1.0.0", "b@1.0.0"}
        assert rows["b@1.0.0"]["state"] == "current"

    def test_incomplete_references_are_skipped(self) -> None:
        items = _call({"a": _node("a", "2.0.0")}, [{"node_id": "", "version": "1.0.0"}])
        assert items == []

    def test_accepts_camel_case_node_id(self) -> None:
        # The app's wire convention is camelCase; the shared request model is an
        # untyped dict, so the route must read nodeId as well as node_id.
        items = _call({"a": _node("a", "2.0.0")}, [{"nodeId": "a", "version": "1.0.0"}])
        row = _by_ref(items)["a@1.0.0"]
        assert row["state"] == "update_available"
        assert row["nodeId"] == "a"

    def test_attaches_target_migration_transform_on_update(self) -> None:
        # When there IS a newer version, the route fetches the target version's
        # migration_from and carries it on the remedy for an assisted breaking bump.
        from unittest.mock import MagicMock, patch

        import api.routes.update_availability as route_mod

        target = MagicMock()
        target.migration_from = {"renameFields": {"old": "new"}}

        mock_repo = MagicMock()
        mock_repo.get_node = MagicMock(return_value=_node("a", "2.0.0"))
        mock_repo.get_version = MagicMock(return_value=target)

        body = MagicMock()
        body.nodes = [{"nodeId": "a", "version": "1.0.0"}]

        with (
            patch.object(route_mod, "_repo", mock_repo),
            patch.object(route_mod, "parse_request_body", return_value=body),
        ):
            import json

            items = json.loads(route_mod.node_update_availability().body)["data"]["items"]

        row = _by_ref(items)["a@1.0.0"]
        assert row["remedy"]["migration"] == {"renameFields": {"old": "new"}}
        mock_repo.get_version.assert_called_once_with("a", "2.0.0")
