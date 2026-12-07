"""Golden-snapshot regression tests for SfnDefinitionGenerator.

Compiles two pipeline fixtures using the *current* compiler output and
asserts that the ASL is byte-identical to a committed golden snapshot.

Stored goldens: backend/tests/pipelines/golden_asl/
  - linear_three_node.json  — transcode → review (APPROVAL) → publish
  - diamond_dag.json        — ingest → (path_b, path_c) → aggregate

Golden files are auto-generated on first run if absent, then committed.
Subsequent runs compare byte-for-byte against the committed snapshots.
This is the CB-3 safety net: any compiler change that alters linear/diamond
output must update the goldens intentionally.

Running the specific tests:
    cd backend
    uv run pytest tests/pipelines/infra/test_sfn_golden.py \
                  tests/pipelines/infra/test_sfn_handle_adjacency.py -q

To regenerate goldens after an intentional compiler change, delete the
golden files and re-run; they will be recreated from current output.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from domain.models import (
    EdgeConfig,
    ExecutionPattern,
    NodeCategory,
    NodeConfig,
    PipelineSettings,
)
from infra.sfn_generator import SfnDefinitionGenerator

# ---------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------

_GOLDEN_DIR = Path(__file__).resolve().parent.parent / "golden_asl"


# ---------------------------------------------------------------------------
# Helpers — mirror the fixture helpers in test_sfn_generator.py
# ---------------------------------------------------------------------------


def _node(
    instance_id: str,
    alias: str,
    category: NodeCategory = NodeCategory.MEDIA_PROCESSING,
    node_type: str = "test-node",
    configuration: dict | None = None,
    execution_pattern: ExecutionPattern = ExecutionPattern.LAMBDA,
    version: str | None = None,
) -> NodeConfig:
    return NodeConfig(
        instance_id=instance_id,
        node_type=node_type,
        alias=alias,
        category=category,
        execution_pattern=execution_pattern,
        retry_policy=None,
        configuration=configuration or {},
        version=version,
    )


def _edge(
    source: str,
    target: str,
    source_handle: str = "out",
    target_handle: str = "in",
    data_type: str = "any",
) -> EdgeConfig:
    return EdgeConfig(
        id=f"{source}->{target}",
        source=source,
        source_handle=source_handle,
        target=target,
        target_handle=target_handle,
        data_type=data_type,
    )


def _settings() -> PipelineSettings:
    # A pipeline that sets 3 retries; unset, a step reads its node's max_retries (R44).
    return PipelineSettings(retry_attempts=3)


# ---------------------------------------------------------------------------
# Fixture definitions
# (two independent pipelines used for golden snapshot coverage)
# ---------------------------------------------------------------------------


def _linear_three_node() -> tuple[list[NodeConfig], list[EdgeConfig], dict]:
    """transcode → review (APPROVAL) → publish."""
    nodes = [
        _node("n_aaa00001", "transcode"),
        _node(
            "n_bbb00002",
            "review",
            category=NodeCategory.REVIEW,
            execution_pattern=ExecutionPattern.HUMAN_APPROVAL,
        ),
        _node("n_ccc00003", "publish", category=NodeCategory.ASSET_OPERATIONS),
    ]
    edges = [
        _edge("n_aaa00001", "n_bbb00002"),
        _edge("n_bbb00002", "n_ccc00003"),
    ]
    lambda_arns = {
        "transcode": "arn:aws:lambda:us-east-1:111111111111:function:transcode",
        "review": "arn:aws:lambda:us-east-1:111111111111:function:review",
        "publish": "arn:aws:lambda:us-east-1:111111111111:function:publish",
    }
    return nodes, edges, lambda_arns


def _diamond_dag() -> tuple[list[NodeConfig], list[EdgeConfig], dict]:
    """ingest → (path_b, path_c) → aggregate (diamond shape)."""
    nodes = [
        _node("n_d001", "ingest"),
        _node("n_d002", "path_b"),
        _node("n_d003", "path_c", category=NodeCategory.CONTENT_ANALYSIS),
        _node("n_d004", "aggregate"),
    ]
    edges = [
        _edge("n_d001", "n_d002"),
        _edge("n_d001", "n_d003"),
        _edge("n_d002", "n_d004"),
        _edge("n_d003", "n_d004"),
    ]
    return nodes, edges, {}


# ---------------------------------------------------------------------------
# Helper functions
# ---------------------------------------------------------------------------


def _compile(nodes: list[NodeConfig], edges: list[EdgeConfig], lambda_arns: dict) -> dict:
    gen = SfnDefinitionGenerator()
    return gen.generate(nodes, edges, _settings(), lambda_arns=lambda_arns or {})


def _golden_path(name: str) -> Path:
    return _GOLDEN_DIR / f"{name}.json"


def _write_golden(name: str, asl: dict) -> None:
    _GOLDEN_DIR.mkdir(parents=True, exist_ok=True)
    _golden_path(name).write_text(
        json.dumps(asl, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def _read_golden(name: str) -> dict:
    return json.loads(_golden_path(name).read_text(encoding="utf-8"))


def _ensure_golden(name: str, nodes: list[NodeConfig], edges: list[EdgeConfig], arns: dict) -> dict:
    """Return the golden dict for *name*, generating it if it does not exist."""
    path = _golden_path(name)
    if not path.exists():
        asl = _compile(nodes, edges, arns)
        _write_golden(name, asl)
    return _read_golden(name)


# ---------------------------------------------------------------------------
# Golden generation (auto-runs on first pass to create the golden files)
# ---------------------------------------------------------------------------


class TestGenerateGoldens:
    """Write golden files from the current compiler output (auto-seed).

    These tests generate the golden files if they are absent, then validate
    basic structural properties of the freshly generated ASL.  On subsequent
    runs (once the files are committed) these tests simply re-verify the same
    properties without rewriting the files.

    To regenerate goldens after an intentional compiler change:
        1. Delete the golden files under tests/pipelines/golden_asl/
        2. Run this test class: uv run pytest -k TestGenerateGoldens -q
        3. Commit the regenerated files.
    """

    def test_generate_linear_three_node(self) -> None:
        """Generate (if absent) and structurally validate the linear golden."""
        nodes, edges, arns = _linear_three_node()
        _ensure_golden("linear_three_node", nodes, edges, arns)
        golden = _read_golden("linear_three_node")

        assert golden["StartAt"] == "transcode"
        for name in ("transcode", "review", "publish"):
            assert name in golden["States"], f"Expected state '{name}'"

    def test_generate_diamond_dag(self) -> None:
        """Generate (if absent) and structurally validate the diamond golden."""
        nodes, edges, arns = _diamond_dag()
        _ensure_golden("diamond_dag", nodes, edges, arns)
        golden = _read_golden("diamond_dag")

        assert golden["StartAt"] == "ingest"
        # path_b/path_c fan out concurrently → they live inside a Parallel wave.
        assert golden["States"]["Wave_1"]["Type"] == "Parallel"
        branch_starts = {b["StartAt"] for b in golden["States"]["Wave_1"]["Branches"]}
        assert branch_starts == {"path_b", "path_c"}
        for name in ("ingest", "Wave_1", "aggregate"):
            assert name in golden["States"], f"Expected state '{name}'"


# ---------------------------------------------------------------------------
# Golden regression (the hard gate for CB-3)
# ---------------------------------------------------------------------------


class TestGoldenRegression:
    """Byte-identical comparison against committed golden snapshots.

    These tests are the CB-3 safety net: any change to the compiler that alters
    the ASL output for linear/diamond pipelines will fail here, forcing an
    explicit golden regeneration before the change can be merged.
    """

    def test_linear_three_node_matches_golden(self) -> None:
        """Linear three-node pipeline ASL is byte-identical to committed golden."""
        path = _golden_path("linear_three_node")
        if not path.exists():
            pytest.skip("Golden not generated — run TestGenerateGoldens first.")

        nodes, edges, arns = _linear_three_node()
        actual = _compile(nodes, edges, arns)
        golden = _read_golden("linear_three_node")

        assert actual == golden, (
            "ASL output for 'linear_three_node' differs from committed golden.\n"
            "If this is intentional, delete the golden file and re-run to regenerate."
        )

    def test_diamond_dag_matches_golden(self) -> None:
        """Diamond DAG pipeline ASL is byte-identical to committed golden."""
        path = _golden_path("diamond_dag")
        if not path.exists():
            pytest.skip("Golden not generated — run TestGenerateGoldens first.")

        nodes, edges, arns = _diamond_dag()
        actual = _compile(nodes, edges, arns)
        golden = _read_golden("diamond_dag")

        assert actual == golden, (
            "ASL output for 'diamond_dag' differs from committed golden.\n"
            "If this is intentional, delete the golden file and re-run to regenerate."
        )

    def test_golden_linear_start_at(self) -> None:
        """Spot-check: golden linear StartAt is 'transcode'."""
        path = _golden_path("linear_three_node")
        if not path.exists():
            pytest.skip("Golden not generated.")
        assert _read_golden("linear_three_node")["StartAt"] == "transcode"

    def test_golden_linear_has_all_states(self) -> None:
        """Spot-check: golden linear ASL contains all three node states."""
        path = _golden_path("linear_three_node")
        if not path.exists():
            pytest.skip("Golden not generated.")
        golden = _read_golden("linear_three_node")
        for name in ("transcode", "review", "publish"):
            assert name in golden["States"], f"Expected state '{name}' in golden"

    def test_golden_diamond_start_at(self) -> None:
        """Spot-check: golden diamond StartAt is 'ingest'."""
        path = _golden_path("diamond_dag")
        if not path.exists():
            pytest.skip("Golden not generated.")
        assert _read_golden("diamond_dag")["StartAt"] == "ingest"

    def test_golden_diamond_has_all_states(self) -> None:
        """Spot-check: golden diamond ASL contains all four node states."""
        path = _golden_path("diamond_dag")
        if not path.exists():
            pytest.skip("Golden not generated.")
        golden = _read_golden("diamond_dag")
        # path_b/path_c live inside the Parallel wave, not at the top level.
        for name in ("ingest", "Wave_1", "aggregate"):
            assert name in golden["States"], f"Expected state '{name}' in golden"
        branch_starts = {b["StartAt"] for b in golden["States"]["Wave_1"]["Branches"]}
        assert branch_starts == {"path_b", "path_c"}
