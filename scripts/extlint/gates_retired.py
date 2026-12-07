"""G19 — retired node versions are declared consistently and no shipped template uses one.

``extensions/nodes/retired.yaml`` lists node versions that call an API the platform no
longer serves. The catalog seeder marks them deprecated with their replacement, so range
resolution skips them and pipeline validation refuses an exact pin (PIPE_036). This gate
is the static half:

- every entry names a shipped node, shipped versions, and a replacement that is shipped,
  not itself retired, the same major, and newer than every version it replaces;
- the newest version of every published pipeline template neither floors a node at a
  retired version nor declares a range that only retired versions satisfy. Superseded
  template versions are immutable history and are not judged; nor are the pipelines
  ``extensions/templates/unmaintained.yaml`` lists, which are never published.
"""

from __future__ import annotations

import importlib.util
import json
import sys

from . import common
from .common import GateResult
from .gates_ranges import _ranges
from .gates_release import Context

RETIRED = common.REPO_ROOT / "extensions" / "nodes" / "retired.yaml"


def load_retired() -> dict[str, dict]:
    """``{node_id: {versions: [...], replacement, reason}}``; empty when the file is absent."""
    import yaml  # noqa: PLC0415 — the extlint venv has it; keep import local

    if not RETIRED.is_file():
        return {}
    data = yaml.safe_load(RETIRED.read_text(encoding="utf-8")) or {}
    return {str(k): v or {} for k, v in (data.get("nodes") or {}).items()}


def _unmaintained() -> frozenset[str]:
    path = common.REPO_ROOT / "infra" / "template_sources.py"
    spec = importlib.util.spec_from_file_location("_extlint_template_sources", path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod.unmaintained_templates(common.REPO_ROOT).resources


def gate_g19_retired(ctx: Context) -> GateResult:
    result = GateResult(
        "G19", "retired node versions are declared consistently; no shipped template uses one"
    )
    nr = _ranges()
    shipped: dict[str, list[str]] = {
        a.artifact_id: [v.version for v in a.versions] for a in ctx.artifacts if a.family == "node"
    }
    retired = load_retired()
    retired_versions: dict[str, set[str]] = {}

    for node_id, entry in sorted(retired.items()):
        result.checked += 1
        versions = [str(v) for v in entry.get("versions") or []]
        replacement = str(entry.get("replacement") or "")
        if node_id not in shipped:
            result.add(RETIRED, f"{node_id}: no such node under extensions/nodes")
            continue
        if not versions:
            result.add(RETIRED, f"{node_id}: lists no versions")
        if not str(entry.get("reason") or "").strip():
            result.add(RETIRED, f"{node_id}: has no reason")
        for v in versions:
            if v not in shipped[node_id]:
                result.add(RETIRED, f"{node_id}: version {v} is not shipped")
        if replacement not in shipped[node_id]:
            result.add(RETIRED, f"{node_id}: replacement {replacement or '(none)'} is not shipped")
        elif replacement in versions:
            result.add(RETIRED, f"{node_id}: replacement {replacement} is itself retired")
        else:
            try:
                rep = nr.parse_version(replacement)
            except ValueError:
                result.add(RETIRED, f"{node_id}: replacement {replacement!r} is not a version")
                retired_versions[node_id] = set(versions)
                continue
            for v in versions:
                if v in shipped[node_id]:
                    try:
                        old = nr.parse_version(v)
                    except ValueError:
                        result.add(RETIRED, f"{node_id}: {v!r} is not a version")
                        continue
                    if old.major != rep.major:
                        result.add(
                            RETIRED,
                            f"{node_id}: replacement {replacement} is not the same major as {v}; "
                            "a ~ range could never move to it",
                        )
                    elif old >= rep:
                        result.add(
                            RETIRED, f"{node_id}: replacement {replacement} is not newer than {v}"
                        )
        retired_versions[node_id] = set(versions)

    if not retired_versions:
        return result

    unmaintained = _unmaintained()
    latest = {(a.family, a.artifact_id): a.versions[-1].dir for a in ctx.artifacts}
    for version in ctx.versions:
        if version.family != "resource" or version.dir.parents[1].name != "pipelines":
            continue
        if version.artifact_id in unmaintained:
            continue
        if latest.get((version.family, version.artifact_id)) != version.dir:
            continue
        body_path = version.dir / "body.json"
        if not body_path.is_file():
            continue
        result.checked += 1
        try:
            body = json.loads(body_path.read_text(encoding="utf-8"))
        except ValueError:
            continue  # G10 reports invalid JSON
        reported: set[str] = set()
        for node in body.get("nodes") or []:
            node_type = node.get("nodeType") or node.get("node_type")
            gone = retired_versions.get(node_type or "")
            if not gone or node_type in reported:
                continue
            floor = str(node.get("version") or "")
            rng = node.get("versionRange") or node.get("version_range")
            if not rng and floor:
                try:
                    rng = nr.default_range_for(floor)
                except ValueError:
                    continue  # G10 reports a non-semver version
            live = [v for v in shipped.get(node_type, []) if v not in gone]
            replacement = retired[node_type].get("replacement")
            if floor in gone:
                reported.add(node_type)
                result.add(
                    body_path,
                    f"{node_type} is floored at retired {floor}; use {replacement} "
                    "(scripts/bump-node-deps.py --write --floors --only <template>)",
                )
            elif rng and not any(nr.satisfies(rng, v) for v in live):
                reported.add(node_type)
                result.add(
                    body_path,
                    f"{node_type} range {rng!r} admits only retired versions; use {replacement}",
                )
    return result
