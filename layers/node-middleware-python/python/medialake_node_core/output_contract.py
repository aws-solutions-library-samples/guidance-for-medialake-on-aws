"""Hold a node's declared ``output_schema`` to what its handler actually returns.

A node manifest's ``output_schema`` is what gate G15 resolves every shipped
``{{nodes.<alias>.output.<path>}}`` reference against, and what the canvas reference
picker offers an author. G15 checks references against the declaration; nothing checks
the declaration against the handler. That is how a producer comes to declare a path it
never returns (``update-asset-metadata``'s ``segments_written.count``, where every
version emits ``segment_count``) or to return a field nobody declared, which the picker
then never offers and G15 then cannot check.

So a node's own suite runs its real handler and hands the result here, in both
directions:

* :func:`missing_declared_paths` — declared, but not present in the output.
* :func:`undeclared_output_keys` — returned at the top level, but not declared.

:func:`assert_output_matches_manifest` does both and fails with a readable message.

Path syntax is the declaration's own:

* ``a.b`` — a nested key.
* ``segments[].payload`` — the key on a list ROW; checked against the first row, so an
  empty list does not satisfy it (an empty list proves nothing about a row's shape —
  name the path in ``absent_ok`` for an output that legitimately emits one).
* ``conditions.*.metaVersion`` — ``*`` is a key the AUTHOR chooses (a compound trigger's
  condition id, a manual run's parameter name). Present when ANY key has the rest of
  the path, because different keys can carry different shapes.

"Present" means the key exists; its value may be ``None``. A declared field whose value
is null on some path is still a field consumers can reference, and the resolver leaves
a MISSING key as a literal ``{{...}}`` string — which is the failure this module exists
to catch — whereas a present null resolves.

Pure standard library: this runs inside node test suites, which put only this layer
on ``sys.path``.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

__all__ = [
    "WILDCARD",
    "assert_output_matches_manifest",
    "declared_output_paths",
    "load_manifest",
    "missing_declared_paths",
    "path_is_present",
    "undeclared_output_keys",
]

#: A path segment that stands for an author-chosen key.
WILDCARD = "*"

_ROW = "[]"


def load_manifest(path: str | Path) -> dict[str, Any]:
    """Read a ``node-manifest.json`` (a convenience for test modules)."""
    return json.loads(Path(path).read_text(encoding="utf-8"))


def declared_output_paths(manifest: Mapping[str, Any], *, handle: str | None = None) -> list[str]:
    """Every ``output_schema`` path the manifest declares, in declaration order.

    ``handle`` narrows to one output handle by name; by default every output handle
    counts, because a ``{{nodes.x.output.<path>}}`` reference does not name its handle
    and resolves against the union.
    """
    outputs = (manifest.get("connections") or {}).get("outputs") or []
    if handle is not None and not any(h.get("name") == handle for h in outputs):
        msg = f"manifest declares no output handle named {handle!r}"
        raise ValueError(msg)
    return [
        str(field["path"])
        for h in outputs
        if handle is None or h.get("name") == handle
        for field in (h.get("output_schema") or [])
    ]


def path_is_present(data: Any, path: str) -> bool:
    """Whether ``path`` names a key that exists in ``data`` (its value may be null)."""
    return _present(data, path.split("."))


def _present(node: Any, parts: list[str]) -> bool:
    if not parts:
        return True
    head, rest = parts[0], parts[1:]
    is_row = head.endswith(_ROW)
    key = head[: -len(_ROW)] if is_row else head
    if not isinstance(node, Mapping):
        return False
    if key == WILDCARD:
        candidates = list(node.values())
        if not candidates:
            return False
    elif key in node:
        candidates = [node[key]]
    else:
        return False
    for value in candidates:
        if is_row:
            if not isinstance(value, list) or not value:
                continue
            value = value[0]
        if _present(value, rest):
            return True
    return False


def missing_declared_paths(
    data: Any, declared: Iterable[str], *, absent_ok: Iterable[str] = ()
) -> list[str]:
    """Declared paths that are not present in ``data``, minus ``absent_ok``."""
    excused = set(absent_ok)
    return [p for p in declared if p not in excused and not path_is_present(data, p)]


def undeclared_output_keys(data: Mapping[str, Any], declared: Iterable[str]) -> list[str]:
    """Top-level keys of ``data`` that no declared path names.

    Top level only, deliberately. It is the level every reference starts from and the
    one the canvas picker lists, and nested objects routinely carry keys that are
    nobody's contract (a provider's raw response, a component's technical block).
    A top-level ``*`` declaration admits every key.
    """
    roots = {p.split(".", 1)[0].removesuffix(_ROW) for p in declared}
    if WILDCARD in roots:
        return []
    return sorted(key for key in data if key not in roots)


def assert_output_matches_manifest(
    data: Mapping[str, Any],
    manifest: Mapping[str, Any],
    *,
    handle: str | None = None,
    absent_ok: Iterable[str] = (),
    label: str = "",
) -> None:
    """Fail unless ``data`` carries every declared path and nothing undeclared.

    ``absent_ok`` names declared paths this particular output may lack — the prompt
    scalars a skipped run does not compute, a row path on an empty batch. Each must be
    DECLARED: excusing a path nobody declares would pass while checking nothing, which
    is how a typo in the excuse list hides a real gap.

    Raises:
        AssertionError: The manifest declares nothing, an excused path is not declared,
            a declared path is missing, or a returned key is undeclared.
    """
    declared = declared_output_paths(manifest, handle=handle)
    where = f"[{label}] " if label else ""
    if not declared:
        # An empty schema leaves G15 unable to check any reference into this version (it
        # fails them unless the version is on its frozen backlog): the gap this check
        # exists to close, so "nothing to compare" is a failure, not a pass.
        msg = f"{where}the manifest declares no output_schema to check the handler against"
        raise AssertionError(msg)
    excused = list(absent_ok)
    stray = sorted(set(excused) - set(declared))
    if stray:
        msg = f"{where}absent_ok names paths the manifest does not declare: {stray}"
        raise AssertionError(msg)
    problems: list[str] = []
    missing = missing_declared_paths(data, declared, absent_ok=excused)
    if missing:
        problems.append(f"declared but not emitted: {missing}")
    undeclared = undeclared_output_keys(data, declared)
    if undeclared:
        problems.append(f"emitted but not declared: {undeclared}")
    if problems:
        raise AssertionError(where + "; ".join(problems))
