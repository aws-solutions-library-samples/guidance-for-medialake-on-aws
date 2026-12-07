"""Unit tests for the catalog seeder SSM artifact resolution.

Covers (seeder reads artifact_path from SSM) and (seeder never
reads artifact_path from manifest JSON):

1. ``NodeVersion.artifact_path`` written to DynamoDB equals the SSM
   parameter value at ``/{prefix}/{env}/pipeline-nodes/{node_id}/{version}/artifact-s3-key``.
2. The seeder ignores ``artifact_path`` in the manifest JSON — a manifest
   whose ``artifact_path`` is intentionally wrong (or absent) still produces
   a DynamoDB record matching SSM.
3. When an SSM parameter is missing (``ParameterNotFound``), the seeder
   skips that node version with a warning and continues processing the
   remaining manifests.

Requirements:,"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import boto3
import pytest
from moto import mock_aws

# Ensure backend/src is importable for direct imports like
# ``from nodes.workers.seed_catalog.logic import seed_catalog``.
_src = str(Path(__file__).resolve().parents[4] / "src")
if _src not in sys.path:
    sys.path.insert(0, _src)


# ---------------------------------------------------------------------------
# Fixtures and helpers
# ---------------------------------------------------------------------------

RESOURCE_PREFIX = "mlake"
ENVIRONMENT = "dev"
_SSM_PATH_PREFIX = f"/{RESOURCE_PREFIX}/{ENVIRONMENT}"

# Manifests used here intentionally do NOT contain an ``artifact_path`` field
# (mirroring the production shape after). The seeder MUST populate
# ``NodeVersion.artifact_path`` from SSM only.
VALID_MANIFEST_A = {
    "node_id": "send-email",
    "version": "2.0.0",
    "runtime": "python3.13",
    "category": "media_processing",
    "title": "Send Email",
    "description": "Sends an email",
    "icon": "mail",
    "execution_pattern": "lambda",
    "compute": {"type": "lambda", "profile": "API", "timeout_seconds": 30},
    "max_retries": 2,
    "connections": {"inputs": [], "outputs": []},
    "parameters": [],
    "build": {"source_path": "src"},
    "tags": ["email"],
}

VALID_MANIFEST_B = {
    "node_id": "image-generation",
    "version": "1.2.0",
    "runtime": "python3.13",
    "category": "content_analysis",
    "title": "Image Generation",
    "description": "Generates images",
    "icon": "image",
    "execution_pattern": "lambda",
    "compute": {"type": "lambda", "profile": "HEAVY", "timeout_seconds": 120},
    "max_retries": 1,
    "connections": {"inputs": [], "outputs": []},
    "parameters": [],
    "build": {"source_path": "src"},
    "tags": ["ai"],
}


def _write_manifest(base_dir: Path, manifest: dict) -> Path:
    """Write a manifest dict as node-manifest.json under base_dir/{node_id}/{version}/."""
    node_dir = base_dir / manifest["node_id"] / manifest["version"]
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


def _ssm_param_name(node_id: str, version: str) -> str:
    return f"{_SSM_PATH_PREFIX}/pipeline-nodes/{node_id}/{version}/artifact-s3-key"


def _put_ssm(ssm_client, node_id: str, version: str, value: str) -> None:
    ssm_client.put_parameter(
        Name=_ssm_param_name(node_id, version),
        Value=value,
        Type="String",
        Overwrite=True,
    )


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    """Ensure RESOURCE_PREFIX / ENVIRONMENT match our SSM fixtures."""
    monkeypatch.setenv("RESOURCE_PREFIX", RESOURCE_PREFIX)
    monkeypatch.setenv("ENVIRONMENT", ENVIRONMENT)
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    # moto only honours dummy credentials via env vars
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    monkeypatch.setenv("AWS_SESSION_TOKEN", "testing")
    yield


# ---------------------------------------------------------------------------
# 1. SSM-resolved artifact_path is what gets written to DynamoDB
# ---------------------------------------------------------------------------


class TestArtifactPathFromSSM:
    """The seeder MUST populate ``NodeVersion.artifact_path`` from the SSM
    parameter value, not from the manifest JSON.
    """

    @mock_aws
    def test_seed_version_receives_ssm_artifact_path(self, tmp_path):
        """The definition passed to ``seed_version`` carries the
        S3 key retrieved from SSM."""
        _write_manifest(tmp_path, VALID_MANIFEST_A)

        ssm = boto3.client("ssm", region_name="us-east-1")
        expected_key = "nodes/send-email/2.0.0/abc123def456/handler.zip"
        _put_ssm(ssm, "send-email", "2.0.0", expected_key)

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
            "created": 1,
            "updated": 0,
            "errors": 0,
            "presets_seeded": 0,
            "blocks_seeded": 0,
        }
        mock_repo.seed_version.assert_called_once()

        definition = mock_repo.seed_version.call_args[0][0]
        assert definition.node_id == "send-email"
        assert definition.version == "2.0.0"
        # Critical assertion: artifact_path comes from SSM, not the manifest
        assert definition.artifact_path == expected_key

    @mock_aws
    def test_multiple_versions_each_use_their_own_ssm_value(self, tmp_path):
        """Each ``(node_id, version)`` pair picks up its own SSM parameter,
        not a shared default."""
        _write_manifest(tmp_path, VALID_MANIFEST_A)
        _write_manifest(tmp_path, VALID_MANIFEST_B)

        ssm = boto3.client("ssm", region_name="us-east-1")
        key_a = "nodes/send-email/2.0.0/aaa111bbb222/handler.zip"
        key_b = "nodes/image-generation/1.2.0/ccc333ddd444/handler.zip"
        _put_ssm(ssm, "send-email", "2.0.0", key_a)
        _put_ssm(ssm, "image-generation", "1.2.0", key_b)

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

        # Collect (node_id, artifact_path) pairs from seed_version calls
        pairs = {
            (call.args[0].node_id, call.args[0].artifact_path)
            for call in mock_repo.seed_version.call_args_list
        }
        assert pairs == {
            ("send-email", key_a),
            ("image-generation", key_b),
        }

    @mock_aws
    def test_seeder_ignores_manifest_artifact_path(self, tmp_path):
        """Even if the manifest JSON contains ``artifact_path``, the
        seeder MUST NOT use it. The final written value MUST match SSM."""
        # Construct a manifest that intentionally includes a WRONG artifact_path.
        manifest = {
            **VALID_MANIFEST_A,
            "artifact_path": "s3://WRONG-bucket/WRONG/path/handler.zip",
        }
        _write_manifest(tmp_path, manifest)

        ssm = boto3.client("ssm", region_name="us-east-1")
        ssm_key = "nodes/send-email/2.0.0/correct-hash/handler.zip"
        _put_ssm(ssm, "send-email", "2.0.0", ssm_key)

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
            "created": 1,
            "updated": 0,
            "errors": 0,
            "presets_seeded": 0,
            "blocks_seeded": 0,
        }
        definition = mock_repo.seed_version.call_args[0][0]

        # Final persisted value is SSM, NOT the manifest's wrong path
        assert definition.artifact_path == ssm_key
        assert definition.artifact_path != "s3://WRONG-bucket/WRONG/path/handler.zip"


# ---------------------------------------------------------------------------
# 2. Missing SSM parameter → skip with warning, continue with others
# ---------------------------------------------------------------------------


class TestMissingArtifactFailsTheRun:
    """A buildable node version with no artifact fails the seed, by name.

    This replaced the silent skip: ``source-media-info 1.1.0`` was declared,
    never built, skipped with a warning nobody read, and absent at runtime.
    """

    @mock_aws
    def test_missing_parameter_for_buildable_node_fails_naming_it(self, tmp_path):
        _write_manifest(tmp_path, VALID_MANIFEST_A)
        # NOTE: no SSM parameter is put for send-email/2.0.0

        mock_repo = MagicMock()
        mock_repo.get_node.return_value = None
        mock_search = MagicMock()

        with (
            patch("nodes.workers.seed_catalog.logic.NodeRepository", return_value=mock_repo),
            patch("nodes.workers.seed_catalog.logic.NodeSearchGateway", return_value=mock_search),
            patch("nodes.workers.seed_catalog.logic._publish_event_safe") as mock_publish,
        ):
            from nodes.workers.seed_catalog.logic import MissingArtifactError, seed_catalog

            with pytest.raises(MissingArtifactError) as excinfo:
                seed_catalog(definitions_dir=str(tmp_path))

        assert "send-email" in str(excinfo.value)
        assert "2.0.0" in str(excinfo.value)
        mock_repo.seed_version.assert_not_called()
        mock_search.index_nodes.assert_not_called()
        mock_publish.assert_not_called()

    @mock_aws
    def test_every_missing_artifact_is_reported_and_the_rest_still_seed(self, tmp_path):
        """The run tries every manifest, seeds what it can, then fails once naming all gaps."""
        _write_manifest(tmp_path, VALID_MANIFEST_A)  # NO SSM param — reported
        _write_manifest(tmp_path, VALID_MANIFEST_B)  # HAS SSM param — created

        ssm = boto3.client("ssm", region_name="us-east-1")
        key_b = "nodes/image-generation/1.2.0/ccc333ddd444/handler.zip"
        _put_ssm(ssm, "image-generation", "1.2.0", key_b)

        mock_repo = MagicMock()
        mock_repo.get_node.return_value = None
        mock_search = MagicMock()

        with (
            patch("nodes.workers.seed_catalog.logic.NodeRepository", return_value=mock_repo),
            patch("nodes.workers.seed_catalog.logic.NodeSearchGateway", return_value=mock_search),
            patch("nodes.workers.seed_catalog.logic._publish_event_safe"),
        ):
            from nodes.workers.seed_catalog.logic import MissingArtifactError, seed_catalog

            with pytest.raises(MissingArtifactError, match="1 node version"):
                seed_catalog(definitions_dir=str(tmp_path))

        # image-generation was still seeded before the run failed
        mock_repo.seed_version.assert_called_once()
        definition = mock_repo.seed_version.call_args[0][0]
        assert definition.node_id == "image-generation"
        assert definition.artifact_path == key_b

    @mock_aws
    def test_buildless_node_without_artifact_is_seeded_with_empty_path(self, tmp_path):
        """No ``build`` block ⇒ no artifact expected ⇒ indexed with an empty path."""
        buildless = {k: v for k, v in VALID_MANIFEST_A.items() if k not in ("build", "compute")}
        buildless["execution_pattern"] = "eventbridge"
        _write_manifest(tmp_path, buildless)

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

        assert result["created"] == 1
        assert mock_repo.seed_version.call_args[0][0].artifact_path == ""


# ---------------------------------------------------------------------------
# 3. SSM parameter path follows the {prefix}-{env} convention
# ---------------------------------------------------------------------------


class TestSSMParameterPath:
    """The seeder MUST query the SSM path
    ``/{RESOURCE_PREFIX}/{ENVIRONMENT}/pipeline-nodes/{node_id}/{version}/artifact-s3-key``.
    """

    @mock_aws
    def test_uses_resource_prefix_and_environment(self, tmp_path, monkeypatch):
        """Changing ``RESOURCE_PREFIX`` / ``ENVIRONMENT`` changes which SSM
        path the seeder reads."""
        monkeypatch.setenv("RESOURCE_PREFIX", "custom")
        monkeypatch.setenv("ENVIRONMENT", "staging")

        _write_manifest(tmp_path, VALID_MANIFEST_A)

        ssm = boto3.client("ssm", region_name="us-east-1")
        expected_key = "pipeline-nodes/send-email/2.0.0/staging-hash/handler.zip"
        # Write at the NEW path matching the overridden env vars
        ssm.put_parameter(
            Name="/custom/staging/pipeline-nodes/send-email/2.0.0/artifact-s3-key",
            Value=expected_key,
            Type="String",
        )
        # Also write something at the old default path to prove it is NOT read
        ssm.put_parameter(
            Name=f"{_SSM_PATH_PREFIX}/pipeline-nodes/send-email/2.0.0/artifact-s3-key",
            Value="WRONG-would-be-picked-if-env-ignored",
            Type="String",
        )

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

        definition = mock_repo.seed_version.call_args[0][0]
        assert definition.artifact_path == expected_key


# ---------------------------------------------------------------------------
# 4. A bad preset FAILS THE DEPLOY (it used to be swallowed)
# ---------------------------------------------------------------------------


class TestPresetFailuresFailTheDeploy:
    """``seed_catalog`` must refuse to report success when a preset did not seed.

    ``preset_seeding`` has always described itself as fail-closed and has always
    raised — but this loop caught the exception, counted it as a generic error and
    carried on, so CloudFormation saw UPDATE_COMPLETE with the node present and its
    presets missing. That shipped: two presets sat broken on a live environment, one
    of them for two days, and the only symptom was something absent from a picker.
    """

    @staticmethod
    def _write_preset(manifest_path: Path, preset: dict) -> None:
        presets_dir = manifest_path.parent / "presets"
        presets_dir.mkdir(parents=True, exist_ok=True)
        (presets_dir / f"{preset['preset_id']}.json").write_text(
            json.dumps(preset), encoding="utf-8"
        )

    @mock_aws
    def test_an_invalid_preset_raises_instead_of_counting_an_error(self, tmp_path):
        """The real incident's shape: a description past ``max_length``."""
        manifest_path = _write_manifest(tmp_path, VALID_MANIFEST_A)
        self._write_preset(
            manifest_path,
            {
                "preset_id": "over-long",
                "name": "Over Long",
                "description": "x" * 2001,  # PresetManifest caps this at 2000
                "configuration": {},
            },
        )

        ssm = boto3.client("ssm", region_name="us-east-1")
        _put_ssm(ssm, "send-email", "2.0.0", "nodes/send-email/2.0.0/abc/handler.zip")

        mock_repo = MagicMock()
        mock_repo.get_node.return_value = None

        with (
            patch("nodes.workers.seed_catalog.logic.NodeRepository", return_value=mock_repo),
            patch("nodes.workers.seed_catalog.logic.NodeSearchGateway", return_value=MagicMock()),
            patch("nodes.workers.seed_catalog.logic.PresetRepository", return_value=MagicMock()),
            patch("nodes.workers.seed_catalog.logic._publish_event_safe"),
        ):
            from nodes.workers.seed_catalog.logic import seed_catalog
            from nodes.workers.seed_catalog.preset_seeding import PresetSeedError

            with pytest.raises(PresetSeedError) as exc:
                seed_catalog(definitions_dir=str(tmp_path))

        # The message must name the offending file — a failure that does not say
        # WHICH preset is a failure an operator cannot act on.
        assert "over-long.json" in str(exc.value)

    @mock_aws
    def test_every_bad_preset_is_reported_in_one_run(self, tmp_path):
        """Collected, not raised on the first — otherwise fixing three bad presets
        costs three deploys."""
        manifest_path = _write_manifest(tmp_path, VALID_MANIFEST_A)
        for pid in ("bad-one", "bad-two"):
            self._write_preset(
                manifest_path,
                {
                    "preset_id": pid,
                    "name": pid,
                    "description": "x" * 2001,
                    "configuration": {},
                },
            )
        manifest_b = _write_manifest(tmp_path, VALID_MANIFEST_B)
        self._write_preset(
            manifest_b,
            {
                "preset_id": "bad-three",
                "name": "bad-three",
                "description": "x" * 2001,
                "configuration": {},
            },
        )

        ssm = boto3.client("ssm", region_name="us-east-1")
        _put_ssm(ssm, "send-email", "2.0.0", "nodes/send-email/2.0.0/abc/handler.zip")
        _put_ssm(
            ssm,
            VALID_MANIFEST_B["node_id"],
            VALID_MANIFEST_B["version"],
            "nodes/other/1.0.0/abc/handler.zip",
        )

        mock_repo = MagicMock()
        mock_repo.get_node.return_value = None

        with (
            patch("nodes.workers.seed_catalog.logic.NodeRepository", return_value=mock_repo),
            patch("nodes.workers.seed_catalog.logic.NodeSearchGateway", return_value=MagicMock()),
            patch("nodes.workers.seed_catalog.logic.PresetRepository", return_value=MagicMock()),
            patch("nodes.workers.seed_catalog.logic._publish_event_safe"),
        ):
            from nodes.workers.seed_catalog.logic import seed_catalog
            from nodes.workers.seed_catalog.preset_seeding import PresetSeedError

            with pytest.raises(PresetSeedError) as exc:
                seed_catalog(definitions_dir=str(tmp_path))

        message = str(exc.value)
        # Both manifests are visited; the first failure does not abort the sweep.
        assert "bad-one.json" in message or "bad-two.json" in message
        assert "bad-three.json" in message
        assert "2 preset(s) failed" in message or "3 preset(s) failed" in message

    @mock_aws
    def test_a_clean_catalog_still_returns_counts(self, tmp_path):
        """The new raise must not fire on a healthy tree."""
        _write_manifest(tmp_path, VALID_MANIFEST_A)
        ssm = boto3.client("ssm", region_name="us-east-1")
        _put_ssm(ssm, "send-email", "2.0.0", "nodes/send-email/2.0.0/abc/handler.zip")

        mock_repo = MagicMock()
        mock_repo.get_node.return_value = None

        with (
            patch("nodes.workers.seed_catalog.logic.NodeRepository", return_value=mock_repo),
            patch("nodes.workers.seed_catalog.logic.NodeSearchGateway", return_value=MagicMock()),
            patch("nodes.workers.seed_catalog.logic.PresetRepository", return_value=MagicMock()),
            patch("nodes.workers.seed_catalog.logic._publish_event_safe"),
        ):
            from nodes.workers.seed_catalog.logic import seed_catalog

            result = seed_catalog(definitions_dir=str(tmp_path))

        assert result["created"] == 1
        assert result["errors"] == 0


