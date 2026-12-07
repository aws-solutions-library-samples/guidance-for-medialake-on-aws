"""Node lifecycle admin tests.

Covers:
- Palette hiding (deprecated excluded by default,
  ``include_deprecated`` opt-in), check-updates deprecation flags with the
  upgrade path, and definition-level deprecation overlay on version reads.
- Deletion — unused check (409 + usage count), clean delete with
  audit event, force-delete with audit event carrying ``force=True``,
  non-admin 403.
- Preset parity — deprecated presets hidden from the default
  browse/picker list, ``status`` filter and ``include_deprecated`` opt-in.
"""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

from nodes.domain.models import NodeDefinition, NodeVersion

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_node_definition(**overrides) -> NodeDefinition:
    defaults = {
        "node_id": "image-resize",
        "category": "data_transformation",
        "title": "Image Resize",
        "description": "Resizes images",
        "icon": "resize-icon",
        "latest_version": "2.0.0",
        "deprecated": False,
        "deprecation_message": None,
        "execution_pattern": "lambda",
        "tags": ["image"],
        "updated_at": "2024-01-15T10:00:00Z",
    }
    defaults.update(overrides)
    return NodeDefinition(**defaults)


def _make_node_version(**overrides) -> NodeVersion:
    defaults = {
        "node_id": "image-resize",
        "version": "2.0.0",
        "runtime": "python3.13",
        "category": "data_transformation",
        "title": "Image Resize",
        "deprecated": False,
        "created_at": "2024-01-15T10:00:00Z",
    }
    defaults.update(overrides)
    return NodeVersion(**defaults)


def _api_event(
    method: str,
    path: str,
    *,
    body: dict | None = None,
    query: dict | None = None,
    path_params: dict | None = None,
) -> dict:
    return {
        "httpMethod": method,
        "path": path,
        "resource": path,
        "pathParameters": path_params,
        "queryStringParameters": query or {},
        "headers": {"Content-Type": "application/json"},
        "body": json.dumps(body) if body else None,
        "isBase64Encoded": False,
        "requestContext": {
            "stage": "test",
            "requestId": "test-request-id",
            "identity": {"sourceIp": "127.0.0.1"},
            "httpMethod": method,
            "path": path,
            "resourcePath": path,
        },
        "stageVariables": None,
    }


def _parse_body(resp: dict) -> dict:
    return json.loads(resp["body"])


def _ctx(is_admin: bool = True) -> MagicMock:
    ctx = MagicMock()
    ctx.is_admin = is_admin
    # Catalog writes gate on ``platform.nodes:manage``; mirror the flag.
    ctx.has_permission.side_effect = lambda _p: is_admin
    ctx.user_id = "admin-1"
    ctx.tenant_id = "tenant-a"
    return ctx


# ---------------------------------------------------------------------------
# Palette hiding (list_nodes deprecated filter)
# ---------------------------------------------------------------------------


class TestListNodesDeprecatedFilter:
    @patch("nodes.api.routes.list_nodes._gateway")
    def test_deprecated_hidden_by_default(self, mock_gw) -> None:
        mock_gw.search_nodes.return_value = ([], None)
        from nodes.api.routes.list_nodes import app

        resp = app.resolve(_api_event("GET", "/nodes"), None)
        assert resp["statusCode"] == 200
        # Gateway asked to EXCLUDE deprecated nodes (deprecated=False).
        assert mock_gw.search_nodes.call_args.kwargs["deprecated"] is False

    @patch("nodes.api.routes.list_nodes._gateway")
    def test_include_deprecated_opt_in(self, mock_gw) -> None:
        mock_gw.search_nodes.return_value = ([], None)
        from nodes.api.routes.list_nodes import app

        resp = app.resolve(_api_event("GET", "/nodes", query={"include_deprecated": "true"}), None)
        assert resp["statusCode"] == 200
        assert mock_gw.search_nodes.call_args.kwargs["deprecated"] is True

    @patch("nodes.api.routes.list_nodes._gateway")
    def test_legacy_deprecated_param_still_works(self, mock_gw) -> None:
        mock_gw.search_nodes.return_value = ([], None)
        from nodes.api.routes.list_nodes import app

        resp = app.resolve(_api_event("GET", "/nodes", query={"deprecated": "true"}), None)
        assert resp["statusCode"] == 200
        assert mock_gw.search_nodes.call_args.kwargs["deprecated"] is True


