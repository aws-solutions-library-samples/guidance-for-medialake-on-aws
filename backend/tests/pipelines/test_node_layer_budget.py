"""The five-layer ceiling and layer resolution.

The invariant that shapes this whole module: **overflow and unresolved names
RAISE, they never truncate or skip.** A silently dropped layer produces a function
that ``CreateFunction`` accepts, that reports healthy, and that fails on its first
import — with nothing in the deploy log to explain why. Every test here is about
preferring a loud deploy failure to that.

"""

from __future__ import annotations

import pytest
from infra.node_runtime import (
    MAX_LAYERS_PER_FUNCTION,
    LayerBudgetExceededError,
    LayerResolutionError,
    middleware_layer_arns,
)

MIDDLEWARE = {
    "python_layer_arn": "arn:aws:lambda:us-east-1:1:layer:node-middleware-python:1",
    "js_layer_arn": "arn:aws:lambda:us-east-1:1:layer:node-middleware-js:1",
    "shared_utils_layer_arn": "arn:aws:lambda:us-east-1:1:layer:shared-utilities:1",
    "powertools_layer_arn": "arn:aws:lambda:us-east-1:1:layer:powertools:1",
}


def _arn(name: str, version: int = 1) -> str:
    return f"arn:aws:lambda:us-east-1:1:layer:{name}:{version}"


class TestUnchangedBehaviourWithoutDeclaredLayers:
    def test_python_gets_the_three_middleware_layers(self):
        assert middleware_layer_arns("python3.13", **MIDDLEWARE) == [
            MIDDLEWARE["python_layer_arn"],
            MIDDLEWARE["shared_utils_layer_arn"],
            MIDDLEWARE["powertools_layer_arn"],
        ]

    def test_nodejs_gets_only_the_js_layer(self):
        # JS nodes bundle their deps via esbuild, so no Powertools layer.
        assert middleware_layer_arns("nodejs24.x", **MIDDLEWARE) == [MIDDLEWARE["js_layer_arn"]]

    def test_unknown_runtime_gets_nothing(self):
        assert middleware_layer_arns("provided.al2023", **MIDDLEWARE) == []

    def test_empty_middleware_arns_are_filtered(self):
        result = middleware_layer_arns(
            "python3.13",
            python_layer_arn="",
            js_layer_arn="",
            shared_utils_layer_arn=MIDDLEWARE["shared_utils_layer_arn"],
            powertools_layer_arn="",
        )
        assert result == [MIDDLEWARE["shared_utils_layer_arn"]]

    def test_an_empty_declared_list_changes_nothing(self):
        assert middleware_layer_arns(
            "python3.13", **MIDDLEWARE, node_layer_arns=[]
        ) == middleware_layer_arns("python3.13", **MIDDLEWARE)


class TestDeclaredLayersAreAppended:
    def test_declared_layers_come_after_the_middleware(self):
        """Order matters to Lambda: later layers win on a path collision. Putting
        node-declared layers last makes shadowing the node's own doing and visible
        in the ordering, rather than an accident of resolution order."""
        result = middleware_layer_arns(
            "python3.13", **MIDDLEWARE, node_layer_arns=[_arn("imaging-python")]
        )
        assert result[-1] == _arn("imaging-python")
        assert len(result) == 4

    def test_two_declared_layers_exactly_fill_the_budget(self):
        result = middleware_layer_arns(
            "python3.13",
            **MIDDLEWARE,
            node_layer_arns=[_arn("imaging-python"), _arn("ffmpeg-python")],
        )
        assert len(result) == MAX_LAYERS_PER_FUNCTION == 5

    def test_a_declared_layer_duplicating_middleware_does_not_burn_a_slot(self):
        # Deduped while preserving order, so the budget check sees the count Lambda
        # will actually see.
        result = middleware_layer_arns(
            "python3.13",
            **MIDDLEWARE,
            node_layer_arns=[MIDDLEWARE["shared_utils_layer_arn"], _arn("imaging-python")],
        )
        assert result.count(MIDDLEWARE["shared_utils_layer_arn"]) == 1
        assert len(result) == 4


