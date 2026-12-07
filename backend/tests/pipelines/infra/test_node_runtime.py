"""Unit tests for infra.node_runtime.middleware_layer_arns (Part 3.2)."""

from __future__ import annotations

import pytest
from infra.node_runtime import middleware_layer_arns


class TestMiddlewareLayerArns:
    """Pure unit tests — no AWS, no mocks needed."""

    def test_python_runtime_returns_both_layers(self):
        result = middleware_layer_arns(
            "python3.13",
            python_layer_arn="arn:py",
            js_layer_arn="arn:js",
            shared_utils_layer_arn="arn:shared",
        )
        assert result == ["arn:py", "arn:shared"]

    def test_python_runtime_includes_powertools_layer(self):
        """Every Python node gets the AWS-managed Powertools layer last."""
        result = middleware_layer_arns(
            "python3.13",
            python_layer_arn="arn:py",
            js_layer_arn="arn:js",
            shared_utils_layer_arn="arn:shared",
            powertools_layer_arn="arn:powertools",
        )
        assert result == ["arn:py", "arn:shared", "arn:powertools"]

    def test_nodejs_runtime_ignores_powertools_layer(self):
        """JS nodes bundle their own deps — the Python Powertools layer is not attached."""
        result = middleware_layer_arns(
            "nodejs24.x",
            python_layer_arn="arn:py",
            js_layer_arn="arn:js",
            shared_utils_layer_arn="arn:shared",
            powertools_layer_arn="arn:powertools",
        )
        assert result == ["arn:js"]

    def test_python_empty_powertools_filtered(self):
        result = middleware_layer_arns(
            "python3.13",
            python_layer_arn="arn:py",
            js_layer_arn="arn:js",
            shared_utils_layer_arn="arn:shared",
            powertools_layer_arn="",
        )
        assert result == ["arn:py", "arn:shared"]

    def test_nodejs_runtime_returns_only_js_layer(self):
        result = middleware_layer_arns(
            "nodejs24.x",
            python_layer_arn="arn:py",
            js_layer_arn="arn:js",
            shared_utils_layer_arn="arn:shared",
        )
        assert result == ["arn:js"]

    def test_unknown_runtime_returns_empty(self):
        result = middleware_layer_arns(
            "ruby3.3",
            python_layer_arn="arn:py",
            js_layer_arn="arn:js",
            shared_utils_layer_arn="arn:shared",
        )
        assert result == []

    def test_python_empty_arns_filtered(self):
        """Empty ARNs must be excluded from the returned list."""
        result = middleware_layer_arns(
            "python3.13",
            python_layer_arn="",
            js_layer_arn="arn:js",
            shared_utils_layer_arn="arn:shared",
        )
        # python_layer_arn is empty → only shared_utils survives
        assert result == ["arn:shared"]

    def test_python_both_empty_returns_empty(self):
        result = middleware_layer_arns(
            "python3.13",
            python_layer_arn="",
            js_layer_arn="arn:js",
            shared_utils_layer_arn="",
        )
        assert result == []

    def test_nodejs_empty_js_arn_returns_empty(self):
        result = middleware_layer_arns(
            "nodejs24.x",
            python_layer_arn="arn:py",
            js_layer_arn="",
            shared_utils_layer_arn="arn:shared",
        )
        assert result == []

    @pytest.mark.parametrize(
        "runtime",
        ["python3.13", "python3.12", "python3.11"],
    )
    def test_any_python_runtime_prefix_matched(self, runtime: str):
        result = middleware_layer_arns(
            runtime,
            python_layer_arn="arn:py",
            js_layer_arn="arn:js",
            shared_utils_layer_arn="arn:shared",
        )
        assert "arn:py" in result
        assert "arn:shared" in result
        assert "arn:js" not in result

    @pytest.mark.parametrize(
        "runtime",
        ["nodejs24.x", "nodejs20.x", "nodejs18.x"],
    )
    def test_any_nodejs_runtime_prefix_matched(self, runtime: str):
        result = middleware_layer_arns(
            runtime,
            python_layer_arn="arn:py",
            js_layer_arn="arn:js",
            shared_utils_layer_arn="arn:shared",
        )
        assert result == ["arn:js"]
