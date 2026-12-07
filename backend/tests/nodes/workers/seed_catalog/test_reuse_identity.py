"""Seed-time reuse identity.

Covers the three acceptance criteria:

1. ``code_package_digest`` (SHA-256 of the built artifact, read from the
   build-authored ``artifact-hash`` SSM parameter) is computed and stored on
   the NodeVersion, and ``allow_reuse`` resolves from the explicit
   ``deterministic`` manifest field — absent means ``false`` — with the
   execution pattern only ever forcing it OFF (``agentcore`` → always false),
   never on.
2. Non-executing patterns (eventbridge trigger, task_token, agentcore
   placeholder — no artifact) seed successfully with no digest and
   ``allow_reuse=false``.
3. The three relabeled AI nodes (``analyze-text``, ``generate-text``,
   ``image-generation``) each declare ``deterministic: false`` in their real
   manifests and seed with ``allow_reuse=false``; the manifest-parity checks
   cover the new fields (seeder-computed fields are never read from JSON).

"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import boto3
import pytest
from hypothesis import given
from hypothesis import strategies as st
from moto import mock_aws

# Ensure backend/src is importable for ``nodes.workers.seed_catalog.logic``.
_src = str(Path(__file__).resolve().parents[4] / "src")
if _src not in sys.path:
    sys.path.insert(0, _src)

_REPO_ROOT = Path(__file__).resolve().parents[5]

from nodes.domain.models import (  # noqa: E402
    ExecutionPattern,
    NodeVersionDefinition,
)
from nodes.workers.seed_catalog.logic import _derive_allow_reuse  # noqa: E402

# ---------------------------------------------------------------------------
# Fixtures and helpers
# ---------------------------------------------------------------------------

RESOURCE_PREFIX = "mlake"
ENVIRONMENT = "dev"
_SSM_PATH_PREFIX = f"/{RESOURCE_PREFIX}/{ENVIRONMENT}"

_SHA_HEX = "9f2c" * 16  # 64 hex chars


def _manifest(
    node_id: str = "digest-node",
    version: str = "1.0.0",
    execution_pattern: str = "lambda",
    deterministic: bool | None = None,
    **extra,
) -> dict:
    m = {
        "node_id": node_id,
        "version": version,
        "runtime": "python3.13",
        "category": "media_processing",
        "title": f"{node_id} {version}",
        "description": "Reuse identity test manifest.",
        "icon": "box",
        "execution_pattern": execution_pattern,
        "max_retries": 0,
        "connections": {"inputs": [], "outputs": []},
        "parameters": [],
        "tags": [],
    }
    if deterministic is not None:
        m["deterministic"] = deterministic
    m.update(extra)
    return m


def _write_manifest(base_dir: Path, manifest: dict) -> Path:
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


def _put_artifact_params(
    ssm,
    node_id: str,
    version: str,
    *,
    s3_key: str | None = None,
    artifact_hash: str | None = None,
) -> None:
    base = f"{_SSM_PATH_PREFIX}/pipeline-nodes/{node_id}/{version}"
    if s3_key is not None:
        ssm.put_parameter(
            Name=f"{base}/artifact-s3-key", Value=s3_key, Type="String", Overwrite=True
        )
    if artifact_hash is not None:
        ssm.put_parameter(
            Name=f"{base}/artifact-hash", Value=artifact_hash, Type="String", Overwrite=True
        )


def _run_seeder(tmp_path: Path) -> MagicMock:
    """Run seed_catalog against tmp_path with repo/search mocked; return the repo mock."""
    mock_repo = MagicMock()
    mock_repo.get_node.return_value = None
    mock_search = MagicMock()

    with (
        patch("nodes.workers.seed_catalog.logic.NodeRepository", return_value=mock_repo),
        patch("nodes.workers.seed_catalog.logic.NodeSearchGateway", return_value=mock_search),
        patch("nodes.workers.seed_catalog.logic._publish_event_safe"),
    ):
        from nodes.workers.seed_catalog.logic import seed_catalog  # noqa: PLC0415

        seed_catalog(definitions_dir=str(tmp_path))
    return mock_repo


def _upserted(mock_repo: MagicMock) -> dict[str, NodeVersionDefinition]:
    return {call.args[0].node_id: call.args[0] for call in mock_repo.seed_version.call_args_list}


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("RESOURCE_PREFIX", RESOURCE_PREFIX)
    monkeypatch.setenv("ENVIRONMENT", ENVIRONMENT)
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    monkeypatch.setenv("AWS_SESSION_TOKEN", "testing")
    yield


# ---------------------------------------------------------------------------
# 1. Derivation matrix: deterministic × pattern → allow_reuse
# ---------------------------------------------------------------------------

# Executing patterns where the explicit deterministic flag decides reuse. The two
# container tiers (Fargate, Batch GPU) run the same kind of handler as Lambda —
# where they run does not change whether the work is deterministic.
_DETERMINISM_DECIDES = (
    ExecutionPattern.LAMBDA,
    ExecutionPattern.ECS_FARGATE,
    ExecutionPattern.AWS_BATCH,
)
# Patterns that force reuse off regardless of the manifest declaration.
_ALWAYS_OFF = (
    ExecutionPattern.AGENTCORE,
    ExecutionPattern.EVENTBRIDGE,
    ExecutionPattern.TASK_TOKEN,
)


class TestDeriveAllowReuseMatrix:
    """Full deterministic × execution_pattern derivation matrix."""

    @pytest.mark.parametrize("pattern", _DETERMINISM_DECIDES)
    def test_explicit_true_enables_reuse(self, pattern: ExecutionPattern):
        assert _derive_allow_reuse(True, pattern) is True

    @pytest.mark.parametrize("pattern", list(ExecutionPattern))
    def test_explicit_false_never_enables_reuse(self, pattern: ExecutionPattern):
        assert _derive_allow_reuse(False, pattern) is False

    @pytest.mark.parametrize("pattern", list(ExecutionPattern))
    def test_absent_means_false(self, pattern: ExecutionPattern):
        """Absent ``deterministic`` (None) → never reusable."""
        assert _derive_allow_reuse(None, pattern) is False

    @pytest.mark.parametrize("deterministic", [None, False, True])
    def test_agentcore_always_false(self, deterministic: bool | None):
        """Pattern forces reuse OFF even when the manifest claims deterministic."""
        assert _derive_allow_reuse(deterministic, ExecutionPattern.AGENTCORE) is False

    @pytest.mark.parametrize("pattern", _ALWAYS_OFF)
    @pytest.mark.parametrize("deterministic", [None, False, True])
    def test_non_executing_and_agentcore_always_false(
        self, deterministic: bool | None, pattern: ExecutionPattern
    ):
        assert _derive_allow_reuse(deterministic, pattern) is False

    def test_exhaustive_matrix(self):
        """Byte-for-byte expected truth table over the whole domain."""
        for pattern in ExecutionPattern:
            for deterministic in (None, False, True):
                expected = deterministic is True and pattern in _DETERMINISM_DECIDES
                assert _derive_allow_reuse(deterministic, pattern) is expected, (
                    f"deterministic={deterministic}, pattern={pattern.value}: "
                    f"expected allow_reuse={expected}"
                )

    # -- Property: the pattern can only ever force reuse OFF, never on -----

    @given(
        deterministic=st.sampled_from([None, False, True]),
        pattern=st.sampled_from(list(ExecutionPattern)),
    )
    def test_property_pattern_never_forces_reuse_on(
        self, deterministic: bool | None, pattern: ExecutionPattern
    ):
        result = _derive_allow_reuse(deterministic, pattern)
        # Reuse requires an explicit deterministic=true — no pattern can
        # grant it on its own.
        if deterministic is not True:
            assert result is False
        # And the result never exceeds what the manifest declared.
        assert result <= bool(deterministic)


# ---------------------------------------------------------------------------
# 2. Seeder integration — digest + allow_reuse stamped on the NodeVersion
# ---------------------------------------------------------------------------


class TestSeederStampsReuseIdentity:
    """Digest computed and stored; allow_reuse derived at seed time."""

    @mock_aws
    def test_lambda_deterministic_true_gets_digest_and_reuse(self, tmp_path):
        _write_manifest(tmp_path, _manifest(deterministic=True))

        ssm = boto3.client("ssm", region_name="us-east-1")
        _put_artifact_params(
            ssm,
            "digest-node",
            "1.0.0",
            s3_key="pipeline-nodes/digest-node/1.0.0/abc123/handler.zip",
            artifact_hash=f"sha256:{_SHA_HEX}",
        )

        repo = _run_seeder(tmp_path)
        definition = _upserted(repo)["digest-node"]

        assert definition.code_package_digest == f"sha256:{_SHA_HEX}"
        assert definition.allow_reuse is True
        assert definition.deterministic is True

    @mock_aws
    def test_lambda_deterministic_false_gets_digest_but_no_reuse(self, tmp_path):
        _write_manifest(tmp_path, _manifest(deterministic=False))

        ssm = boto3.client("ssm", region_name="us-east-1")
        _put_artifact_params(
            ssm,
            "digest-node",
            "1.0.0",
            s3_key="pipeline-nodes/digest-node/1.0.0/abc123/handler.zip",
            artifact_hash=f"sha256:{_SHA_HEX}",
        )

        repo = _run_seeder(tmp_path)
        definition = _upserted(repo)["digest-node"]

        assert definition.code_package_digest == f"sha256:{_SHA_HEX}"
        assert definition.allow_reuse is False
        assert definition.deterministic is False

    @mock_aws
    def test_lambda_deterministic_absent_means_no_reuse(self, tmp_path):
        _write_manifest(tmp_path, _manifest(deterministic=None))

        ssm = boto3.client("ssm", region_name="us-east-1")
        _put_artifact_params(
            ssm,
            "digest-node",
            "1.0.0",
            s3_key="pipeline-nodes/digest-node/1.0.0/abc123/handler.zip",
            artifact_hash=f"sha256:{_SHA_HEX}",
        )

        repo = _run_seeder(tmp_path)
        definition = _upserted(repo)["digest-node"]

        assert definition.allow_reuse is False
        assert definition.deterministic is None

    @mock_aws
    def test_bare_hex_hash_is_normalized_to_sha256_prefix(self, tmp_path):
        """A build that wrote the raw hex digest still yields ``sha256:<hex>``."""
        _write_manifest(tmp_path, _manifest(deterministic=True))

        ssm = boto3.client("ssm", region_name="us-east-1")
        _put_artifact_params(
            ssm,
            "digest-node",
            "1.0.0",
            s3_key="pipeline-nodes/digest-node/1.0.0/abc123/handler.zip",
            artifact_hash=_SHA_HEX,  # no "sha256:" prefix
        )

        repo = _run_seeder(tmp_path)
        definition = _upserted(repo)["digest-node"]
        assert definition.code_package_digest == f"sha256:{_SHA_HEX}"

    @mock_aws
    def test_missing_hash_parameter_yields_empty_digest_not_error(self, tmp_path):
        """artifact-s3-key present but artifact-hash absent → digest ""."""
        _write_manifest(tmp_path, _manifest(deterministic=True))

        ssm = boto3.client("ssm", region_name="us-east-1")
        _put_artifact_params(
            ssm,
            "digest-node",
            "1.0.0",
            s3_key="pipeline-nodes/digest-node/1.0.0/abc123/handler.zip",
            # no artifact-hash
        )

        repo = _run_seeder(tmp_path)
        definition = _upserted(repo)["digest-node"]
        assert definition.code_package_digest == ""
        # allow_reuse derivation is independent of digest availability
        assert definition.allow_reuse is True

    @mock_aws
    def test_manifest_supplied_reuse_fields_are_stripped(self, tmp_path):
        """A manifest may not smuggle in seeder-computed reuse identity."""
        _write_manifest(
            tmp_path,
            _manifest(
                deterministic=None,
                allow_reuse=True,  # must be ignored
                code_package_digest="sha256:" + "ff" * 32,  # must be ignored
            ),
        )

        ssm = boto3.client("ssm", region_name="us-east-1")
        _put_artifact_params(
            ssm,
            "digest-node",
            "1.0.0",
            s3_key="pipeline-nodes/digest-node/1.0.0/abc123/handler.zip",
            artifact_hash=f"sha256:{_SHA_HEX}",
        )

        repo = _run_seeder(tmp_path)
        definition = _upserted(repo)["digest-node"]

        # Seeder-computed values win: digest from SSM, reuse derived (absent → false)
        assert definition.code_package_digest == f"sha256:{_SHA_HEX}"
        assert definition.allow_reuse is False


# ---------------------------------------------------------------------------
# 3. Non-executing patterns — no artifact, no digest, allow_reuse=false
# ---------------------------------------------------------------------------


class TestNonExecutingPatterns:
    """Trigger / task_token / agentcore-placeholder nodes seed
    successfully with an empty digest and allow_reuse=false."""

    @mock_aws
    @pytest.mark.parametrize("pattern", ["eventbridge", "task_token", "agentcore"], ids=str)
    def test_seeds_with_no_digest_and_no_reuse(self, tmp_path, pattern):
        _write_manifest(
            tmp_path,
            _manifest(node_id="no-artifact-node", execution_pattern=pattern),
        )
        # NOTE: no SSM parameters at all — no artifact was ever built.

        mock_repo = MagicMock()
        mock_repo.get_node.return_value = None
        mock_search = MagicMock()

        with (
            patch("nodes.workers.seed_catalog.logic.NodeRepository", return_value=mock_repo),
            patch("nodes.workers.seed_catalog.logic.NodeSearchGateway", return_value=mock_search),
            patch("nodes.workers.seed_catalog.logic._publish_event_safe"),
        ):
            from nodes.workers.seed_catalog.logic import seed_catalog  # noqa: PLC0415

            result = seed_catalog(definitions_dir=str(tmp_path))

        # Seeding SUCCEEDS (created, not skipped/error)
        assert result == {
            "created": 1,
            "updated": 0,
            "errors": 0,
            "presets_seeded": 0,
            "blocks_seeded": 0,
        }

        definition = mock_repo.seed_version.call_args[0][0]
        assert definition.code_package_digest == ""
        assert definition.allow_reuse is False

    @mock_aws
    def test_agentcore_with_deterministic_true_still_never_reuses(self, tmp_path):
        """Even a (mislabeled) deterministic agentcore manifest gets reuse forced off."""
        _write_manifest(
            tmp_path,
            _manifest(
                node_id="agent-node",
                execution_pattern="agentcore",
                deterministic=True,
            ),
        )

        repo = _run_seeder(tmp_path)
        definition = _upserted(repo)["agent-node"]
        assert definition.allow_reuse is False


# ---------------------------------------------------------------------------
# 4. The three relabeled AI nodes — real manifests
# ---------------------------------------------------------------------------

_AI_NODE_MANIFESTS = {
    "analyze-text": _REPO_ROOT / "extensions/nodes/analyze-text/1.0.0/node-manifest.json",
    "generate-text": _REPO_ROOT / "extensions/nodes/generate-text/1.0.0/node-manifest.json",
    "image-generation": _REPO_ROOT / "extensions/nodes/image-generation/1.0.0/node-manifest.json",
}


class TestRelabeledAiNodes:
    """The three AI nodes declare deterministic:false and derive allow_reuse=false."""

    @pytest.mark.parametrize("node_id", sorted(_AI_NODE_MANIFESTS), ids=str)
    def test_manifest_declares_deterministic_false(self, node_id):
        path = _AI_NODE_MANIFESTS[node_id]
        assert path.is_file(), f"Missing manifest: {path}"
        data = json.loads(path.read_text(encoding="utf-8"))

        assert data.get("deterministic") is False, (
            f"{node_id}: manifest must declare an explicit 'deterministic: false'"
        )

    @pytest.mark.parametrize("node_id", sorted(_AI_NODE_MANIFESTS), ids=str)
    def test_manifest_validates_and_derives_allow_reuse_false(self, node_id):
        """Manifest-parity for the new fields: the real JSON parses under
        ``NodeVersionDefinition`` and the seed-time derivation is false."""
        data = json.loads(_AI_NODE_MANIFESTS[node_id].read_text(encoding="utf-8"))
        # Mirror the seeder's strip step for seeder-owned fields.
        data.pop("artifact_path", None)
        data.pop("code_package_digest", None)
        data.pop("allow_reuse", None)

        definition = NodeVersionDefinition.model_validate(data)

        assert definition.deterministic is False
        assert _derive_allow_reuse(definition.deterministic, definition.execution_pattern) is False
        # Defaults before the seeder stamps them
        assert definition.code_package_digest == ""
        assert definition.allow_reuse is False

    @mock_aws
    def test_ai_nodes_seed_with_allow_reuse_false(self, tmp_path):
        """End-to-end: copy the three real manifests and run the seeder."""
        ssm = boto3.client("ssm", region_name="us-east-1")

        for node_id, src in _AI_NODE_MANIFESTS.items():
            data = json.loads(src.read_text(encoding="utf-8"))
            _write_manifest(tmp_path, data)
            if data["execution_pattern"] == "lambda":
                # Lambda-relabeled AI nodes need an artifact to not be skipped.
                _put_artifact_params(
                    ssm,
                    node_id,
                    data["version"],
                    s3_key=f"pipeline-nodes/{node_id}/{data['version']}/abc/handler.zip",
                    artifact_hash=f"sha256:{_SHA_HEX}",
                )

        repo = _run_seeder(tmp_path)
        upserted = _upserted(repo)

        assert set(upserted) == set(_AI_NODE_MANIFESTS), (
            f"Expected all three AI nodes to seed; got {sorted(upserted)}"
        )
        for node_id, definition in upserted.items():
            assert definition.deterministic is False, node_id
            assert definition.allow_reuse is False, node_id


# ---------------------------------------------------------------------------
# 5. Manifest parity — every shipped manifest is coherent on the new fields
# ---------------------------------------------------------------------------


class TestShippedManifestParity:
    """Every real ``extensions/nodes/**/node-manifest.json`` stays valid with
    the new fields, and none tries to author seeder-computed values."""

    @pytest.mark.parametrize(
        "manifest_path",
        sorted((_REPO_ROOT / "extensions" / "nodes").rglob("node-manifest.json")),
        ids=lambda p: f"{p.parent.parent.name}@{p.parent.name}",
    )
    def test_manifest_parses_and_never_authors_reuse_identity(self, manifest_path: Path):
        data = json.loads(manifest_path.read_text(encoding="utf-8"))

        # Seeder-computed fields must not be authored in manifest JSON.
        assert "code_package_digest" not in data, (
            f"{manifest_path}: 'code_package_digest' is seeder-computed — remove it"
        )
        assert "allow_reuse" not in data, (
            f"{manifest_path}: 'allow_reuse' is seeder-derived — declare 'deterministic' instead"
        )

        # deterministic, when present, must be a boolean.
        if "deterministic" in data:
            assert isinstance(data["deterministic"], bool), (
                f"{manifest_path}: 'deterministic' must be a boolean"
            )

        # Full parse under the seeder's validation model (same strip step).
        # Manifests for categories not yet registered in NodeCategory belong
        # to in-flight stories — the reuse-identity invariants above still
        # hold, but the full parse is deferred until their category lands.
        from nodes.domain.models import NodeCategory  # noqa: PLC0415

        if data.get("category") not in set(NodeCategory):
            pytest.skip(f"category {data.get('category')!r} not yet in NodeCategory")

        data.pop("artifact_path", None)
        definition = NodeVersionDefinition.model_validate(data)

        # Derivation is total and sound for every shipped manifest.
        allow_reuse = _derive_allow_reuse(definition.deterministic, definition.execution_pattern)
        if definition.execution_pattern != ExecutionPattern.LAMBDA:
            assert allow_reuse is False or definition.execution_pattern in (
                ExecutionPattern.ECS_FARGATE,
                ExecutionPattern.AWS_BATCH,
            )
        if definition.deterministic is not True:
            assert allow_reuse is False
