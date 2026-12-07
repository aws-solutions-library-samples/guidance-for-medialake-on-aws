"""Guardrails for how nodes publish managed essence, and for template pinning.

These encode the rule that **overrules an earlier resolved design decision**. That decision said
essence nodes should write managed bytes straight to the registered
representation prefix and skip the copy. In practice:

* The write-allowlist that decision depended on was never implemented — there is
  no allowlist in ``s3_helpers.py`` — so essence nodes bypassed the prefix guard
  entirely by reaching for ``ctx.s3.client.put_object``.
* Anything written only to its Derived representation path sits outside the
  execution prefix, so the step-evidence scope guard cannot list or presign it.
  The step that produced an asset's proxy showed **no artifacts at all** in the
  inspector, which is how this was found.

The rule now: stage every produced byte in the node's own step folder, then
publish to the managed location by server-side copy, via
``S3Helpers.publish_managed_bytes`` / ``copy_to_managed``. The staged copy
expires with the pipeline-data bucket's 90-day lifecycle; the managed copy stays
canonical.

Scope note: node version directories are immutable published artifacts, so these
checks apply to the **current (highest) version of each node only**. Superseded
versions keep whatever they shipped with.
"""

from __future__ import annotations

import json
import re
from collections import defaultdict
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[3]
_NODES = _REPO / "extensions" / "nodes"
_TEMPLATES = _REPO / "extensions" / "templates" / "resources"

#: The sanctioned publish helpers, either runtime. ``publish_managed_file`` is
#: the streaming sibling (stages from disk via upload_file, then copies) for
#: producers whose output must never sit in memory.
_SANCTIONED = (
    "publish_managed_bytes",
    "publish_managed_file",
    "copy_to_managed",
    "publishManagedBytes",
    "copyToManaged",
)

#: A key under a representation prefix — i.e. managed essence, not step scratch.
_MANAGED_KEY = re.compile(r"representations/")

#: Raw write calls that bypass the middleware entirely.
_RAW_WRITE = re.compile(r"\.put_object\(|PutObjectCommand|\.upload_file\(|\.upload_fileobj\(")


def _version_key(value: str) -> list[int]:
    return [int(part) for part in re.findall(r"\d+", str(value))] or [0]


def _current_node_versions() -> dict[str, Path]:
    """Map node_id -> directory of its highest version."""
    by_id: dict[str, list[tuple[list[int], Path]]] = defaultdict(list)
    for manifest in _NODES.glob("*/*/node-manifest.json"):
        data = json.loads(manifest.read_text())
        node_id = data.get("node_id")
        if node_id:
            by_id[node_id].append((_version_key(data.get("version", "0")), manifest.parent))
    return {nid: sorted(entries)[-1][1] for nid, entries in by_id.items()}


def _source_files(node_dir: Path) -> list[Path]:
    src = node_dir / "src"
    if not src.is_dir():
        return []
    return [
        path
        for pattern in ("*.py", "*.ts", "*.mjs", "*.js")
        for path in src.rglob(pattern)
        if "node_modules" not in path.parts
    ]


_CURRENT_NODES = _current_node_versions()


def test_there_are_nodes_to_check() -> None:
    """Guard the guard: a glob typo here would silently pass everything."""
    assert len(_CURRENT_NODES) > 10, f"only found {len(_CURRENT_NODES)} nodes — bad discovery glob"


@pytest.mark.parametrize("node_id", sorted(_CURRENT_NODES))
def test_current_nodes_do_not_write_managed_essence_directly(node_id: str) -> None:
    """No node may write to a ``representations/`` path with a raw S3 write.

    That is the exact shape of the bug: it lands the essence where the evidence
    scope cannot see it. Publish through ``publish_managed_bytes`` instead,
    which stages in the step folder first and then copies.
    """
    offenders: list[str] = []
    for path in _source_files(_CURRENT_NODES[node_id]):
        text = path.read_text(encoding="utf-8", errors="replace")
        if not _MANAGED_KEY.search(text) or not _RAW_WRITE.search(text):
            continue
        # The file both builds a representation key AND issues a raw write.
        # Allow it only if it never does so outside the sanctioned helpers,
        # which we approximate by requiring a sanctioned call to be present and
        # no raw write to name a representation destination.
        if any(helper in text for helper in _SANCTIONED):
            continue
        for lineno, line in enumerate(text.splitlines(), start=1):
            if _RAW_WRITE.search(line):
                offenders.append(f"{path.relative_to(_REPO)}:{lineno}: {line.strip()}")

    assert not offenders, (
        f"{node_id} publishes managed essence with a raw S3 write:\n  "
        + "\n  ".join(offenders)
        + "\n\nUse ctx.s3.publish_managed_bytes(...) so the bytes stage in the "
        "step folder and reach the managed location by copy — otherwise the "
        "step inspector shows nothing for this step."
    )