class TestSeededPresetsAreAnnounced:
    """The seeder wrote system presets and told nobody.

    Every other preset write path emits — the API's create, update, publish,
    deprecate and delete all do — so a consumer built on ``NodePresetCreated`` saw
    tenant activity and was blind to the entire shipped catalog, which is the
    majority of presets in any deployment. That gap only surfaces once something is
    built on the stream, which is why it is worth closing before the preset-usage projection is.
    """

    @staticmethod
    def _write_preset(manifest_path: Path, preset: dict) -> None:
        presets_dir = manifest_path.parent / "presets"
        presets_dir.mkdir(parents=True, exist_ok=True)
        (presets_dir / f"{preset['preset_id']}.json").write_text(
            json.dumps(preset), encoding="utf-8"
        )

    def _run(self, tmp_path, presets: list[dict]):
        """Seed a one-node catalog with the given presets; return the emitted events."""
        manifest_path = _write_manifest(tmp_path, VALID_MANIFEST_A)
        for preset in presets:
            self._write_preset(manifest_path, preset)

        ssm = boto3.client("ssm", region_name="us-east-1")
        _put_ssm(ssm, "send-email", "2.0.0", "nodes/send-email/2.0.0/abc/handler.zip")

        mock_repo = MagicMock()
        mock_repo.get_node.return_value = None
        published: list = []

        # A REAL PresetRepository over a moto table, not a MagicMock: a mocked repo
        # returns a truthy Mock from `get_preset_version`, so every preset reports
        # "unchanged" and the seeded-id list this suite is about would always be
        # empty for the wrong reason.
        import nodes.infra.preset_repository as repo_mod

        dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
        dynamodb.create_table(
            TableName="test-nodes-presets",
            KeySchema=[
                {"AttributeName": "PK", "KeyType": "HASH"},
                {"AttributeName": "SK", "KeyType": "RANGE"},
            ],
            AttributeDefinitions=[
                {"AttributeName": "PK", "AttributeType": "S"},
                {"AttributeName": "SK", "AttributeType": "S"},
            ],
            BillingMode="PAY_PER_REQUEST",
        )
        repo_mod._dynamodb = dynamodb
        preset_repo = repo_mod.PresetRepository(table_name="test-nodes-presets")

        with (
            patch("nodes.workers.seed_catalog.logic.NodeRepository", return_value=mock_repo),
            patch("nodes.workers.seed_catalog.logic.NodeSearchGateway", return_value=MagicMock()),
            patch("nodes.workers.seed_catalog.logic.PresetRepository", return_value=preset_repo),
            patch(
                "nodes.workers.seed_catalog.logic._publish_event_safe",
                side_effect=lambda event, bus: published.append(event),
            ),
        ):
            from nodes.workers.seed_catalog.logic import seed_catalog

            seed_catalog(definitions_dir=str(tmp_path))

        return published

    @mock_aws
    def test_a_seeded_preset_emits_NodePresetCreated(self, tmp_path):
        published = self._run(
            tmp_path,
            [{"preset_id": "web-proxy", "name": "Web Proxy", "configuration": {}}],
        )

        preset_events = [e for e in published if e.detail_type == "NodePresetCreated"]
        assert len(preset_events) == 1
        assert preset_events[0].preset_id == "web-proxy"
        assert preset_events[0].node_id == "send-email"
        # Origin is what identifies these; a seeded preset is never tenant-owned.
        assert preset_events[0].origin == "system"

    @mock_aws
    def test_one_event_per_preset_not_one_per_node(self, tmp_path):
        published = self._run(
            tmp_path,
            [
                {"preset_id": "a", "name": "A", "configuration": {}},
                {"preset_id": "b", "name": "B", "configuration": {}},
            ],
        )

        # A consumer needs the preset id; "3 presets were seeded" is not an event
        # anyone can act on, which is why the seeder now returns the ids.
        ids = sorted(e.preset_id for e in published if e.detail_type == "NodePresetCreated")
        assert ids == ["a", "b"]

    @mock_aws
    def test_tenant_id_is_the_reserved_system_partition_never_a_real_tenant(self, tmp_path):
        published = self._run(
            tmp_path,
            [{"preset_id": "web-proxy", "name": "Web Proxy", "configuration": {}}],
        )

        created = next(e for e in published if e.detail_type == "NodePresetCreated")
        # There is no request context in the seeder and no tenant to attribute a
        # shared-partition preset to; naming a real one would be a lie a consumer
        # could filter on. It used to be left EMPTY, but tenant_id is a required
        # envelope field and the audit worker dead-letters an event without one.
        # SYSTEM is reserved at tenant creation, so it can never collide.
        assert created.tenant_id == "SYSTEM"

    @mock_aws
    def test_the_node_event_is_still_emitted(self, tmp_path):
        published = self._run(
            tmp_path,
            [{"preset_id": "web-proxy", "name": "Web Proxy", "configuration": {}}],
        )

        assert any(e.detail_type == "NodeCreated" for e in published)

    @mock_aws
    def test_a_node_with_no_presets_emits_no_preset_events(self, tmp_path):
        published = self._run(tmp_path, [])

        assert [e for e in published if e.detail_type.startswith("NodePreset")] == []
        assert any(e.detail_type == "NodeCreated" for e in published)


