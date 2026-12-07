"""G10 — shipped pipeline bodies declare one node range per type, satisfiable in this repo.

A body node's ``version`` is the tested floor; its range is ``versionRange`` when
declared, else ``~version``. Resolution at pipeline create picks the highest
catalog version in range, so two things must hold statically:

- every instance of a node type in one body declares the same range (otherwise
  the create refuses it: ``PIPE_NODE_RANGE_MIXED``) — the static form of
  ``PIPE_MIXED_NODE_VERSIONS``;
- some node version shipped in this repo satisfies the range (otherwise the
  template is "importable but undeployable" the moment it lands).
"""

from __future__ import annotations

import importlib.util
import json
import sys
from functools import lru_cache

from . import common
from .common import GateResult
from .gates_release import Context


@lru_cache(maxsize=1)
def _ranges():
    path = (
        common.REPO_ROOT / "backend" / "src" / "pipelines" / "domain" / "node_ranges.py"
    )
    spec = importlib.util.spec_from_file_location("_extlint_node_ranges", path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def gate_g10_ranges(ctx: Context) -> GateResult:
    result = GateResult(
        "G10",
        "one node range per type per shipped pipeline; every range satisfiable in-repo",
    )
    nr = _ranges()
    shipped: dict[str, list[str]] = {}
    for a in ctx.artifacts:
        if a.family == "node":
            shipped[a.artifact_id] = [v.version for v in a.versions]

    latest = {(a.family, a.artifact_id): a.versions[-1].dir for a in ctx.artifacts}
    for version in ctx.versions:
        if version.family != "resource" or version.dir.parents[1].name != "pipelines":
            continue
        # Superseded versions are immutable history: default-video-pipeline 1.3.0 mixed
        # s3-copy 1.1.0/1.2.0 (the incident behind PIPE_MIXED_NODE_VERSIONS) and 1.3.1
        # fixed it. The rule binds what a new import would pick — the newest version.
        is_latest = latest.get((version.family, version.artifact_id)) == version.dir
        body_path = version.dir / "body.json"
        if not body_path.is_file():
            continue
        result.checked += 1
        try:
            body = json.loads(body_path.read_text(encoding="utf-8"))
        except ValueError as exc:
            result.add(body_path, f"body.json is not valid JSON: {exc}")
            continue
        by_type: dict[str, set[str]] = {}
        for node in body.get("nodes") or []:
            node_type = node.get("nodeType") or node.get("node_type")
            if not node_type:
                continue
            rng = node.get("versionRange") or node.get("version_range")
            if not rng and node.get("version"):
                try:
                    rng = nr.default_range_for(str(node["version"]))
                except ValueError:
                    result.add(
                        body_path,
                        f"node {node.get('instanceId')} ({node_type}) has a non-semver version {node.get('version')!r}",
                    )
                    continue
            if rng:
                by_type.setdefault(node_type, set()).add(rng)
        for node_type, ranges in sorted(by_type.items()):
            if len(ranges) > 1:
                if not is_latest:
                    continue
                result.add(
                    body_path,
                    f"node type {node_type!r} is pinned at {sorted(ranges)} — one range per type per pipeline "
                    "(PIPE_MIXED_NODE_VERSIONS by construction, R8.4)",
                )
                continue
            (rng,) = ranges
            available = shipped.get(node_type, [])
            if not any(nr.satisfies(rng, v) for v in available):
                result.add(
                    body_path,
                    f"node type {node_type!r} range {rng!r} is satisfied by no shipped node version "
                    f"(have: {sorted(available) or 'none'}) — importable but undeployable (R8.7)",
                )
    return result


def gate_g14_node_dep_freshness(_ctx: Context) -> GateResult:
    """G14 — no shipped template is behind a node minor without a generated bump or a pin_reason.

    Pipelines ``extensions/templates/unmaintained.yaml`` lists are not judged: ``plan_all``
    skips them, because they are never published and get no new release.
    """
    import importlib.util  # noqa: PLC0415

    result = GateResult(
        "G14",
        "no shipped template behind a node minor without a bump or pin_reason (bump-node-deps --check)",
    )
    path = common.REPO_ROOT / "scripts" / "bump-node-deps.py"
    spec = importlib.util.spec_from_file_location("_extlint_bump_node_deps", path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    plans = mod.plan_all()
    result.checked = len(plans) or 1
    for plan in plans:
        if plan.behind and not plan.held:
            for b in plan.behind:
                result.add(
                    plan.template.root / plan.newest_version / "body.json",
                    f"{b.node_type} {b.current_range} is behind {b.newest} [{b.node_change_kind}]; "
                    "run `scripts/bump-node-deps.py --write` or add pin_reason to release.yaml",
                )
    return result