@pytest.mark.parametrize("node_id", sorted(_CURRENT_NODES))
def test_essence_producers_stage_before_publishing(node_id: str) -> None:
    """A node that publishes managed essence must do it via the staged path.

    Complements the test above from the other direction: rather than banning a
    shape, this requires the sanctioned helper wherever a representation
    destination is constructed at all.
    """
    for path in _source_files(_CURRENT_NODES[node_id]):
        text = path.read_text(encoding="utf-8", errors="replace")
        # Only handlers that actually build a managed destination are in scope.
        if not re.search(r"_derived_key\(|derivedKey\(", text):
            continue
        assert any(helper in text for helper in _SANCTIONED), (
            f"{path.relative_to(_REPO)} builds a managed representation key but "
            "never calls publish_managed_bytes/copy_to_managed. Managed essence "
            "must stage in the step folder first so it stays inspectable after "
            "the run."
        )


# ---------------------------------------------------------------------------
# Template pinning
# ---------------------------------------------------------------------------


def _latest_templates() -> dict[str, Path]:
    by_name: dict[str, list[tuple[list[int], Path]]] = defaultdict(list)
    for body in _TEMPLATES.glob("*/*/*/body.json"):
        by_name[body.parent.parent.name].append((_version_key(body.parent.name), body))
    return {name: sorted(entries)[-1][1] for name, entries in by_name.items()}


def _template_node_pins(body: Path) -> list[tuple[str, str]]:
    data = json.loads(body.read_text())
    nodes = data.get("nodes") or data.get("definition", {}).get("nodes") or []
    pins = []
    for node in nodes:
        node_type = node.get("nodeType") or node.get("node_type")
        version = node.get("version") or node.get("nodeVersion")
        if node_type:
            pins.append((node_type, str(version)))
    return pins


_LATEST_TEMPLATES = _latest_templates()


def test_there_are_templates_to_check() -> None:
    assert len(_LATEST_TEMPLATES) > 3, f"only found {len(_LATEST_TEMPLATES)} templates"


@pytest.mark.parametrize("name", sorted(_LATEST_TEMPLATES))
def test_templates_pin_node_versions_that_exist(name: str) -> None:
    """Every pinned (node, version) must resolve to a real node package.

    A template pinning a version that was never published deploys a pipeline
    that cannot start, and the failure surfaces at execution time rather than at
    deploy time.
    """
    available = {
        (json.loads(m.read_text()).get("node_id"), str(json.loads(m.read_text()).get("version")))
        for m in _NODES.glob("*/*/node-manifest.json")
    }
    missing = [
        f"{node_type}@{version}"
        for node_type, version in _template_node_pins(_LATEST_TEMPLATES[name])
        if (node_type, version) not in available
    ]
    assert not missing, f"template {name} pins non-existent node versions: {missing}"


@pytest.mark.parametrize("name", sorted(_LATEST_TEMPLATES))
def test_templates_pin_the_current_version_of_essence_nodes(name: str) -> None:
    """Latest templates must pin the current minor line of the essence nodes.

    Narrow on purpose. Requiring every template to track every node release
    would be wrong — a node may ship a breaking version a template should not
    follow. But the proxy nodes are where the stage-then-copy rule lives, and a
    template still pinned to a pre-migration version would keep producing
    invisible outputs while the tests above pass.
    """
    essence_nodes = {
        "audio-proxy",
        "document-proxy",
        "image-proxy",
        "model-proxy",
        "office-to-pdf",
    }
    current = {
        nid: json.loads((path / "node-manifest.json").read_text())["version"]
        for nid, path in _CURRENT_NODES.items()
    }
    # Major.minor, not the exact version: a template's node version is the floor of a
    # ``~x.y.z`` range, so a node PATCH reaches every deployed pipeline in range without
    # a template release (extensions/README.md). Requiring the exact patch would
    # force a template release for each node patch.
    stale = [
        f"{node_type} pinned at {version}, current is {current[node_type]}"
        for node_type, version in _template_node_pins(_LATEST_TEMPLATES[name])
        if node_type in essence_nodes
        and _version_key(version)[:2] != _version_key(current[node_type])[:2]
    ]
    assert not stale, f"template {name}: {stale}"
