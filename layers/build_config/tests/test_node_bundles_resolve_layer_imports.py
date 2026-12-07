"""A Node.js node that bundles node-middleware-js must declare every package the layer imports.

The pipeline-node build bundles each Node handler with esbuild and
``NODE_PATH=<node>/node_modules`` (buildspec-pipeline-nodes.yml): the layer has no
node_modules of its own, so its imports resolve only against the node's installed
dependencies. A node version that drops one fails esbuild with "Could not resolve",
which fails PipelineNodeBuildStack and the whole install.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[3]
LAYER = REPO / "layers" / "node-middleware-js" / "nodejs" / "node_middleware"
NODES = REPO / "extensions" / "nodes"

#: `from "pkg"`, `import("pkg")`, `require("pkg")`, and a bare string on the line
#: after a multi-line `await import(` — any third-party specifier.
_SPECIFIER = re.compile(
    r"""(?:from\s+|import\s*\(\s*|require\s*\(\s*|^\s*)["']((?:@[\w.-]+/)?[\w.-]+)[^"']*["']""",
    re.M,
)


def _layer_packages() -> set[str]:
    found: set[str] = set()
    for ts in LAYER.rglob("*.ts"):
        if ts.name.endswith((".test.ts", ".d.ts")):
            continue
        for spec in _SPECIFIER.findall(ts.read_text(encoding="utf-8")):
            if spec.startswith(".") or spec.startswith("node:"):
                continue
            if spec.startswith("@") or spec in {"sharp"}:
                found.add(spec)
    return found


def _bundling_nodes() -> list[Path]:
    """Node-runtime node source dirs whose handler imports the layer."""
    out = []
    for pkg in sorted(NODES.glob("*/*/src/package.json")):
        handler = pkg.parent / "handler.ts"
        if handler.exists() and "node-middleware-js" in handler.read_text(encoding="utf-8"):
            out.append(pkg.parent)
    return out


def test_the_layer_imports_third_party_packages() -> None:
    # Guards the parser: these are imported by the layer today.
    assert {
        "@aws-sdk/client-s3",
        "@aws-sdk/client-dynamodb",
        "@aws-sdk/client-secrets-manager",
    } <= _layer_packages()


def test_there_are_bundling_nodes() -> None:
    assert len(_bundling_nodes()) >= 2


@pytest.mark.parametrize(
    "src", _bundling_nodes(), ids=lambda p: f"{p.parent.parent.name}@{p.parent.name}"
)
def test_node_declares_every_layer_import(src: Path) -> None:
    deps = json.loads((src / "package.json").read_text(encoding="utf-8")).get("dependencies") or {}
    missing = sorted(p for p in _layer_packages() if p not in deps and p != "sharp")
    assert not missing, (
        f"{src.relative_to(REPO)}/package.json does not declare {missing}, which "
        "node-middleware-js imports; esbuild cannot resolve them and the pipeline-node "
        "build fails. Add them to dependencies (and refresh package-lock.json)."
    )
