"""Transform: evaluation, sandbox limits, and the output contract."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import handler as h
import pytest
from medialake_node_core.output_contract import assert_output_matches_manifest
from node_middleware import NodeContractError, NodeInput

_run = h.handler.__wrapped__
_MANIFEST = json.loads((Path(__file__).parents[1] / "node-manifest.json").read_text())


@dataclass
class FakeCtx:
    config: dict[str, Any] = field(default_factory=dict)
    pipeline_id: str = "p-1"
    execution_id: str = "e-1"
    correlation_id: str = "corr-1"
    tenant_id: str = "default"
    node_id: str = "transform"
    instance_id: str = "n_transform"
    logger: Any = field(default_factory=MagicMock)
    retry_attempt: int = 0


def _run_with(expression: str, data: dict[str, Any] | None = None, **extra: Any):
    inputs = NodeInput(data=data or {})
    by_alias = extra.pop("inputs", None)
    if by_alias:
        inputs.inputs = {alias: NodeInput(data=d) for alias, d in by_alias.items()}
    return _run(FakeCtx(config={"expression": expression, **extra}), inputs)


DATA = {
    "name": "The Show",
    "release_year": "2024",
    "items": [{"label": "cat", "confidence": 0.9}, {"label": "dog", "confidence": 0.4}],
}


class TestEvaluation:
    def test_reshape_and_rename(self) -> None:
        out = _run_with('{"title": name, "year": $number(release_year)}', DATA)
        assert out.data == {"result": {"title": "The Show", "year": 2024}}

    def test_index_filter_and_project(self) -> None:
        assert _run_with("items[0].label", DATA).data["result"] == "cat"
        assert _run_with("items[confidence > 0.8].label", DATA).data["result"] == "cat"
        assert _run_with("items.label", DATA).data["result"] == ["cat", "dog"]

    def test_default_for_a_missing_field(self) -> None:
        assert _run_with('language ? language : "en"', DATA).data["result"] == "en"

    def test_reads_every_input_by_alias(self) -> None:
        out = _run_with(
            '$merge([$inputs.probe, {"title": $inputs.tmdb.title}])',
            {"duration": 10},
            inputs={"probe": {"duration": 10, "fps": 25}, "tmdb": {"title": "X"}},
        )
        assert out.data["result"] == {"duration": 10, "fps": 25, "title": "X"}

    def test_scalar_results(self) -> None:
        assert _run_with("$sum(items.confidence)", DATA).data["result"] == pytest.approx(1.3)
        assert _run_with("$count(items) = 2", DATA).data["result"] is True

    def test_output_matches_the_manifest(self) -> None:
        out = _run_with('{"title": name}', DATA)
        assert_output_matches_manifest(out.data, _MANIFEST, handle="output", label="object")


class TestRefusals:
    @pytest.mark.parametrize("fn", ["$now()", "$millis()", "$random()", '$eval("1+1")'])
    def test_nondeterministic_functions_are_refused(self, fn: str) -> None:
        with pytest.raises(NodeContractError, match="not allowed"):
            _run_with(fn, DATA)

    def test_refused_even_when_nested(self) -> None:
        with pytest.raises(NodeContractError, match="not allowed"):
            _run_with('{"at": $now(), "n": name}', DATA)

    def test_syntax_error(self) -> None:
        with pytest.raises(NodeContractError, match="does not parse"):
            _run_with('{"a": ', DATA)

    def test_missing_expression(self) -> None:
        with pytest.raises(NodeContractError, match="required"):
            _run_with("  ", DATA)

    def test_runaway_recursion_is_bounded(self) -> None:
        with pytest.raises(NodeContractError, match="failed"):
            _run_with("($f := function($n){$f($n+1)}; $f(0))", DATA)

    def test_empty_result_fails_by_default(self) -> None:
        with pytest.raises(NodeContractError, match="returned nothing"):
            _run_with("nmae", DATA)

    def test_empty_result_allowed_when_asked(self) -> None:
        assert _run_with("nmae", DATA, allowEmpty=True).data == {"result": None}

    def test_oversized_result_is_refused(self, monkeypatch) -> None:
        monkeypatch.setattr(h, "MAX_RESULT_BYTES", 10)
        with pytest.raises(NodeContractError, match="limit is 10"):
            _run_with("items", DATA)

    def test_returning_a_function_is_refused(self) -> None:
        with pytest.raises(NodeContractError, match="not JSON"):
            _run_with("function($x){$x}", DATA)