# ---------------------------------------------------------------------------
# Check-updates flags deprecated instances with an upgrade path
# ---------------------------------------------------------------------------


class TestCheckUpdatesDeprecation:
    @patch("nodes.api.routes.check_updates._repo")
    def test_deprecated_node_flagged_even_on_latest_version(self, mock_repo) -> None:
        mock_repo.get_node.return_value = _make_node_definition(
            deprecated=True,
            deprecation_message="Use image-transform instead",
            latest_version="2.0.0",
        )
        from nodes.api.routes.check_updates import app

        resp = app.resolve(
            _api_event(
                "POST",
                "/nodes/check-updates",
                body={"nodes": [{"node_id": "image-resize", "version": "2.0.0"}]},
            ),
            None,
        )
        assert resp["statusCode"] == 200
        items = _parse_body(resp)["data"]["items"]
        assert len(items) == 1
        assert items[0]["deprecated"] is True
        assert items[0]["deprecationMessage"] == "Use image-transform instead"
        # Already on latest — no suggested replacement version.
        assert items[0]["suggestedVersion"] is None

    @patch("nodes.api.routes.check_updates._repo")
    def test_deprecated_node_on_old_version_suggests_latest(self, mock_repo) -> None:
        mock_repo.get_node.return_value = _make_node_definition(
            deprecated=True,
            deprecation_message="v1 retired",
            latest_version="2.0.0",
        )
        from nodes.api.routes.check_updates import app

        resp = app.resolve(
            _api_event(
                "POST",
                "/nodes/check-updates",
                body={"nodes": [{"node_id": "image-resize", "version": "1.0.0"}]},
            ),
            None,
        )
        items = _parse_body(resp)["data"]["items"]
        assert len(items) == 1
        assert items[0]["deprecated"] is True
        assert items[0]["suggestedVersion"] == "2.0.0"
        assert items[0]["hasBreakingChanges"] is True

    @patch("nodes.api.routes.check_updates._repo")
    def test_non_deprecated_up_to_date_node_not_reported(self, mock_repo) -> None:
        mock_repo.get_node.return_value = _make_node_definition(latest_version="2.0.0")
        from nodes.api.routes.check_updates import app

        resp = app.resolve(
            _api_event(
                "POST",
                "/nodes/check-updates",
                body={"nodes": [{"node_id": "image-resize", "version": "2.0.0"}]},
            ),
            None,
        )
        assert _parse_body(resp)["data"]["items"] == []


# ---------------------------------------------------------------------------
# Definition-level deprecation overlays onto version reads
# ---------------------------------------------------------------------------


class TestVersionReadDeprecationOverlay:
    @patch("nodes.api.routes.get_node._repo")
    def test_get_node_overlays_definition_deprecation(self, mock_repo) -> None:
        mock_repo.get_node.return_value = _make_node_definition(
            deprecated=True, deprecation_message="retired"
        )
        mock_repo.get_version.return_value = _make_node_version(deprecated=False)
        from nodes.api.routes.get_node import app

        resp = app.resolve(
            _api_event("GET", "/nodes/image-resize", path_params={"node_id": "image-resize"}),
            None,
        )
        assert resp["statusCode"] == 200
        data = _parse_body(resp)["data"]
        assert data["deprecated"] is True
        assert data["deprecationMessage"] == "retired"

    @patch("nodes.api.routes.get_node_version._repo")
    def test_get_node_version_overlays_definition_deprecation(self, mock_repo) -> None:
        mock_repo.get_node.return_value = _make_node_definition(
            deprecated=True, deprecation_message="retired"
        )
        mock_repo.get_version.return_value = _make_node_version(deprecated=False)
        from nodes.api.routes.get_node_version import app

        resp = app.resolve(
            _api_event(
                "GET",
                "/nodes/image-resize/versions/2.0.0",
                path_params={"node_id": "image-resize", "version": "2.0.0"},
            ),
            None,
        )
        assert resp["statusCode"] == 200
        data = _parse_body(resp)["data"]
        assert data["deprecated"] is True


