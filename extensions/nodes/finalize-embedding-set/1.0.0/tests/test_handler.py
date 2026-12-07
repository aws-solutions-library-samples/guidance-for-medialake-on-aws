"""Unit tests for finalize-embedding-set (1.0.0).

Run with:
    PYTHONPATH=layers/node-middleware-python/python pytest \
        extensions/nodes/finalize-embedding-set/1.0.0/tests/ -q
"""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass, field
from typing import Any
from unittest.mock import MagicMock

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from handler import derive_verdict, handler  # noqa: E402
from medialake_node_core.assets import EmbeddingSetAlreadyFinalizedError  # noqa: E402
from medialake_node_core.errors import NodeContractError  # noqa: E402
from node_middleware import NodeInput  # noqa: E402

_finalize = handler.__wrapped__  # bypass the middleware envelope


@dataclass
class FakeCtx:
    config: dict[str, Any] = field(default_factory=dict)
    logger: Any = field(default_factory=MagicMock)
    assets: Any = field(default_factory=MagicMock)
    retry_attempt: int = 0
    node_run_id: str = "nr-1"
    model_invocations: list = field(default_factory=list)
    step_name: str = "finalize"


def _map_result(**overrides) -> dict[str, Any]:
    result = {
        "outcome": "complete",
        "chunk_count": 3,
        "failed_chunk_count": 0,
        "vector_count": 300,
    }
    result.update(overrides)
    return result


def _ctx(**config_overrides) -> FakeCtx:
    config = {"asset_id": "a1", "embedding_set_id": "es_abc"}
    config.update(config_overrides)
    ctx = FakeCtx(config=config)
    ctx.assets.finalize_embedding_set.return_value = {
        "embedding_set_id": "es_abc",
        "status": "ready",
        "vector_count": 300,
    }
    return ctx


class TestDeriveVerdict:
    def test_complete_map_is_ready(self):
        assert derive_verdict(_map_result()) == ("ready", 3, "")

    def test_partial_success_is_a_failed_set(self):
        """Tolerated partial success would leave silent holes in semantic
        search — the embedding set records failed, honestly."""
        status, accounted, reason = derive_verdict(
            _map_result(outcome="partial_success", failed_chunk_count=1)
        )
        assert status == "failed"
        assert accounted == 3
        assert "1 failed chunk" in reason

    def test_missing_outcome_is_a_contract_error(self):
        with pytest.raises(NodeContractError, match="map outcome"):
            derive_verdict({"chunk_count": 3})


class TestHandler:
    def test_writes_ready_with_the_accounted_chunks(self):
        ctx = _ctx()
        output = _finalize(ctx, NodeInput(data=_map_result()))
        ctx.assets.finalize_embedding_set.assert_called_once_with(
            "a1",
            "es_abc",
            status="ready",
            accounted_chunk_count=3,
            vector_count=300,
            failure_reason="",
            # 1.1.0: the set's provenance — this run (and any carried contributions).
            produced_by={"runId": "nr-1"},
        )
        assert output.data["status"] == "ready"
        assert output.data["vector_count"] == 300
        assert output.data["already_finalized"] is False

    def test_failed_map_writes_failed_with_the_evidence(self):
        ctx = _ctx()
        ctx.assets.finalize_embedding_set.return_value = {
            "embedding_set_id": "es_abc",
            "status": "failed",
            "vector_count": 200,
        }
        _finalize(
            ctx,
            NodeInput(
                data=_map_result(outcome="partial_success", failed_chunk_count=1, vector_count=200)
            ),
        )
        kwargs = ctx.assets.finalize_embedding_set.call_args.kwargs
        assert kwargs["status"] == "failed"
        assert "1 failed chunk(s) of 3" in kwargs["failure_reason"]

    def test_redriven_finalize_is_idempotent_not_a_failure(self):
        """Readiness is written exactly once — a 409 means the earlier
        attempt landed, so this attempt succeeds reporting the fact."""
        ctx = _ctx()
        ctx.assets.finalize_embedding_set.side_effect = EmbeddingSetAlreadyFinalizedError(
            "readiness already written"
        )
        output = _finalize(ctx, NodeInput(data=_map_result()))
        assert output.data["already_finalized"] is True

    def test_missing_vector_count_defaults_to_zero(self):
        ctx = _ctx()
        _finalize(ctx, NodeInput(data=_map_result(vector_count=None)))
        assert ctx.assets.finalize_embedding_set.call_args.kwargs["vector_count"] == 0

    def test_missing_identity_config_is_a_contract_error(self):
        with pytest.raises(NodeContractError, match="embedding_set_id"):
            _finalize(FakeCtx(config={"asset_id": "a1"}), NodeInput(data=_map_result()))
