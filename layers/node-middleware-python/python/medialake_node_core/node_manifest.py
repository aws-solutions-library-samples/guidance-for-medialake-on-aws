"""The node's own ``node-manifest.json``, as shipped beside its code.

The build copies each node's manifest into its package (zip root; container
images that want it ``COPY`` it to ``LAMBDA_TASK_ROOT``). The middleware reads
it once per cold start for the declarations that change runtime behaviour —
``lineage.outputPolicy``, and the defaults of required parameters. Absent manifest → defaults; the catalog is
never consulted at run time.

``NODE_LINEAGE_OUTPUT_POLICY`` overrides the manifest, for containers and tests.
"""

from __future__ import annotations

import copy
import json
import os
from functools import lru_cache
from pathlib import Path
from typing import Any

from medialake_node_core.provenance import OUTPUT_POLICIES, OUTPUT_POLICY_AUTO

MANIFEST_FILENAME = "node-manifest.json"
POLICY_ENV = "NODE_LINEAGE_OUTPUT_POLICY"


def _candidate_paths() -> list[Path]:
    roots = [
        os.environ.get("NODE_MANIFEST_PATH", ""),
        os.environ.get("LAMBDA_TASK_ROOT", ""),
        os.getcwd(),
    ]
    paths: list[Path] = []
    for root in roots:
        if not root:
            continue
        path = Path(root)
        paths.append(path if path.name == MANIFEST_FILENAME else path / MANIFEST_FILENAME)
    return paths


@lru_cache(maxsize=1)
def load_node_manifest() -> dict[str, Any]:
    """The shipped manifest, or ``{}`` when none travels with this package."""
    for path in _candidate_paths():
        try:
            if path.is_file():
                data = json.loads(path.read_text(encoding="utf-8"))
                return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            continue
    return {}


def lineage_output_policy() -> str:
    """``lineage.outputPolicy`` for this node: env override, manifest, else ``auto``."""
    override = (os.environ.get(POLICY_ENV) or "").strip()
    if override in OUTPUT_POLICIES:
        return override
    lineage = load_node_manifest().get("lineage")
    policy = lineage.get("outputPolicy") if isinstance(lineage, dict) else None
    return policy if isinstance(policy, str) and policy in OUTPUT_POLICIES else OUTPUT_POLICY_AUTO


def required_parameter_defaults() -> dict[str, Any]:
    """``{name: default}`` for each required, unconditional parameter that declares one.

    The catalog shows these defaults and the canvas pre-fills them in the settings form,
    but a node added without opening its settings (dropped on the canvas, placed by a
    block or by the assistant) is saved without them. The handler then refuses the run
    ("analyze-image: 'model' config field is required") although the node declares the
    value it needs. Filling them here makes the declared default the runtime value.

    Parameters shown only under a condition (``visible_when``) are left alone: whether
    the condition holds is the node's business, and a default for a hidden field must
    not switch behaviour on. Each call returns fresh copies, so a handler that mutates
    its config cannot change the next invocation's defaults.
    """
    out: dict[str, Any] = {}
    for param in load_node_manifest().get("parameters") or []:
        if not isinstance(param, dict) or not param.get("required"):
            continue
        if param.get("visible_when") or param.get("visibleWhen"):
            continue
        name = param.get("name")
        if isinstance(name, str) and name and param.get("default") is not None:
            out[name] = copy.deepcopy(param["default"])
    return out
