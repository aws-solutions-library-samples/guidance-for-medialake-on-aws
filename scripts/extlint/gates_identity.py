"""G5 — identity declared once: directory name == manifest id; version dir == manifest version.

Three places used to name a node: the directory, the manifest inside it, and the
build registry. They disagreed (``video-media-info/`` held manifests declaring
``source-media-info``). With the registry gone, two remain, and this gate holds
them equal — for every family, not just nodes.
"""

from __future__ import annotations

import re

from .common import GateResult, load_json, load_yaml
from .gates_release import Context

#: Which manifest key carries the artifact id, per family.
ID_KEY = {
    "node": "node_id",
    "connector": "name",
    "agent": "name",
    "image": "image_id",
    "block": "block_id",
    "space": "id",
}
#: Metadata paths for the families whose id/version sit under ``metadata``/``spec`` (dotted).
TEMPLATE_ID_PATH = {
    "resource": "metadata.standalone_resource_id",
    "package": "metadata.package_id",
    "model": "metadata.model_id",
}
TEMPLATE_VERSION_PATH = {
    "resource": "spec.declared_version",
    "package": None,
    "model": "metadata.version",
}
_V_PREFIX = re.compile(r"^v\d")


def _dig(data: dict, dotted: str):
    cur = data
    for part in dotted.split("."):
        if not isinstance(cur, dict):
            return None
        cur = cur.get(part)
    return cur


def gate_g5_identity(ctx: Context) -> GateResult:
    result = GateResult(
        "G5",
        "directory == manifest id; version dir == manifest version; bare x.y.z, no v prefix",
    )
    for version in ctx.versions:
        result.checked += 1
        if _V_PREFIX.match(version.version):
            result.add(
                version.dir,
                f"version directory {version.version!r} carries a 'v' prefix; use bare semver",
            )
        if "-" in version.version or "+" in version.version:
            # The contract is bare x.y.z: node ranges (~x.y.z), the change-kind rule
            # and the version-order checks do not speak prerelease or build metadata.
            result.add(
                version.dir,
                f"version directory {version.version!r} carries a prerelease/build suffix; "
                "the contract is bare x.y.z",
            )
        if not version.manifest.is_file():
            continue  # G1 reports it
        try:
            data = (
                load_json(version.manifest)
                if version.manifest.suffix == ".json"
                else load_yaml(version.manifest)
            )
        except Exception:  # noqa: BLE001 — G1 reports unreadable files
            continue
        if not isinstance(data, dict):
            continue

        # id
        if version.family in TEMPLATE_ID_PATH:
            declared_id = _dig(data, TEMPLATE_ID_PATH[version.family])
        else:
            declared_id = data.get(ID_KEY[version.family])
            if version.family == "connector" and isinstance(declared_id, str):
                # connectors declare ``name: s3-connector`` in a directory called ``s3``
                declared_id = declared_id.removesuffix("-connector")
        if declared_id != version.artifact_id:
            result.add(
                version.manifest,
                f"directory is {version.artifact_id!r} but the manifest declares {declared_id!r}",
            )

        # version
        if version.family in TEMPLATE_VERSION_PATH:
            path = TEMPLATE_VERSION_PATH[version.family]
            declared_version = _dig(data, path) if path else None
            if path is None:
                continue  # packages carry the version only in the directory name
        else:
            declared_version = data.get("version")
        expected = version.version.lstrip("v")
        if declared_version != expected:
            result.add(
                version.manifest,
                f"version directory is {version.version!r} but the manifest declares {declared_version!r}",
            )
    return result