class TestOverflowRaises:
    def test_three_declared_layers_exceed_the_ceiling(self):
        with pytest.raises(LayerBudgetExceededError) as exc:
            middleware_layer_arns(
                "python3.13",
                **MIDDLEWARE,
                node_layer_arns=[_arn("a"), _arn("b"), _arn("c")],
                node_type="face-detect",
            )
        message = str(exc.value)
        assert "face-detect" in message
        assert "6" in message  # 3 middleware + 3 declared
        # The remedy is stated with the actual headroom, not just "too many".
        assert "at most 2" in message

    def test_the_error_names_both_halves_so_the_cause_is_visible(self):
        with pytest.raises(LayerBudgetExceededError) as exc:
            middleware_layer_arns(
                "python3.13", **MIDDLEWARE, node_layer_arns=[_arn("a"), _arn("b"), _arn("c")]
            )
        message = str(exc.value)
        assert MIDDLEWARE["powertools_layer_arn"] in message
        assert _arn("c") in message

    def test_nodejs_has_more_headroom_and_the_error_reflects_it(self):
        """A JS node gets ONE middleware layer, so four declared layers still fit —
        the guard is arithmetic on the real total, not a hardcoded 'two'."""
        result = middleware_layer_arns(
            "nodejs24.x",
            **MIDDLEWARE,
            node_layer_arns=[_arn("a"), _arn("b"), _arn("c"), _arn("d")],
        )
        assert len(result) == 5
        with pytest.raises(LayerBudgetExceededError):
            middleware_layer_arns(
                "nodejs24.x",
                **MIDDLEWARE,
                node_layer_arns=[_arn("a"), _arn("b"), _arn("c"), _arn("d"), _arn("e")],
            )

    def test_it_never_truncates(self):
        """Explicitly: the failure mode being prevented is a return value of five
        ARNs with the sixth dropped."""
        with pytest.raises(LayerBudgetExceededError):
            middleware_layer_arns(
                "python3.13", **MIDDLEWARE, node_layer_arns=[_arn("a"), _arn("b"), _arn("c")]
            )


class TestUnresolvedNamesRaise:
    def test_an_empty_arn_is_a_resolution_failure_not_an_optional_layer(self):
        with pytest.raises(LayerResolutionError) as exc:
            middleware_layer_arns(
                "python3.13", **MIDDLEWARE, node_layer_arns=[""], node_type="shot-embed"
            )
        message = str(exc.value)
        assert "shot-embed" in message
        # The three causes are named because the remedy differs for each.
        assert "not built yet" in message
        assert "misspelled" in message

    def test_one_unresolved_among_several_still_raises(self):
        # Attaching the resolvable one and dropping the other is exactly the silent
        # partial failure the guard exists for.
        with pytest.raises(LayerResolutionError):
            middleware_layer_arns(
                "python3.13", **MIDDLEWARE, node_layer_arns=[_arn("imaging-python"), ""]
            )

    def test_resolution_is_checked_before_the_budget(self):
        """Both are wrong here; the resolution error is the more actionable one, and
        reporting the budget instead would send an author to trim a list whose real
        problem is a typo."""
        with pytest.raises(LayerResolutionError):
            middleware_layer_arns(
                "python3.13", **MIDDLEWARE, node_layer_arns=["", _arn("b"), _arn("c")]
            )

    def test_an_unknown_runtime_with_declared_layers_still_validates_them(self):
        """No middleware, but a declared layer that cannot be resolved is still a
        deployment fault — the node asked for something it will not get."""
        with pytest.raises(LayerResolutionError):
            middleware_layer_arns("provided.al2023", **MIDDLEWARE, node_layer_arns=[""])
