"""Where the shipped template library lives on disk, and how to walk it.

The layout is::

    extensions/templates/resources/{kind}s/{entry_id}/{version}/
    extensions/templates/packages/{package_id}/{version}/

Resources are grouped by kind — ``schemas/``, ``pipelines/``, ``prompts/``,
``skills/``, ``agents/`` — because a flat directory of 34 entries sorted
alphabetically interleaved every kind, so a schema sat between two pipelines and
the library gave no sense of what it contained. Packages are NOT grouped: there is one
kind of package.

This module exists because three separate constructs resolve these paths — the
platform catalog seeder, the co-located prompt seeder, and the product-shot
seeder — and each had its own copy of the ``extensions/templates/resources``
literal. One copy per caller is how a layout change becomes a hunt.

The kind folder is derived, never mapped: every shipped ``metadata.kind``
pluralizes with a bare ``s``, and :func:`kind_folder` is the one place that is
assumed, so a kind that breaks the rule fails in a single named function rather
than by silently looking in the wrong directory.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

__all__ = [
    "PACKAGES_ROOT_PARTS",
    "RESOURCES_ROOT_PARTS",
    "UNMAINTAINED_REGISTRY_PARTS",
    "ShippedResource",
    "Unmaintained",
    "iter_shipped_resources",
    "kind_folder",
    "packages_root",
    "resource_dir",
    "resources_root",
    "unmaintained_templates",
]

RESOURCES_ROOT_PARTS = ("extensions", "templates", "resources")
PACKAGES_ROOT_PARTS = ("extensions", "templates", "packages")
#: The registry of templates that stay in the repository but are never published.
UNMAINTAINED_REGISTRY_PARTS = ("extensions", "templates", "unmaintained.yaml")


def resources_root(repo_root: Path) -> Path:
    return repo_root.joinpath(*RESOURCES_ROOT_PARTS)


def packages_root(repo_root: Path) -> Path:
    return repo_root.joinpath(*PACKAGES_ROOT_PARTS)


def kind_folder(kind: str) -> str:
    """``schema`` -> ``schemas``. The one place pluralization is assumed."""
    return f"{kind}s"


class ShippedResource:
    """One shipped resource version, located on disk.

    ``kind`` is read from the DIRECTORY rather than the manifest so a caller can
    know where it is before parsing it; ``iter_shipped_resources`` asserts the two
    agree, which is what keeps the directory honest.
    """

    __slots__ = ("kind", "entry_id", "version", "manifest_path")

    def __init__(self, kind: str, entry_id: str, version: str, manifest_path: Path) -> None:
        self.kind = kind
        self.entry_id = entry_id
        self.version = version
        self.manifest_path = manifest_path

    @property
    def directory(self) -> Path:
        return self.manifest_path.parent

    def __repr__(self) -> str:  # pragma: no cover — diagnostics only
        return f"ShippedResource({self.kind}, {self.entry_id}, {self.version})"


def iter_shipped_resources(repo_root: Path) -> Iterator[ShippedResource]:
    """Every shipped resource version, ordered by (kind folder, id, version).

    Raises:
        ValueError: If a manifest's ``metadata.kind`` does not match the folder it
            sits in. A misfiled resource is worse than a missing one: it publishes
            under the wrong kind facet and nothing downstream re-checks.
    """
    import yaml

    root = resources_root(repo_root)
    if not root.is_dir():
        return
    for manifest_path in sorted(root.glob("*/*/*/manifest.yaml")):
        version = manifest_path.parent.name
        entry_id = manifest_path.parent.parent.name
        folder = manifest_path.parent.parent.parent.name
        declared = (yaml.safe_load(manifest_path.read_text()) or {}).get("metadata", {}).get("kind")
        if declared and kind_folder(declared) != folder:
            raise ValueError(
                f"{entry_id}@{version} declares kind {declared!r} but sits in "
                f"{folder!r} — it would publish under the wrong kind facet. Move it "
                f"to {kind_folder(declared)}/ or correct metadata.kind."
            )
        yield ShippedResource(declared or folder.rstrip("s"), entry_id, version, manifest_path)


def resource_dir(repo_root: Path, entry_id: str, version: str) -> Path:
    """Locate one shipped resource version without knowing its kind.

    Callers that hold a ``(entry_id, version)`` pin — the hydration lists in
    ``TemplatesService`` — do not know the kind, and hardcoding one at each call
    site would mean a resource cannot change kind without touching the pins.

    Raises:
        FileNotFoundError: If no kind folder holds it.
        ValueError: If more than one does, which would make the pin ambiguous.
    """
    root = resources_root(repo_root)
    matches = sorted(p for p in root.glob(f"*/{entry_id}/{version}") if p.is_dir())
    if not matches:
        raise FileNotFoundError(
            f"Shipped resource {entry_id}@{version} is not under any kind folder in "
            f"{root} — check the id, the version, and that the directory was not "
            "left in the old flat layout."
        )
    if len(matches) > 1:
        raise ValueError(
            f"Shipped resource {entry_id}@{version} exists under several kinds: "
            + ", ".join(str(m.parent.parent.name) for m in matches)
        )
    return matches[0]


class Unmaintained:
    """Templates that stay in the repository but are never published.

    Read from ``extensions/templates/unmaintained.yaml``. The catalog seeder skips
    every version of each entry, and hydration refuses to select one, so a new
    deployment never offers them. The registry names packages and, separately, the
    resources only those packages carry; the backend guard test holds the second list
    to the computed set, so this class trusts the file rather than recomputing it.
    """

    __slots__ = ("packages", "resources")

    def __init__(self, packages: frozenset[str], resources: frozenset[str]) -> None:
        self.packages = packages
        self.resources = resources

    def excludes(self, plane: str, entry_id: str) -> bool:
        """``plane`` is ``"package"`` or ``"resource"``, as the catalog bundle spells it."""
        if plane == "package":
            return entry_id in self.packages
        if plane == "resource":
            return entry_id in self.resources
        raise ValueError(f"unknown catalog plane {plane!r}")

    def __bool__(self) -> bool:
        return bool(self.packages or self.resources)


def unmaintained_templates(repo_root: Path) -> Unmaintained:
    """The unmaintained registry, or an empty one when the file is absent.

    Raises:
        ValueError: If the file is not the documented shape. A malformed registry is
            refused rather than read as empty: empty would silently publish everything
            it was written to hold back.
    """
    import yaml

    path = repo_root.joinpath(*UNMAINTAINED_REGISTRY_PARTS)
    if not path.is_file():
        return Unmaintained(frozenset(), frozenset())
    data = yaml.safe_load(path.read_text()) or {}
    if not isinstance(data, dict):
        raise ValueError(f"{path} must be a mapping with 'packages' and 'resources'")
    packages = data.get("packages") or {}
    resources = data.get("resources") or {}
    if not isinstance(packages, dict) or not isinstance(resources, dict):
        raise ValueError(f"{path}: 'packages' and 'resources' must both be mappings keyed by id")
    unknown = set(data) - {"packages", "resources"}
    if unknown:
        raise ValueError(f"{path}: unknown top-level keys {sorted(unknown)}")
    return Unmaintained(frozenset(map(str, packages)), frozenset(map(str, resources)))
