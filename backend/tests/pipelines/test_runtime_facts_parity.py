"""Parity: provisioner runtime_facts must agree with the build-side registry.

The provisioner cannot import ``layers/build_config/node_runtimes.py`` at
runtime (not on the Lambda path), so ``pipelines.domain.runtime_facts`` carries
a Lambda-safe subset. This test loads BOTH and asserts they agree on the
handler + supported architectures for every runtime the registry knows — so a
divergence fails CI, not a deploy.

"""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest
from domain import runtime_facts

_REGISTRY_PATH = (
    Path(__file__).resolve().parents[3] / "layers" / "build_config" / "node_runtimes.py"
)


def _load_registry():
    import sys

    spec = importlib.util.spec_from_file_location("node_runtimes", _REGISTRY_PATH)
    assert spec and spec.loader, f"cannot load {_REGISTRY_PATH}"
    module = importlib.util.module_from_spec(spec)
    # Register before exec so dataclass introspection (which looks the module up
    # in sys.modules by __module__) works under Python 3.14.
    sys.modules["node_runtimes"] = module
    spec.loader.exec_module(module)
    return module


def test_registry_file_exists():
    assert _REGISTRY_PATH.is_file(), f"missing registry: {_REGISTRY_PATH}"


def test_handler_parity_for_every_known_runtime():
    registry = _load_registry()
    for runtime in registry.known_runtimes():
        assert runtime_facts.default_handler(runtime) == registry.default_handler(runtime), (
            f"handler mismatch for {runtime}"
        )


def test_default_architecture_matches():
    registry = _load_registry()
    assert runtime_facts.DEFAULT_ARCHITECTURE == registry.DEFAULT_ARCHITECTURE
    assert runtime_facts.normalize_architecture(None) == "arm64"


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (None, "arm64"),
        ("", "arm64"),
        ("arm64", "arm64"),
        ("aarch64", "arm64"),
        ("x86_64", "x86_64"),
        ("amd64", "x86_64"),
        ("x86-64", "x86_64"),
    ],
)
def test_normalize_architecture(value, expected):
    assert runtime_facts.normalize_architecture(value) == expected


def test_normalize_architecture_rejects_unknown():
    with pytest.raises(ValueError):
        runtime_facts.normalize_architecture("mips")


def test_provided_runtime_uses_bootstrap_handler():
    assert runtime_facts.default_handler("provided.al2023") == "bootstrap"
    assert runtime_facts.default_handler("provided.al2") == "bootstrap"


def test_python_and_node_keep_legacy_handler():
    assert runtime_facts.default_handler("python3.13") == "handler.handler"
    assert runtime_facts.default_handler("nodejs24.x") == "handler.handler"
    # Family fallback for a version pin not explicitly listed.
    assert runtime_facts.default_handler("python3.12") == "handler.handler"
