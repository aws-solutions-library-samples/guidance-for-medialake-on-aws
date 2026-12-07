"""Every ``mediaconvert-submit`` usage in a shipped template must be able to get bytes.

The failure this closes, across four shipped templates
(shot-detection-pipeline, face-appearances-video-pipeline, person-identity-pipeline,
person-identity-review-pipeline)::

    NodePermanentError: Cannot resolve source from upstream data. Expected one of:
    'source_uri', 's3_uri', 'uri', or 'bucket' + 'key' fields. Available fields:
    ['schema', 'subject', 'subjects', 'params', 'origin', 'assetId']

Two facts have to be held together to see it, which is why neither side's tests did:

* A node whose only inbound edges come from a TRIGGER is an entry node. Its
  ``input.json`` is the trigger envelope, and that envelope is an asset REFERENCE
  with no location — deliberately. ``trigger_pipeline.py`` REJECTS ``uri``/``s3_uri``
  on trigger input ("name the asset with 'assetId' and let the platform resolve its
  bytes").
* ``mediaconvert-submit`` was the one media node the node-standardization pass
  missed. It declared no ``consumes``, so the middleware never resolved a subject
  for it, so it had nothing to fall back to.

Every other media node in that pass declares ``consumes.subject`` and reads
``ctx.subject``. This test is the mechanical form of that requirement: an entry-node
usage must be backed by a subject declaration, and a mid-graph usage must be fed by a
node that actually emits a location. It is data-driven off the manifests (``s3_uri``
in an output's ``types``) rather than an allowlist of node names, so a new
location-emitting node does not have to be remembered here.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

REPO = Path(__file__).resolve().parents[3]
NODES = REPO / "extensions/nodes"
TEMPLATES = REPO / "extensions/templates/resources/pipelines"

NODE_TYPE = "mediaconvert-submit"


def _ver(text: str) -> tuple[int, ...]:
    parts = []
    for chunk in text.split("."):
        try:
            parts.append(int(chunk))
        except ValueError:
            parts.append(0)
    return tuple(parts)


def _manifest(node_type: str, version: str) -> dict[str, Any] | None:
    return _BY_NODE_ID.get((node_type, version))


def _index_manifests() -> dict[tuple[str, str], dict[str, Any]]:
    """Index every manifest by its declared ``node_id``, NOT its directory name.

    The two differ: ``extensions/nodes/video-media-info/1.0.0`` declares
    ``node_id: "source-media-info"``, and templates reference the node_id. A
    path-based lookup silently returned None for it, and a None was read as "does
    not emit a location" — which flagged ``default-video-pipeline`` (a pipeline that
    has always worked) while the real regression sat next to it.
    """
    index: dict[tuple[str, str], dict[str, Any]] = {}
    for path in sorted(NODES.glob("*/*/node-manifest.json")):
        try:
            data = json.loads(path.read_text())
        except json.JSONDecodeError:  # pragma: no cover
            continue
        node_id = data.get("node_id")
        version = data.get("version")
        if isinstance(node_id, str) and isinstance(version, str):
            index[(node_id, version)] = data
    return index


_BY_NODE_ID = _index_manifests()


def _emits_a_location(node_type: str, version: str) -> bool:
    """True when the node declares an output carrying an S3 location.

    Read off the manifest rather than a hardcoded list: ``source-media-info``,
    ``mediaconvert-proxy-finalize``, ``presign-url``, ``s3-copy`` and
    ``generate-webvtt`` all declare ``s3_uri`` today, and the next one should not
    need an edit here.
    """
    manifest = _manifest(node_type, version)
    if manifest is None:
        # Unknown version pin — treat as NOT emitting, so the usage has to be
        # backed by a subject. Guessing the other way would hide the regression.
        return False
    outputs = (manifest.get("connections") or {}).get("outputs") or []
    return any("s3_uri" in (out.get("types") or []) for out in outputs)


def _declares_a_subject(version: str) -> bool:
    manifest = _manifest(NODE_TYPE, version) or {}
    consumes = manifest.get("consumes")
    if not isinstance(consumes, dict):
        return False
    return str(consumes.get("subject") or "none") != "none"


def _newest_bodies() -> list[Path]:
    """The newest body of each template. Older bodies are frozen history."""
    newest: dict[str, Path] = {}
    for body in TEMPLATES.glob("*/*/body.json"):
        name = body.parent.parent.name
        if name not in newest or _ver(body.parent.name) > _ver(newest[name].parent.name):
            newest[name] = body
    return sorted(newest.values())


def _usages() -> list[tuple[str, str, str, list[str]]]:
    """``(template/version, alias, node version, upstream node types)`` per usage."""
    found: list[tuple[str, str, str, list[str]]] = []
    for body in _newest_bodies():
        data = json.loads(body.read_text())
        nodes = data.get("nodes") or []
        by_id = {n.get("instanceId"): n for n in nodes}
        inbound: dict[str, list[str]] = {}
        for edge in data.get("edges") or []:
            source = edge.get("source") or edge.get("sourceInstanceId")
            target = edge.get("target") or edge.get("targetInstanceId")
            if source and target:
                inbound.setdefault(target, []).append(source)

        for node in nodes:
            if node.get("nodeType") != NODE_TYPE:
                continue
            upstream = []
            for source_id in inbound.get(node.get("instanceId"), []):
                parent = by_id.get(source_id) or {}
                if parent.get("category") == "trigger":
                    continue  # a trigger writes no output for anyone to read
                upstream.append(f"{parent.get('nodeType')}@{parent.get('version')}")
            label = f"{body.parent.parent.name}/{body.parent.name}"
            found.append((label, str(node.get("alias")), str(node.get("version")), upstream))
    return found


USAGES = _usages()


def test_there_are_usages_to_check() -> None:
    """Guard the glob — an empty parametrize passes every test below silently."""
    assert USAGES, f"found no {NODE_TYPE} usages under {TEMPLATES}; the glob is wrong"


@pytest.mark.parametrize(
    ("template", "alias", "version", "upstream"),
    USAGES,
    ids=[f"{t}:{a}" for t, a, _v, _u in USAGES],
)
def test_the_source_is_reachable(
    template: str, alias: str, version: str, upstream: list[str]
) -> None:
    location_emitters = [
        parent
        for parent in upstream
        if _emits_a_location(*parent.rsplit("@", 1))  # type: ignore[misc]
    ]
    if location_emitters:
        return

    assert _declares_a_subject(version), (
        f"{template}: '{alias}' ({NODE_TYPE}@{version}) has no upstream node that emits "
        f"an S3 location (upstream: {upstream or ['<trigger only>']}), so its only source "
        f"is the run's subject asset — but {NODE_TYPE}@{version} does not declare "
        "consumes.subject, so the middleware never resolves one and every run of this "
        "template fails with 'Cannot resolve source from upstream data'. Either declare "
        "consumes.subject on the node version, or feed it from a node that emits "
        "'s3_uri'."
    )


@pytest.mark.parametrize("version", sorted({v for _t, _a, v, _u in USAGES}))
def test_a_declared_subject_names_the_purposes_it_accepts(version: str) -> None:
    """``consumes.subject`` without ``accepts`` resolves nothing.

    ``NodeConsumes`` rejects this shape, but that validator lives in the backend
    package and this manifest is also read by the seeder and the compiler, so the
    assertion is repeated where the manifest is.
    """
    if not _declares_a_subject(version):
        pytest.skip(f"{NODE_TYPE}@{version} declares no subject")
    consumes = (_manifest(NODE_TYPE, version) or {}).get("consumes") or {}
    assert consumes.get("accepts"), (
        f"{NODE_TYPE}@{version} declares consumes.subject={consumes.get('subject')!r} "
        "with an empty accepts list; name the representation purposes it will take"
    )
