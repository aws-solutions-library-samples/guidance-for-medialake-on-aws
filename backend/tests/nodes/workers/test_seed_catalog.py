"""Unit tests for the catalog seeder (handler + logic).

Tests cover:
1. Valid manifests — seed_catalog processes valid node-manifest.json files
2. Invalid manifests — continues processing, increments error count
3. Empty directory — returns {created: 0, updated: 0, errors: 0}
4. Event publishing — NodeCreated for new, NodeUpdated for existing
5. Idempotency — running twice produces same result counts
6. DELETE no-op — handler routes DELETE without calling seed_catalog

"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

# Ensure backend/src is importable
_src = str(Path(__file__).resolve().parents[3] / "src")
if _src not in sys.path:
    sys.path.insert(0, _src)

# The seed_catalog/handler.py file uses ``from logic import seed_catalog``
# (a Lambda-runtime bare import). Put the worker directory on ``sys.path``
# so tests that import the handler can satisfy that bare import.
_SEED_CATALOG_DIR = str(Path(_src) / "nodes" / "workers" / "seed_catalog")
if _SEED_CATALOG_DIR not in sys.path:
    sys.path.insert(0, _SEED_CATALOG_DIR)

# Default RESOURCE_PREFIX / ENVIRONMENT for tests that do not override them.
os.environ.setdefault("RESOURCE_PREFIX", "mlake")
os.environ.setdefault("ENVIRONMENT", "test")


@pytest.fixture(autouse=True)
def _stub_ssm_artifact_lookup():
    """Auto-stub the seeder's SSM artifact-path resolver.

    ``seed_catalog`` consults SSM for each Lambda-backed node's
    ``artifact_path``. These unit tests focus on the surrounding worker
    plumbing rather than the SSM integration (covered exhaustively by
    ``test_logic.py``), so we stub the resolver to return a fixed S3 key
    for every node — SSM is never contacted.
    """
    with (
        patch(
            "nodes.workers.seed_catalog.logic._resolve_artifact_path",
            return_value="s3://test-bucket/handler.zip",
        ),
        patch(
            "nodes.workers.seed_catalog.logic._resolve_artifact_digest",
            return_value="sha256:" + "ab" * 32,
        ),
    ):
        yield


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

VALID_MANIFEST = {
    "node_id": "send-email",
    "version": "1.0.0",
    "runtime": "python3.13",
    "category": "media_processing",
    "title": "Send Email",
    "description": "Sends an email",
    "icon": "mail",
    "execution_pattern": "lambda",
    "compute": {"type": "lambda", "profile": "API", "timeout_seconds": 30},
    "max_retries": 2,
    "artifact_path": "s3://bucket/send-email/1.0.0/handler.zip",
    "connections": {"inputs": [], "outputs": []},
    "parameters": [],
    "tags": ["email"],
}

VALID_MANIFEST_2 = {
    "node_id": "image-gen",
    "version": "1.2.0",
    "runtime": "python3.13",
    "category": "content_analysis",
    "title": "Image Generation",
    "description": "Generates images",
    "icon": "image",
    "execution_pattern": "agentcore",
    "compute": {"type": "agentcore", "timeout_seconds": 60},
    "max_retries": 1,
    "artifact_path": "s3://bucket/image-gen/1.2.0/handler.zip",
    "connections": {"inputs": [], "outputs": []},
    "parameters": [],
    "tags": ["ai", "image"],
}

INVALID_MANIFEST = {
    "node_id": "BAD_ID!!!",  # fails node_id pattern validation
    "version": "not-semver",
    "runtime": "python3.13",
    "category": "media_processing",
    "title": "Bad Node",
    "execution_pattern": "lambda",
    "parameters": [],
}


def _write_manifest(base_dir: Path, manifest: dict) -> Path:
    """Write a manifest dict as node-manifest.json under base_dir/{node_id}/{version}/."""
    node_dir = base_dir / manifest.get("node_id", "unknown") / manifest.get("version", "0.0.0")
    node_dir.mkdir(parents=True, exist_ok=True)
    path = node_dir / "node-manifest.json"
    (node_dir / "release.json").write_text(
        json.dumps(
            {
                "api_version": "medialake.release/v1",
                "released_at": "2026-09-06",
                "change_kind": "feature",
                "notes": "test",
            }
        )
    )  # R2: every version dir carries a release record
    path.write_text(json.dumps(manifest), encoding="utf-8")
    return path


# ---------------------------------------------------------------------------
# 1. Valid manifests
# ---------------------------------------------------------------------------


class TestValidManifests:
    """seed_catalog processes valid node-manifest.json files, calling
    seed_version + upsert_definition for each, then one bulk index_nodes.

    """

    def test_processes_single_valid_manifest(self, tmp_path):
        _write_manifest(tmp_path, VALID_MANIFEST)

        mock_repo = MagicMock()
        mock_repo.get_node.return_value = None  # new node
        mock_search = MagicMock()

        with (
            patch("nodes.workers.seed_catalog.logic.NodeRepository", return_value=mock_repo),
            patch("nodes.workers.seed_catalog.logic.NodeSearchGateway", return_value=mock_search),
            patch("nodes.workers.seed_catalog.logic._publish_event_safe"),
        ):
            from nodes.workers.seed_catalog.logic import seed_catalog

            result = seed_catalog(definitions_dir=str(tmp_path))

        assert result == {
            "created": 1,
            "updated": 0,
            "errors": 0,
            "presets_seeded": 0,
            "blocks_seeded": 0,
        }
        mock_repo.seed_version.assert_called_once()
        mock_repo.upsert_definition.assert_called_once()
        mock_search.index_nodes.assert_called_once()
        assert len(mock_search.index_nodes.call_args.args[0]) == 1

    def test_re_seeding_a_present_version_announces_it_as_not_written(self, tmp_path):
        """A seed that finds the version row already there publishes NodeUpdated with
        ``version_written=False`` so release-driven consumers (R14) do not treat every
        deploy as a release of every node."""
        _write_manifest(tmp_path, VALID_MANIFEST)

        mock_repo = MagicMock()
        mock_repo.get_node.return_value = MagicMock()  # node exists
        mock_repo.seed_version.return_value = False  # version row already present

        with (
            patch("nodes.workers.seed_catalog.logic.NodeRepository", return_value=mock_repo),
            patch("nodes.workers.seed_catalog.logic.NodeSearchGateway", return_value=MagicMock()),
            patch("nodes.workers.seed_catalog.logic._publish_event_safe") as publish,
        ):
            from nodes.workers.seed_catalog.logic import seed_catalog

            seed_catalog(definitions_dir=str(tmp_path))

        node_events = [c.args[0] for c in publish.call_args_list if hasattr(c.args[0], "version")]
        assert len(node_events) == 1
        assert node_events[0].detail_type == "NodeUpdated"
        assert node_events[0].version_written is False

    def test_processes_multiple_valid_manifests(self, tmp_path):
        _write_manifest(tmp_path, VALID_MANIFEST)
        _write_manifest(tmp_path, VALID_MANIFEST_2)

        mock_repo = MagicMock()
        mock_repo.get_node.return_value = None
        mock_search = MagicMock()

        with (
            patch("nodes.workers.seed_catalog.logic.NodeRepository", return_value=mock_repo),
            patch("nodes.workers.seed_catalog.logic.NodeSearchGateway", return_value=mock_search),
            patch("nodes.workers.seed_catalog.logic._publish_event_safe"),
        ):
            from nodes.workers.seed_catalog.logic import seed_catalog

            result = seed_catalog(definitions_dir=str(tmp_path))

        assert result == {
            "created": 2,
            "updated": 0,
            "errors": 0,
            "presets_seeded": 0,
            "blocks_seeded": 0,
        }
        assert mock_repo.seed_version.call_count == 2
        assert mock_repo.upsert_definition.call_count == 2
        mock_search.index_nodes.assert_called_once()
        assert len(mock_search.index_nodes.call_args.args[0]) == 2

    def test_upsert_receives_validated_definition(self, tmp_path):
        _write_manifest(tmp_path, VALID_MANIFEST)

        mock_repo = MagicMock()
        mock_repo.get_node.return_value = None
        mock_search = MagicMock()

        with (
            patch("nodes.workers.seed_catalog.logic.NodeRepository", return_value=mock_repo),
            patch("nodes.workers.seed_catalog.logic.NodeSearchGateway", return_value=mock_search),
            patch("nodes.workers.seed_catalog.logic._publish_event_safe"),
        ):
            from nodes.workers.seed_catalog.logic import seed_catalog

            seed_catalog(definitions_dir=str(tmp_path))

        # The definition passed to seed_version should be a NodeVersionDefinition
        definition = mock_repo.seed_version.call_args[0][0]
        assert definition.node_id == "send-email"
        assert definition.version == "1.0.0"
        assert definition.category.value == "media_processing"


# ---------------------------------------------------------------------------
# 2. Invalid manifests
# ---------------------------------------------------------------------------


class TestInvalidManifests:
    """seed_catalog continues processing remaining manifests when one fails
    Pydantic validation, incrementing the error count.

    """

    def test_invalid_manifest_increments_error_count(self, tmp_path):
        _write_manifest(tmp_path, INVALID_MANIFEST)

        mock_repo = MagicMock()
        mock_search = MagicMock()

        with (
            patch("nodes.workers.seed_catalog.logic.NodeRepository", return_value=mock_repo),
            patch("nodes.workers.seed_catalog.logic.NodeSearchGateway", return_value=mock_search),
            patch("nodes.workers.seed_catalog.logic._publish_event_safe"),
        ):
            from nodes.workers.seed_catalog.logic import seed_catalog

            result = seed_catalog(definitions_dir=str(tmp_path))

        assert result["errors"] == 1
        assert result["created"] == 0
        assert result["updated"] == 0
        mock_repo.seed_version.assert_not_called()

    def test_continues_after_invalid_manifest(self, tmp_path):
        """One invalid manifest should not prevent processing of valid ones."""
        _write_manifest(tmp_path, INVALID_MANIFEST)
        _write_manifest(tmp_path, VALID_MANIFEST)

        mock_repo = MagicMock()
        mock_repo.get_node.return_value = None
        mock_search = MagicMock()

        with (
            patch("nodes.workers.seed_catalog.logic.NodeRepository", return_value=mock_repo),
            patch("nodes.workers.seed_catalog.logic.NodeSearchGateway", return_value=mock_search),
            patch("nodes.workers.seed_catalog.logic._publish_event_safe"),
        ):
            from nodes.workers.seed_catalog.logic import seed_catalog

            result = seed_catalog(definitions_dir=str(tmp_path))

        assert result["errors"] == 1
        assert result["created"] == 1
        mock_repo.seed_version.assert_called_once()


# ---------------------------------------------------------------------------
# 3. Empty directory
# ---------------------------------------------------------------------------


class TestEmptyDirectory:
    """seed_catalog returns {created: 0, updated: 0, errors: 0} for empty dirs."""

    def test_empty_directory_returns_zeros(self, tmp_path):
        mock_repo = MagicMock()
        mock_search = MagicMock()

        with (
            patch("nodes.workers.seed_catalog.logic.NodeRepository", return_value=mock_repo),
            patch("nodes.workers.seed_catalog.logic.NodeSearchGateway", return_value=mock_search),
            patch("nodes.workers.seed_catalog.logic._publish_event_safe"),
        ):
            from nodes.workers.seed_catalog.logic import seed_catalog

            result = seed_catalog(definitions_dir=str(tmp_path))

        assert result == {
            "created": 0,
            "updated": 0,
            "errors": 0,
            "presets_seeded": 0,
            "blocks_seeded": 0,
        }
        mock_repo.seed_version.assert_not_called()
        mock_search.index_nodes.assert_not_called()

    def test_nonexistent_directory_returns_zeros(self, tmp_path):
        nonexistent = tmp_path / "does-not-exist"

        mock_repo = MagicMock()
        mock_search = MagicMock()

        with (
            patch("nodes.workers.seed_catalog.logic.NodeRepository", return_value=mock_repo),
            patch("nodes.workers.seed_catalog.logic.NodeSearchGateway", return_value=mock_search),
            patch("nodes.workers.seed_catalog.logic._publish_event_safe"),
        ):
            from nodes.workers.seed_catalog.logic import seed_catalog

            result = seed_catalog(definitions_dir=str(nonexistent))

        assert result == {
            "created": 0,
            "updated": 0,
            "errors": 0,
            "presets_seeded": 0,
            "blocks_seeded": 0,
        }


# ---------------------------------------------------------------------------
# 4. Event publishing
# ---------------------------------------------------------------------------


class TestEventPublishing:
    """seed_catalog publishes NodeCreated for new nodes and NodeUpdated
    for existing nodes.

    """

    def test_publishes_node_created_for_new_node(self, tmp_path):
        _write_manifest(tmp_path, VALID_MANIFEST)

        mock_repo = MagicMock()
        mock_repo.get_node.return_value = None  # new node
        mock_search = MagicMock()
        mock_publish = MagicMock()

        with (
            patch("nodes.workers.seed_catalog.logic.NodeRepository", return_value=mock_repo),
            patch("nodes.workers.seed_catalog.logic.NodeSearchGateway", return_value=mock_search),
            patch("nodes.workers.seed_catalog.logic._publish_event_safe", mock_publish),
        ):
            from nodes.workers.seed_catalog.logic import seed_catalog

            seed_catalog(definitions_dir=str(tmp_path))

        mock_publish.assert_called_once()
        event = mock_publish.call_args[0][0]
        assert event.detail_type == "NodeCreated"
        assert event.node_id == "send-email"
        assert event.version == "1.0.0"
        assert event.category == "media_processing"
        # Shipped content has no request tenant; an empty one is dead-lettered by
        # the audit worker, so the seed names the reserved SYSTEM partition.
        assert event.tenant_id == "SYSTEM"

    def test_publishes_node_updated_for_existing_node(self, tmp_path):
        _write_manifest(tmp_path, VALID_MANIFEST)

        mock_repo = MagicMock()
        # Return a truthy value to indicate node already exists
        mock_repo.get_node.return_value = MagicMock()
        mock_search = MagicMock()
        mock_publish = MagicMock()

        with (
            patch("nodes.workers.seed_catalog.logic.NodeRepository", return_value=mock_repo),
            patch("nodes.workers.seed_catalog.logic.NodeSearchGateway", return_value=mock_search),
            patch("nodes.workers.seed_catalog.logic._publish_event_safe", mock_publish),
        ):
            from nodes.workers.seed_catalog.logic import seed_catalog

            result = seed_catalog(definitions_dir=str(tmp_path))

        assert result["updated"] == 1
        assert result["created"] == 0
        mock_publish.assert_called_once()
        event = mock_publish.call_args[0][0]
        assert event.detail_type == "NodeUpdated"
        assert event.node_id == "send-email"
        assert event.tenant_id == "SYSTEM"

    def test_seeded_preset_events_carry_the_system_tenant(self):
        from nodes.workers.seed_catalog.logic import _publish_preset_events

        mock_publish = MagicMock()
        with patch("nodes.workers.seed_catalog.logic._publish_event_safe", mock_publish):
            _publish_preset_events(
                {"seeded_ids": ["preset-new"], "refreshed_ids": ["preset-old"]},
                "send-email",
                "bus",
            )

        events = [c.args[0] for c in mock_publish.call_args_list]
        assert [e.detail_type for e in events] == ["NodePresetCreated", "NodePresetUpdated"]
        assert {e.tenant_id for e in events} == {"SYSTEM"}
        assert {e.origin for e in events} == {"system"}

    def test_mixed_new_and_existing_nodes(self, tmp_path):
        _write_manifest(tmp_path, VALID_MANIFEST)
        _write_manifest(tmp_path, VALID_MANIFEST_2)

        mock_repo = MagicMock()
        # First call (send-email) returns None (new), second (image-gen) returns existing
        mock_repo.get_node.side_effect = [None, MagicMock()]
        mock_search = MagicMock()
        mock_publish = MagicMock()

        with (
            patch("nodes.workers.seed_catalog.logic.NodeRepository", return_value=mock_repo),
            patch("nodes.workers.seed_catalog.logic.NodeSearchGateway", return_value=mock_search),
            patch("nodes.workers.seed_catalog.logic._publish_event_safe", mock_publish),
        ):
            from nodes.workers.seed_catalog.logic import seed_catalog

            result = seed_catalog(definitions_dir=str(tmp_path))

        assert result["created"] == 1
        assert result["updated"] == 1
        assert mock_publish.call_count == 2

        event_types = {c[0][0].detail_type for c in mock_publish.call_args_list}
        assert "NodeCreated" in event_types
        assert "NodeUpdated" in event_types


# ---------------------------------------------------------------------------
# 5. Idempotency
# ---------------------------------------------------------------------------


class TestIdempotency:
    """Running seed_catalog twice produces same result counts."""

    def test_same_results_on_repeated_runs(self, tmp_path):
        _write_manifest(tmp_path, VALID_MANIFEST)
        _write_manifest(tmp_path, VALID_MANIFEST_2)

        def _run():
            mock_repo = MagicMock()
            mock_repo.get_node.return_value = None
            mock_search = MagicMock()

            with (
                patch("nodes.workers.seed_catalog.logic.NodeRepository", return_value=mock_repo),
                patch(
                    "nodes.workers.seed_catalog.logic.NodeSearchGateway", return_value=mock_search
                ),
                patch("nodes.workers.seed_catalog.logic._publish_event_safe"),
            ):
                from nodes.workers.seed_catalog.logic import seed_catalog

                return seed_catalog(definitions_dir=str(tmp_path))

        result_1 = _run()
        result_2 = _run()

        assert result_1 == result_2
        assert result_1 == {
            "created": 2,
            "updated": 0,
            "errors": 0,
            "presets_seeded": 0,
            "blocks_seeded": 0,
        }


# ---------------------------------------------------------------------------
# 6. Artifact resolution — zip vs container packaging
# ---------------------------------------------------------------------------


def _parameter_not_found() -> Exception:
    from botocore.exceptions import ClientError

    return ClientError(
        {"Error": {"Code": "ParameterNotFound", "Message": "not found"}},
        "GetParameter",
    )


class TestResolveArtifactPath:
    """_resolve_artifact_path falls back to the container ``image-uri``
    parameter when the zip ``artifact-s3-key`` parameter is absent, so
    container-packaged nodes (ffmpeg/pyvips/LibreOffice images) are seeded
    into the catalog instead of being skipped.
    """

    # Bind the real function at import time — the autouse fixture patches
    # the module attribute, not this local reference.
    from nodes.workers.seed_catalog.logic import _resolve_artifact_path

    _resolve = staticmethod(_resolve_artifact_path)

    def test_zip_node_returns_artifact_s3_key(self):
        ssm = MagicMock()
        ssm.get_parameter.return_value = {"Parameter": {"Value": "nodes/send-email/handler.zip"}}

        result = self._resolve(ssm, "send-email", "1.0.0")

        assert result == "nodes/send-email/handler.zip"
        # Only the artifact-s3-key parameter is consulted for zip nodes.
        assert ssm.get_parameter.call_count == 1
        assert ssm.get_parameter.call_args[1]["Name"].endswith("/artifact-s3-key")

    def test_container_node_falls_back_to_image_uri(self):
        image_uri = "123.dkr.ecr.us-east-1.amazonaws.com/nodes@sha256:abc"
        ssm = MagicMock()
        ssm.get_parameter.side_effect = [
            _parameter_not_found(),  # artifact-s3-key missing
            {"Parameter": {"Value": image_uri}},  # image-uri present
        ]

        result = self._resolve(ssm, "audio-proxy", "1.0.0")

        assert result == image_uri
        assert ssm.get_parameter.call_count == 2
        assert ssm.get_parameter.call_args_list[1][1]["Name"].endswith("/image-uri")

    def test_unbuilt_node_returns_none(self):
        ssm = MagicMock()
        ssm.get_parameter.side_effect = [_parameter_not_found(), _parameter_not_found()]

        result = self._resolve(ssm, "not-built-yet", "1.0.0")

        assert result is None

    def test_non_not_found_ssm_error_reraises(self):
        from botocore.exceptions import ClientError

        ssm = MagicMock()
        ssm.get_parameter.side_effect = ClientError(
            {"Error": {"Code": "AccessDeniedException", "Message": "denied"}},
            "GetParameter",
        )

        with pytest.raises(ClientError):
            self._resolve(ssm, "audio-proxy", "1.0.0")


# ---------------------------------------------------------------------------
# 7. DELETE no-op
# ---------------------------------------------------------------------------


class TestDeleteNoOp:
    """handler routes DELETE to no-op (returns PhysicalResourceId without
    calling seed_catalog).  The handler now uses the CDK Provider protocol
    (plain function returning a dict) instead of crhelper.

    """

    def test_delete_handler_returns_physical_resource_id(self):
        """DELETE returns PhysicalResourceId without invoking seed_catalog."""
        from nodes.workers.seed_catalog.handler import handler

        event = {"RequestType": "Delete", "ResourceProperties": {}}
        context = MagicMock()

        result = handler(event, context)
        assert result["PhysicalResourceId"] == "node-catalog-seeder"
        assert "Data" not in result

    def test_delete_does_not_call_seed_catalog(self):
        """DELETE lifecycle should not trigger seed_catalog."""
        with patch("nodes.workers.seed_catalog.handler.seed_catalog") as mock_seed:
            from nodes.workers.seed_catalog.handler import handler

            event = {"RequestType": "Delete", "ResourceProperties": {}}
            context = MagicMock()

            handler(event, context)
            mock_seed.assert_not_called()

    def test_create_handler_calls_seed_catalog(self, tmp_path):
        """CREATE lifecycle should trigger seed_catalog (contrast with DELETE)."""
        mock_result = {"created": 1, "updated": 0, "errors": 0}

        with patch("nodes.workers.seed_catalog.handler.seed_catalog", return_value=mock_result):
            from nodes.workers.seed_catalog.handler import handler

            event = {
                "RequestType": "Create",
                "ResourceProperties": {"DefinitionsDir": str(tmp_path)},
            }
            context = MagicMock()

            result = handler(event, context)

        assert result["PhysicalResourceId"] == "node-catalog-seeder"
        assert result["Data"] == mock_result

    def test_update_handler_calls_seed_catalog(self, tmp_path):
        """UPDATE lifecycle should trigger seed_catalog like CREATE."""
        mock_result = {"created": 0, "updated": 2, "errors": 0}

        with patch("nodes.workers.seed_catalog.handler.seed_catalog", return_value=mock_result):
            from nodes.workers.seed_catalog.handler import handler

            event = {
                "RequestType": "Update",
                "ResourceProperties": {"DefinitionsDir": str(tmp_path)},
            }
            context = MagicMock()

            result = handler(event, context)

        assert result["PhysicalResourceId"] == "node-catalog-seeder"
        assert result["Data"] == mock_result
