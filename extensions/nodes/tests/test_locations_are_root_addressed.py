"""Nodes register Locations by storage root and key, never by URI.

The asset service's Location request is ``{rootId, key, versionId?, storageClass?}``
(``backend/src/assets/domain/representation_request.py`` ``StorageRefIn``); it derives the
bucket from the tenant's storage root and refuses a ``uri``, ``provider`` or ``origin`` as
an unknown field. A node that still builds ``{"provider": "s3", "uri": …}`` locations gets a
422 for every registration, so this check reads the source of each node's newest version
and fails on a location literal of the old shape.

Versions older than the newest stay as published: pipelines adopt the newest patch of
their range, and the earlier directories are a record, not something that runs.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[3]
NODES = REPO / "extensions/nodes"
_SEMVER = re.compile(r"^\d+\.\d+\.\d+$")

#: A location literal in the URI shape: Python dicts and TS object literals.
_OLD_SHAPE = re.compile(
    r"""(["']?provider["']?\s*:\s*["']s3["']\s*,\s*["']?uri["']?\s*:)"""
    r"""|(["']storageLocation["']\s*:\s*\{\s*["']provider["'])"""
)


def _newest_version_dirs() -> list[Path]:
    out = []
    for node in sorted(p for p in NODES.iterdir() if p.is_dir() and p.name != "tests"):
        versions = sorted(
            (p for p in node.iterdir() if p.is_dir() and _SEMVER.match(p.name)),
            key=lambda p: tuple(int(x) for x in p.name.split(".")),
        )
        if versions:
            out.append(versions[-1])
    return out


def _sources(version_dir: Path) -> list[Path]:
    src = version_dir / "src"
    root = src if src.is_dir() else version_dir
    return [
        p
        for p in root.rglob("*")
        if p.suffix in {".py", ".ts", ".mjs", ".js"}
        and "node_modules" not in p.parts
        and "tests" not in p.parts
        and not p.name.endswith((".test.mjs", ".test.ts"))
    ]


@pytest.mark.parametrize(
    "version_dir", _newest_version_dirs(), ids=lambda p: f"{p.parent.name}/{p.name}"
)
def test_the_newest_version_registers_by_root_and_key(version_dir: Path) -> None:
    offenders = []
    for path in _sources(version_dir):
        for number, line in enumerate(path.read_text(errors="ignore").splitlines(), start=1):
            if line.lstrip().startswith(("#", "//", "*")):
                continue
            if _OLD_SHAPE.search(line):
                offenders.append(f"{path.relative_to(REPO)}:{number}: {line.strip()}")
    assert not offenders, (
        "Location literals in the URI shape; build them with ctx.assets.location(uri), "
        "medialake_node_core.locations.derived_location(uri, bucket=…) or (TS) "
        "StorageRoots.location(uri):\n" + "\n".join(offenders)
    )


def test_the_check_reads_every_node() -> None:
    assert len(_newest_version_dirs()) > 50
