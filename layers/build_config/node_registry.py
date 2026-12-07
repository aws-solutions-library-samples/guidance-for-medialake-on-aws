"""Derive the node build set from the manifests — the registry that used to be a file.

``extensions/nodes/pipeline-node-manifest.json`` pinned which node versions get
built. It had to agree with 139 ``node-manifest.json`` files and did not: one
lambda version was declared, never pinned, never built, and silently absent at
runtime. Now a version is in the build set iff its manifest carries a ``build``
block. This module is the only reader of that fact for the build path.

Dependency-free pure Python (like ``node_runtimes``) so the buildspecs can run it
from a bare CodeBuild image::

    python layers/build_config/node_registry.py --emit > /tmp/build-manifest.json

and CDK / tests can import :func:`derive_build_entries`.

Entry shape is what the buildspecs' ``jq`` and ``change_detection`` already read::

    {"node_id", "version", "runtime", "build", "architecture", "handler",
     "source_path" (repo-relative), "packaging", "dockerfile"}

"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from node_runtimes import resolve as resolve_runtime

__all__ = ["BuildEntry", "derive_build_entries", "emit_build_manifest", "nodes_root"]


def nodes_root(repo_root: Path | None = None) -> Path:
    root = repo_root or Path(__file__).resolve().parents[2]
    return root / "extensions" / "nodes"


@dataclass(frozen=True)
class BuildEntry:
    node_id: str
    version: str
    runtime: str
    source_path: str  # repo-relative, as the buildspecs and change_detection expect
    build: str | None = None  # build strategy (node_runtimes.BUILD_*)
    architecture: str | None = None
    handler: str | None = None
    packaging: str | None = None  # "container" when an image build
    dockerfile: str | None = None
    build_assets: list[dict[str, Any]] | None = None  # bring-your-own files (container only)

    def as_registry_dict(self) -> dict[str, Any]:
        """The legacy registry entry shape: only keys with values, in the legacy order."""
        out: dict[str, Any] = {
            "node_id": self.node_id,
            "version": self.version,
            "runtime": self.runtime,
        }
        for k in ("build", "architecture", "handler"):
            v = getattr(self, k)
            if v is not None:
                out[k] = v
        out["source_path"] = self.source_path
        for k in ("packaging", "dockerfile", "build_assets"):
            v = getattr(self, k)
            if v is not None:
                out[k] = v
        return out


class DerivationError(ValueError):
    pass


def _entry_for(manifest_path: Path, data: dict[str, Any], repo_root: Path) -> BuildEntry | None:
    build = data.get("build")
    if build is None:
        return None
    if not isinstance(build, dict):
        raise DerivationError(f"{manifest_path}: build must be a mapping")
    version_dir = manifest_path.parent
    node_id, version = version_dir.parent.name, version_dir.name
    if data.get("node_id") != node_id or data.get("version") != version:
        raise DerivationError(
            f"{manifest_path}: directory says {node_id}/{version} but manifest declares "
            f"{data.get('node_id')}/{data.get('version')} (G5)"
        )
    rel = str(build.get("source_path", "src")).strip("/")
    src = version_dir if rel in ("", ".") else version_dir / rel
    if not src.exists():
        raise DerivationError(f"{manifest_path}: build.source_path {rel!r} does not exist")
    # The build context is the version directory's own tree: a source_path that
    # climbs out of it would build (and ship) code the version does not declare.
    if not src.resolve().is_relative_to(version_dir.resolve()):
        raise DerivationError(
            f"{manifest_path}: build.source_path {rel!r} leaves the version directory"
        )
    runtime = data.get("runtime")
    if not runtime:
        raise DerivationError(f"{manifest_path}: a buildable node must declare runtime")
    strategy = build.get("strategy")
    if strategy is None:
        # Default from the runtime, as the buildspec's own fallback did.
        strategy = resolve_runtime(runtime).build_strategy
        emit_strategy = None  # legacy registry left python/node implicit
    else:
        emit_strategy = strategy
    packaging = build.get("packaging")
    if packaging not in (None, "zip", "container"):
        # The strict manifest model refuses this at seed time; the buildspec derives
        # from raw JSON and must not quietly turn a typo into a zip build.
        raise DerivationError(
            f"{manifest_path}: build.packaging must be 'zip' or 'container', got {packaging!r}"
        )
    return BuildEntry(
        node_id=node_id,
        version=version,
        runtime=runtime,
        source_path=src.relative_to(repo_root).as_posix(),
        build=emit_strategy,
        architecture=build.get("architecture"),
        handler=build.get("handler"),
        packaging=packaging if packaging == "container" else None,
        dockerfile=build.get("dockerfile"),
        build_assets=list(build["build_assets"]) if build.get("build_assets") else None,
    )


def derive_build_entries(repo_root: Path | None = None) -> list[BuildEntry]:
    """Every node version whose manifest carries a ``build`` block, in path order."""
    root = repo_root or Path(__file__).resolve().parents[2]
    entries: list[BuildEntry] = []
    for manifest in sorted(nodes_root(root).glob("*/*/node-manifest.json")):
        data = json.loads(manifest.read_text(encoding="utf-8"))
        entry = _entry_for(manifest, data, root)
        if entry is not None:
            entries.append(entry)
    return entries


def emit_build_manifest(repo_root: Path | None = None) -> dict[str, Any]:
    """The legacy ``{"nodes": [...]}`` document, derived."""
    return {"nodes": [e.as_registry_dict() for e in derive_build_entries(repo_root)]}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description="Derive the node build manifest from node-manifest.json files."
    )
    ap.add_argument(
        "--emit", action="store_true", help="print the derived {nodes: [...]} document as JSON"
    )
    ap.add_argument("--repo-root", type=Path, default=None)
    args = ap.parse_args(argv)
    try:
        doc = emit_build_manifest(args.repo_root)
    except DerivationError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    if args.emit:
        json.dump(doc, sys.stdout, indent=2)
        sys.stdout.write("\n")
    else:
        print(f"{len(doc['nodes'])} buildable node versions")
    return 0


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    raise SystemExit(main())