# ---------------------------------------------------------------------------
# Deletion: unused check + audited force-delete
# ---------------------------------------------------------------------------


class TestDeleteNode:
    def _resolve_delete(self, *, force: str | None = None):
        from nodes.api.routes.delete_node import app

        query = {"force": force} if force else {}
        return app.resolve(
            _api_event(
                "DELETE",
                "/nodes/image-resize",
                query=query,
                path_params={"node_id": "image-resize"},
            ),
            None,
        )

    @patch("nodes.api.routes.delete_node.get_current_context")
    def test_non_admin_403(self, mock_ctx) -> None:
        mock_ctx.return_value = _ctx(is_admin=False)
        resp = self._resolve_delete()
        assert resp["statusCode"] == 403
        assert _parse_body(resp)["error"]["code"] == "NODE_009_ADMIN_REQUIRED"

    @patch("nodes.api.routes.delete_node.get_current_context")
    @patch("nodes.api.routes.delete_node._repo")
    def test_unknown_node_404(self, mock_repo, mock_ctx) -> None:
        mock_ctx.return_value = _ctx()
        mock_repo.get_node.return_value = None
        resp = self._resolve_delete()
        assert resp["statusCode"] == 404

    @patch("nodes.api.routes.delete_node.get_current_context")
    @patch("nodes.api.routes.delete_node._repo")
    def test_in_use_blocked_409_with_usage_count(self, mock_repo, mock_ctx) -> None:
        mock_ctx.return_value = _ctx()
        mock_repo.get_node.return_value = _make_node_definition()
        mock_repo.count_pipeline_usage.return_value = 3
        resp = self._resolve_delete()
        assert resp["statusCode"] == 409
        error = _parse_body(resp)["error"]
        assert error["code"] == "NODE_010_IN_USE"
        assert "3" in error["message"]
        # Structured blast radius for the admin surface.
        assert error["details"] == [{"field": "usage_count", "message": "3"}]
        mock_repo.delete_node.assert_not_called()

    @patch("nodes.api.routes.delete_node.get_current_context")
    @patch("nodes.api.routes.delete_node._repo")
    def test_usage_unknown_refuses_with_503_not_delete(self, mock_repo, mock_ctx) -> None:
        """When usage cannot be determined, refuse — never assume zero."""
        from nodes.infra.repositories import PipelineUsageUnknownError

        mock_ctx.return_value = _ctx()
        mock_repo.get_node.return_value = _make_node_definition()
        mock_repo.count_pipeline_usage.side_effect = PipelineUsageUnknownError("throttled")
        resp = self._resolve_delete()
        assert resp["statusCode"] == 503
        assert _parse_body(resp)["error"]["code"] == "NODE_011_USAGE_CHECK_UNAVAILABLE"
        mock_repo.delete_node.assert_not_called()

    @patch("nodes.api.routes.delete_node.publish_event")
    @patch("nodes.api.routes.delete_node.get_current_context")
    @patch("nodes.api.routes.delete_node._gateway")
    @patch("nodes.api.routes.delete_node._repo")
    def test_unused_deletes_cleanly_with_audit_event(
        self, mock_repo, mock_gw, mock_ctx, mock_publish
    ) -> None:
        mock_ctx.return_value = _ctx()
        mock_repo.get_node.return_value = _make_node_definition()
        mock_repo.count_pipeline_usage.return_value = 0
        mock_repo.list_versions.return_value = [
            _make_node_version(version="1.0.0"),
            _make_node_version(version="2.0.0"),
        ]
        resp = self._resolve_delete()
        assert resp["statusCode"] == 200
        data = _parse_body(resp)["data"]
        assert data["deleted"] is True
        assert data["force"] is False
        mock_repo.delete_node.assert_called_once_with("image-resize")
        mock_gw.delete_node.assert_called_once_with("image-resize")
        event = mock_publish.call_args.args[0]
        assert event.node_id == "image-resize"
        assert event.force is False
        assert event.deleted_by == "admin-1"
        assert sorted(event.deleted_versions) == ["1.0.0", "2.0.0"]
        assert event.tenant_id == "tenant-a"

    @patch("nodes.api.routes.delete_node.publish_event")
    @patch("nodes.api.routes.delete_node.get_current_context")
    @patch("nodes.api.routes.delete_node._gateway")
    @patch("nodes.api.routes.delete_node._repo")
    def test_force_delete_bypasses_usage_check_and_audits_force(
        self, mock_repo, mock_gw, mock_ctx, mock_publish
    ) -> None:
        mock_ctx.return_value = _ctx()
        mock_repo.get_node.return_value = _make_node_definition()
        mock_repo.list_versions.return_value = [_make_node_version()]
        resp = self._resolve_delete(force="true")
        assert resp["statusCode"] == 200
        data = _parse_body(resp)["data"]
        assert data["force"] is True
        # Usage check bypassed under force.
        mock_repo.count_pipeline_usage.assert_not_called()
        event = mock_publish.call_args.args[0]
        assert event.force is True
        assert event.deleted_by == "admin-1"


