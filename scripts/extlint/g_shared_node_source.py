"""G28 — shared node source: no two node folders hold the same handler.

Two copies of one handler drift: a fix lands in one and the other keeps the bug, and
nothing says so. A node that runs another node's handler on other compute holds no
``src/`` of its own; its Dockerfile copies the other node's (audio-normalize-fargate
copies ``audio-normalize/1.0.0/src/``), and the container buildspec hashes that copied
tree so the image rebuilds when it changes.

Versions of ONE node may repeat a handler byte for byte (a version that changes only its
manifest), so only handlers in different node folders are compared.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

from .common import GateResult
from .gates_release import Context


def _handlers(nodes_root: Path) -> list[Path]:
    """Every ``<node>/<version>/src/handler.*`` file, in a stable order."""
    return sorted(p for p in nodes_root.glob("*/*/src/handler.*") if p.is_file())


def find_shared_handlers(nodes_root: Path) -> list[tuple[Path, Path]]:
    """Pairs ``(first, other)`` of byte-identical handlers in different node folders.

    ``first`` is the earliest such handler in path order; each later copy is paired
    with it, so a handler copied into three folders gives two pairs.
    """
    first_by_digest: dict[tuple[str, str], Path] = {}
    pairs: list[tuple[Path, Path]] = []
    for path in _handlers(nodes_root):
        key = (path.name, hashlib.sha256(path.read_bytes()).hexdigest())
        first = first_by_digest.setdefault(key, path)
        node = path.parents[2].name
        if first is not path and first.parents[2].name != node:
            pairs.append((first, path))
    return pairs


def _folder(path: Path) -> str:
    """``<node>/<version>`` of a ``<node>/<version>/src/handler.*`` path."""
    return f"{path.parents[2].name}/{path.parents[1].name}"


def gate_g28_shared_source(ctx: Context) -> GateResult:
    result = GateResult("G28", "no two node folders hold the same handler source")
    nodes_root = ctx.extensions_root / "nodes"
    result.checked = len(_handlers(nodes_root))
    for first, other in find_shared_handlers(nodes_root):
        result.add(
            f"extensions/nodes/{_folder(other)}/src/{other.name}",
            f"same bytes as {_folder(first)}/src/{first.name}; delete this src/ and make "
            f"this node's Dockerfile COPY extensions/nodes/{_folder(first)}/src/ instead",
        )
    return result