class TestSuppressedEventsAreVisible:
    """A suppressed event must not look like a delivered one.

    ``publish_event`` returns ``None`` when ``EVENT_BUS_NAME`` is unset and swallows
    every publish exception internally. Both are correct for a write path that must
    not fail because telemetry did — but they mean a ``try/except`` around it can
    never fire, so the helper's return value is the ONLY signal that exists.
    """

    def test_a_suppressed_publish_is_logged_with_the_reason(self, caplog, monkeypatch):
        from nodes.domain.events import NodePresetCreated
        from nodes.workers.seed_catalog import logic

        # `publish_event` returning None is exactly what an unset bus produces.
        monkeypatch.setattr(
            "shared_utilities.events.publish_event", lambda event, event_bus_name=None: None
        )

        with caplog.at_level("WARNING"):
            logic._publish_event_safe(
                NodePresetCreated(preset_id="web-proxy", node_id="send-email"), ""
            )

        assert any("suppressed" in record.message.lower() for record in caplog.records)

    def test_a_delivered_publish_logs_nothing(self, caplog, monkeypatch):
        from nodes.domain.events import NodePresetCreated
        from nodes.workers.seed_catalog import logic

        monkeypatch.setattr(
            "shared_utilities.events.publish_event",
            lambda event, event_bus_name=None: "evt-1",
        )

        with caplog.at_level("WARNING"):
            logic._publish_event_safe(
                NodePresetCreated(preset_id="web-proxy", node_id="send-email"), "a-bus"
            )

        assert [r for r in caplog.records if "suppressed" in r.message.lower()] == []