# ---------------------------------------------------------------------------
# Preset parity: deprecated presets hidden from pickers
# ---------------------------------------------------------------------------


def _make_preset(deprecated: bool = False, preset_id: str = "p1"):
    from nodes.domain.presets import NodePreset, PresetOrigin

    return NodePreset(
        preset_id=preset_id,
        node_id="image-resize",
        name=f"Preset {preset_id}",
        origin=PresetOrigin.SYSTEM,
        deprecated=deprecated,
    )


class TestListPresetsDeprecatedFilter:
    def _resolve_list(self, query: dict | None = None):
        from nodes.api.routes.presets import app

        return app.resolve(
            _api_event(
                "GET",
                "/nodes/image-resize/presets",
                query=query,
                path_params={"node_id": "image-resize"},
            ),
            None,
        )

    @staticmethod
    def _fake_list(presets):
        """Mimic the repository's include_deprecated contract."""

        def _list(node_id, *, tenant_id="", include_deprecated=False):
            if include_deprecated:
                return presets
            return [p for p in presets if not p.deprecated]

        return _list

    @patch("nodes.api.routes.presets.get_current_context")
    @patch("nodes.api.routes.presets._repo")
    def test_default_browse_hides_deprecated(self, mock_repo, mock_ctx) -> None:
        mock_ctx.return_value = _ctx()
        mock_repo.list_presets_for_node.side_effect = self._fake_list(
            [_make_preset(False, "p-active"), _make_preset(True, "p-dep")]
        )
        resp = self._resolve_list()
        assert resp["statusCode"] == 200
        items = _parse_body(resp)["data"]["items"]
        assert [p["presetId"] for p in items] == ["p-active"]
        # The repository was asked to exclude deprecated presets.
        assert mock_repo.list_presets_for_node.call_args.kwargs["include_deprecated"] is False

    @patch("nodes.api.routes.presets.get_current_context")
    @patch("nodes.api.routes.presets._repo")
    def test_include_deprecated_opt_in_shows_all(self, mock_repo, mock_ctx) -> None:
        mock_ctx.return_value = _ctx()
        mock_repo.list_presets_for_node.side_effect = self._fake_list(
            [_make_preset(False, "p-active"), _make_preset(True, "p-dep")]
        )
        resp = self._resolve_list(query={"includeDeprecated": "true"})
        items = _parse_body(resp)["data"]["items"]
        assert {p["presetId"] for p in items} == {"p-active", "p-dep"}
