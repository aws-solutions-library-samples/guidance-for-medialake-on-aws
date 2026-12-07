"""Structural tests for the ``medialake_node_core`` extraction.

* The core namespace exposes the context/I-O dataclasses, S3 helpers,
  correlation, error classes, event publishing, and service clients.
* No core module imports ``signal`` or touches Lambda context — the
  ``@node_handler`` decorator and SIGALRM guard remain Lambda-tier.
* All historical ``node_middleware`` imports keep resolving (backward
  compatibility), including sub-module paths, and both paths share the
  same module objects (so ``unittest.mock.patch`` keeps working).
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path

_CORE_DIR = Path(__file__).resolve().parent.parent / "python" / "medialake_node_core"

#: Modules that must exist in the runtime-agnostic core.
_CORE_MODULES = [
    "context",
    "correlation",
    "s3_helpers",
    "assets",
    "events",
    "errors",
    "http_client",
    "models",
    "secrets",
    "time_helpers",
    "asset_preflight",
    "cues",
]

#: Imports forbidden in the core — they are Lambda-tier concerns.
_FORBIDDEN_IMPORTS = {"signal"}


class TestCoreIsRuntimeAgnostic:
    def test_all_core_modules_exist(self) -> None:
        for name in _CORE_MODULES:
            assert (_CORE_DIR / f"{name}.py").exists(), name

    def test_no_lambda_tier_imports_in_core(self) -> None:
        """The core must never import signal (SIGALRM is Lambda-tier)."""
        for path in _CORE_DIR.glob("*.py"):
            tree = ast.parse(path.read_text())
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    names = {a.name.split(".")[0] for a in node.names}
                elif isinstance(node, ast.ImportFrom):
                    names = {(node.module or "").split(".")[0]}
                else:
                    continue
                forbidden = names & _FORBIDDEN_IMPORTS
                assert not forbidden, f"{path.name} imports {forbidden}"

    def test_core_never_imports_node_middleware(self) -> None:
        """The dependency arrow points one way: Lambda tier -> core."""
        for path in _CORE_DIR.glob("*.py"):
            tree = ast.parse(path.read_text())
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom):
                    module = node.module or ""
                    assert not module.startswith("node_middleware"), path.name
                elif isinstance(node, ast.Import):
                    for alias in node.names:
                        assert not alias.name.startswith("node_middleware"), path.name


class TestBackwardCompatibility:
    def test_top_level_imports_resolve(self) -> None:
        from node_middleware import (  # noqa: F401
            AssetAccessor,
            EventPublisher,
            HttpClient,
            NodeContext,
            NodeError,
            NodeInput,
            NodeOutput,
            S3Helpers,
            TimeHelpers,
            node_handler,
            resolve_correlation_id,
            resolve_secrets,
        )

    def test_submodule_paths_alias_core_modules(self) -> None:
        """``node_middleware.<mod>`` and ``medialake_node_core.<mod>`` are the same object."""
        import node_middleware  # noqa: F401 — installs the aliases

        for name in _CORE_MODULES:
            legacy = __import__(f"node_middleware.{name}", fromlist=[name])
            core = __import__(f"medialake_node_core.{name}", fromlist=[name])
            assert legacy is core, name
            assert (
                sys.modules[f"node_middleware.{name}"] is sys.modules[f"medialake_node_core.{name}"]
            ), name

    def test_error_classes_importable_from_both_namespaces(self) -> None:
        from medialake_node_core import NodeThrottledError as CoreThrottled
        from node_middleware import NodeThrottledError as LegacyThrottled

        assert CoreThrottled is LegacyThrottled

    def test_lambda_tier_symbols_stay_in_node_middleware(self) -> None:
        """@node_handler and the SIGALRM guard are NOT in the core namespace."""
        import medialake_node_core

        assert not hasattr(medialake_node_core, "node_handler")
        assert not (_CORE_DIR / "decorator.py").exists()
        assert not (_CORE_DIR / "async_wait.py").exists()
