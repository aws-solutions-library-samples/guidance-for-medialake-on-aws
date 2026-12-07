"""End-to-end seeder test against the shipped node manifests.


Exercises ``seed_catalog`` against a moto-mocked AWS environment where
every one of the ``(node_id, version)`` pairs shipped under
``extensions/nodes/`` has a matching SSM artifact parameter populated.
Verifies the final return dict reports every shipped manifest created
and that ``NodeSearchGateway.index_nodes`` is called once, in bulk, with
one document per ``node_id`` drawn from the expected catalog.

The test synthesizes a temporary ``extensions/nodes/`` tree under
``tmp_path`` with minimal ``node-manifest.json`` files. We do NOT read
the real manifests from ``extensions/nodes/`` — the minimal manifests are
sufficient to drive ``NodeVersionDefinition`` validation and keep the test
hermetic.

The real node pairs (from) resolve to 10 DISTINCT
``node_id`` values because ``send-email`` ships 3 versions and
``schedule-trigger`` ships 3 versions. ``NodeSearchGateway.index_nodes``
receives one document per distinct ``node_id``, and that set is the
10 distinct IDs.
The set-subset assertion in task 5.3 is interpreted accordingly.

``NodeSearchGateway`` and ``NodeRepository`` are patched at the
``nodes.workers.seed_catalog.logic`` module boundary so the seeder's
``NodeRepository`` / ``NodeSearchGateway`` constructors produce mock
instances. This avoids any real OpenSearch or DynamoDB contact. The
``publish_event`` helper is similarly patched out so cross-domain event
publishing does not run.

SSM is backed by moto — the seeder's internal ``boto3.client("ssm")``
call hits the same mock and resolves each artifact parameter to a
content-addressed ``pipeline-nodes/{node_id}/{version}/abc123/handler.zip``
S3 key.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import boto3
import pytest
from moto import mock_aws

# ---------------------------------------------------------------------------
# Load ``infra/constants.py`` by absolute path.
#
# The nodes conftest puts ``backend/src/nodes/`` on ``sys.path``, which
# registers a top-level ``infra`` package pointing at the nodes' own
# ``infra/`` subpackage. That shadows the repo-root ``infra/`` CDK module,
# so ``from infra.constants import SSMPaths`` would resolve to the wrong
# package here. We side-step the collision by loading the real
# ``infra/constants.py`` file by its absolute path (same pattern as
# ``test_ssm_path_parity.py``).
# ---------------------------------------------------------------------------

_REPO_ROOT = Path(__file__).resolve().parents[5]
# ``infra/constants`` is a package (refactored from the former single-file
# ``constants.py``); load its ``__init__.py`` with package-aware submodule
# search locations so its relative imports resolve.
_CONSTANTS_PATH = _REPO_ROOT / "infra" / "constants" / "__init__.py"

_spec = importlib.util.spec_from_file_location(
    "medialake_infra_constants_all_manifests",
    _CONSTANTS_PATH,
    submodule_search_locations=[str(_CONSTANTS_PATH.parent)],
)
assert _spec is not None and _spec.loader is not None, (
    f"Could not load infra/constants.py at {_CONSTANTS_PATH}"
)
_constants = importlib.util.module_from_spec(_spec)
sys.modules["medialake_infra_constants_all_manifests"] = _constants
# ``infra/constants/__init__.py`` imports its own submodules ABSOLUTELY
# (``from constants._auth import ...``), so the alias above is not enough — the
# interpreter must be able to resolve the name ``constants``. See the same
# comment in ``test_ssm_path_parity.py``: without this the module fails to
# COLLECT, and a collection error is reported separately from failures, which is
# how this file sat unrun.
sys.modules.setdefault("constants", _constants)
_INFRA_DIR = str(_REPO_ROOT / "infra")
_path_added = _INFRA_DIR not in sys.path
if _path_added:
    sys.path.insert(0, _INFRA_DIR)
try:
    _spec.loader.exec_module(_constants)
finally:
    if _path_added:
        sys.path.remove(_INFRA_DIR)
SSMPaths = _constants.SSMPaths


# ---------------------------------------------------------------------------
# Test fixtures — the shipped ``(node_id, version)`` pairs.
# ---------------------------------------------------------------------------

# The shipped node manifests. Each tuple is
# ``(node_id, version, category)`` — categories match the real
# ``extensions/nodes/*/node-manifest.json`` files exactly so the
# minimal test manifests would still validate against ``NodeCategory``
# if anything downstream cares.
#
# Note: switch-case (1.0.0) was removed; replaced by conditional-branch (1.0.0).
SHIPPED_MANIFESTS: list[tuple[str, str, str]] = [
    ("send-email", "1.0.0", "flow"),
    ("send-email", "1.1.0", "flow"),
    ("send-email", "2.0.0", "flow"),
    ("schedule-trigger", "1.0.0", "trigger"),
    ("schedule-trigger", "1.1.0", "trigger"),
    ("schedule-trigger", "1.2.0", "trigger"),
    ("image-generation", "1.2.0", "content_generation"),
    ("image-metadata-extract", "1.0.0", "media_processing"),
    ("connector-event-trigger", "1.0.0", "trigger"),
    ("connector-ingest-trigger", "1.0.0", "trigger"),
    ("manual-trigger", "1.0.0", "trigger"),
    ("pipeline-event-trigger", "1.0.0", "trigger"),
    ("service-event-trigger", "1.0.0", "trigger"),
    ("conditional-branch", "1.0.0", "flow"),
]

# The set of distinct ``node_id`` values across the pairs (``send-email``
# and ``schedule-trigger`` each contribute 3 versions).
EXPECTED_NODE_IDS: set[str] = {node_id for node_id, _version, _category in SHIPPED_MANIFESTS}


def _minimal_manifest(node_id: str, version: str, category: str) -> dict:
    """Build the smallest JSON shape that passes ``NodeVersionDefinition`` validation.

    The seeder reads only ``node_id``, ``version``, ``runtime``,
    ``category``, ``title``, ``execution_pattern``, and a few other
    optional fields. We deliberately omit ``artifact_path`` — the
    seeder strips any manifest-provided value and resolves from SSM.
    """
    return {
        "node_id": node_id,
        "version": version,
        "runtime": "python3.13",
        "category": category,
        "title": f"{node_id} {version}",
        "description": "Minimal test manifest.",
        "icon": "box",
        "execution_pattern": "lambda",
        "compute": {"type": "lambda", "timeout_seconds": 30},
        "max_retries": 0,
        "connections": {"inputs": [], "outputs": []},
        "parameters": [],
        "tags": [],
    }


# ---------------------------------------------------------------------------
# Pytest fixtures
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    """Environment required for moto and for the seeder's SSM path helper.

    Matches the deployed ``<prefix>-dev`` convention:
    ``RESOURCE_PREFIX=medialake`` and ``ENVIRONMENT=dev`` resolve to SSM
    paths rooted at ``/{resource_prefix}/{environment}/pipeline-nodes/...``, which is
    byte-for-byte equal to what
    ``SSMPaths.pipeline_node_artifact_s3_key("medialake", "dev", ...)``
    produces.
    """
    monkeypatch.setenv("RESOURCE_PREFIX", "medialake")
    monkeypatch.setenv("ENVIRONMENT", "dev")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    # moto requires dummy credentials in the environment.
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    monkeypatch.setenv("AWS_SESSION_TOKEN", "testing")
    yield


@pytest.fixture
def extensions_nodes_tree(tmp_path: Path) -> Path:
    """Create a temp ``extensions/nodes/`` tree with minimal manifests.

    Structure mirrors the real repository layout:

        tmp_path/
          send-email/
            1.0.0/node-manifest.json
            1.1.0/node-manifest.json
            2.0.0/node-manifest.json
          schedule-trigger/
            1.0.0/node-manifest.json
            ...

    Returns the base directory to pass as ``definitions_dir`` to
    ``seed_catalog``.
    """
    for node_id, version, category in SHIPPED_MANIFESTS:
        node_dir = tmp_path / node_id / version
        node_dir.mkdir(parents=True, exist_ok=True)
        manifest_path = node_dir / "node-manifest.json"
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
        manifest_path.write_text(
            json.dumps(_minimal_manifest(node_id, version, category)),
            encoding="utf-8",
        )
    return tmp_path


# ---------------------------------------------------------------------------
# The seeder test — combines tasks 5.1, 5.2, 5.3
# ---------------------------------------------------------------------------


@mock_aws
def test_seed_catalog_processes_all_shipped_manifests(extensions_nodes_tree: Path) -> None:
    """End-to-end seeder run against all shipped manifests.


    Given:
      - A temp ``extensions/nodes/`` tree with minimal manifests
        matching the real shipped ``(node_id, version)`` catalog.
      - SSM Parameter Store (moto-mocked) populated with one
        ``artifact-s3-key`` parameter per manifest, at the path produced
        by ``SSMPaths.pipeline_node_artifact_s3_key("medialake", "dev", ...)``.
      - ``NodeRepository`` and ``NodeSearchGateway`` patched at the
        seeder module boundary so constructor calls return ``MagicMock``
        instances (no real DynamoDB / OpenSearch contact).

    When:
      - ``seed_catalog(definitions_dir=<temp tree>)`` runs once.

    Then:
      - Return dict reports every shipped manifest created.
      - ``NodeSearchGateway.index_nodes`` is called once, one document per node.
      - Every ``node_id`` in that call is a member of the
        expected catalog (``EXPECTED_NODE_IDS``, 10 distinct values).
      - The set of observed distinct ``node_id``s equals the expected
        catalog — every shipped node is represented at least once.
    """
    # 1. Populate SSM with the artifact parameters, each keyed by the
    #    path the seeder will look under (the ``pipeline-nodes/`` prefix
    # fixed by). Values are synthesized content-addressed S3
    #    keys — shape does not matter for this test, only presence.
    ssm = boto3.client("ssm", region_name="us-east-1")
    for node_id, version, _category in SHIPPED_MANIFESTS:
        param_name = SSMPaths.pipeline_node_artifact_s3_key("medialake", "dev", node_id, version)
        ssm.put_parameter(
            Name=param_name,
            Value=f"pipeline-nodes/{node_id}/{version}/abc123/handler.zip",
            Type="String",
            Overwrite=True,
        )

    # 2. Build mock instances up-front so we can inspect call args after
    #    ``seed_catalog`` returns. ``get_node`` returning ``None`` means
    #    every manifest is treated as newly-created (not an update).
    mock_repo = MagicMock()
    mock_repo.get_node.return_value = None
    mock_search = MagicMock()
    mock_search.reset_index.return_value = None

    # 3. Patch the seeder's class-level references so constructing
    #    ``NodeRepository()`` and ``NodeSearchGateway()`` inside
    #    ``seed_catalog`` returns the mocks. ``_publish_event_safe`` is
    #    patched out to avoid cross-domain event publishing.
    with (
        patch(
            "nodes.workers.seed_catalog.logic.NodeRepository",
            return_value=mock_repo,
        ),
        patch(
            "nodes.workers.seed_catalog.logic.NodeSearchGateway",
            return_value=mock_search,
        ),
        patch("nodes.workers.seed_catalog.logic._publish_event_safe"),
    ):
        from nodes.workers.seed_catalog.logic import seed_catalog  # noqa: PLC0415

        result = seed_catalog(definitions_dir=str(extensions_nodes_tree))

    # 4. assertions.
    # `presets_seeded` was added to the seeder's return value later; asserted
    # explicitly rather than dropped from the comparison, so a future key is
    # still caught by the equality check.
    assert result == {
        "created": len(SHIPPED_MANIFESTS),
        "updated": 0,
        "errors": 0,
        "presets_seeded": 0,
        "blocks_seeded": 0,
    }, f"Expected all {len(SHIPPED_MANIFESTS)} manifests to be created; got {result!r}"

    # Indexed once, in bulk, with one document per node: the index is keyed by
    # ``node_id``, so the last manifest processed for a node supplies its document.
    mock_search.index_nodes.assert_called_once()
    observed_node_ids = [node.node_id for node in mock_search.index_nodes.call_args.args[0]]
    assert len(observed_node_ids) == len(set(observed_node_ids)), (
        f"index_nodes received duplicate node_ids: {observed_node_ids}"
    )

    # Every observed node_id must belong to the expected catalog
    # (ordering-agnostic — we compare sets). Because manifests map
    # to 10 distinct node_ids (``send-email`` × 3, ``schedule-trigger`` × 3,
    # and 9 singletons), the set of observed ids is ``EXPECTED_NODE_IDS``.
    observed_set = set(observed_node_ids)
    assert observed_set <= EXPECTED_NODE_IDS, (
        f"Observed unexpected node_ids: {observed_set - EXPECTED_NODE_IDS}"
    )
    assert observed_set == EXPECTED_NODE_IDS, (
        f"Missing expected node_ids: {EXPECTED_NODE_IDS - observed_set}"
    )

    # Sanity on the repo interactions too — one version written and one
    # definition pointers refreshed.
    assert mock_repo.seed_version.call_count == len(SHIPPED_MANIFESTS)
    assert mock_repo.upsert_definition.call_count == len(SHIPPED_MANIFESTS)
