"""Walk ``extensions/`` and yield every versioned artifact, family by family.

The layout the whole contract rests on::

    extensions/<family>/<id>/README.md
    extensions/<family>/<id>/<version>/release.yaml
    extensions/<family>/<id>/<version>/<manifest>

Families and their manifest file:

    nodes                  extensions/nodes/<id>/<ver>/node-manifest.json
    templates (resources)  extensions/templates/resources/<kind>/<id>/<ver>/manifest.yaml
    templates (packages)   extensions/templates/packages/<id>/<ver>/manifest.yaml
    connectors             extensions/connectors/<id>/<ver>/template.yaml
    agents                 extensions/agents/<id>/<ver>/agent-manifest.json
    images                 extensions/images/<id>/<ver>/image-manifest.json
    blocks                 extensions/blocks/<id>/<ver>/block-manifest.json
    models                 extensions/models/<id>/<ver>/manifest.yaml
    spaces                 extensions/spaces/<id>/<ver>/space-manifest.json

Discovery is by directory shape, not by manifest content, so a version
directory with a missing or broken manifest is still *found* and can be
reported (G1) rather than silently skipped.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

_SEMVER_DIR = re.compile(r"^v?(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)(?:-[0-9A-Za-z.-]+)?$")

MANIFEST_FILE = {
    "node": "node-manifest.json",
    "resource": "manifest.yaml",
    "package": "manifest.yaml",
    "connector": "template.yaml",
    "agent": "agent-manifest.json",
    "image": "image-manifest.json",
    "block": "block-manifest.json",
    "model": "manifest.yaml",
    "space": "space-manifest.json",
}


@dataclass(frozen=True)
class Artifact:
    """One artifact (an id under a family) and all of its version directories."""

    family: str  # node | resource | package | connector | agent | image | block | model | space
    artifact_id: str  # the directory name
    root: Path  # extensions/<family>/.../<id>
    versions: tuple[Version, ...]  # sorted by semver ascending

    @property
    def readme(self) -> Path:
        return self.root / "README.md"


@dataclass(frozen=True)
class Version:
    family: str
    artifact_id: str
    version: str  # directory name as written (may carry a stray "v" — G5 catches it)
    dir: Path

    @property
    def release_yaml(self) -> Path:
        return self.dir / "release.yaml"

    @property
    def manifest(self) -> Path:
        return self.dir / MANIFEST_FILE[self.family]

    @property
    def semver_key(self) -> tuple[int, int, int]:
        m = _SEMVER_DIR.match(self.version)
        assert m, self.version
        return int(m.group(1)), int(m.group(2)), int(m.group(3))

    @property
    def label(self) -> str:
        return f"{self.family}:{self.artifact_id}@{self.version}"


def _version_dirs(artifact_root: Path) -> list[Path]:
    return sorted(
        (p for p in artifact_root.iterdir() if p.is_dir() and _SEMVER_DIR.match(p.name)),
        key=lambda p: tuple(int(x) for x in _SEMVER_DIR.match(p.name).groups()[:3]),  # type: ignore[union-attr]
    )


def _artifact(family: str, root: Path) -> Artifact | None:
    dirs = _version_dirs(root)
    if not dirs:
        return None
    versions = tuple(Version(family, root.name, d.name, d) for d in dirs)
    return Artifact(family, root.name, root, versions)


def iter_artifacts(extensions_root: Path) -> Iterator[Artifact]:
    """Yield every artifact under ``extensions/``, in a stable order."""
    nodes = extensions_root / "nodes"
    if nodes.is_dir():
        for root in sorted(p for p in nodes.iterdir() if p.is_dir()):
            if (a := _artifact("node", root)) is not None:
                yield a

    resources = extensions_root / "templates" / "resources"
    if resources.is_dir():
        for kind_dir in sorted(p for p in resources.iterdir() if p.is_dir()):
            for root in sorted(p for p in kind_dir.iterdir() if p.is_dir()):
                if (a := _artifact("resource", root)) is not None:
                    yield a

    packages = extensions_root / "templates" / "packages"
    if packages.is_dir():
        for root in sorted(p for p in packages.iterdir() if p.is_dir()):
            if (a := _artifact("package", root)) is not None:
                yield a

    connectors = extensions_root / "connectors"
    if connectors.is_dir():
        for root in sorted(p for p in connectors.iterdir() if p.is_dir()):
            if (a := _artifact("connector", root)) is not None:
                yield a

    agents = extensions_root / "agents"
    if agents.is_dir():
        for root in sorted(p for p in agents.iterdir() if p.is_dir()):
            if (a := _artifact("agent", root)) is not None:
                yield a
    images = extensions_root / "images"
    if images.is_dir():
        for root in sorted(p for p in images.iterdir() if p.is_dir()):
            if (a := _artifact("image", root)) is not None:
                yield a

    blocks = extensions_root / "blocks"
    if blocks.is_dir():
        for root in sorted(p for p in blocks.iterdir() if p.is_dir()):
            if (a := _artifact("block", root)) is not None:
                yield a

    models = extensions_root / "models"
    if models.is_dir():
        for root in sorted(p for p in models.iterdir() if p.is_dir()):
            if (a := _artifact("model", root)) is not None:
                yield a

    # ``extensions/spaces/`` also holds files (``first-party.yaml``, the generated schema);
    # only directories are artifacts.
    spaces = extensions_root / "spaces"
    if spaces.is_dir():
        for root in sorted(p for p in spaces.iterdir() if p.is_dir()):
            if (a := _artifact("space", root)) is not None:
                yield a


def iter_versions(extensions_root: Path) -> Iterator[Version]:
    for artifact in iter_artifacts(extensions_root):
        yield from artifact.versions
