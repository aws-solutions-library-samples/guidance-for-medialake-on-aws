"""Locating the shipped template library from a test.

The library is laid out as::

    extensions/templates/resources/{kind}s/{entry_id}/{version}/
    extensions/templates/packages/{package_id}/{version}/

Resources are grouped by kind — ``schemas/``, ``pipelines/``, ``prompts/``,
``skills/``, ``agents/``. Packages are not, because there is one kind of package.

Eight test modules across three domains read this tree, and before this helper
each carried its own ``_REPO / "extensions" / "templates" / "resources"`` plus its
own glob depth. That is eight places to fix when the layout moves, and the failure
mode is quiet: a glob whose depth no longer matches returns an EMPTY list, so a
parametrized gate over the shipped content silently checks nothing and passes.
:func:`shipped_resource_manifests` therefore refuses to return nothing.

The production-side twin is ``infra/template_sources.py``; that one cannot be
imported here because ``infra`` is not on the backend test path.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

import yaml

__all__ = [
    "kind_folder",
    "package_resource_manifests",
    "packages_root",
    "resource_dir",
    "resources_root",
    "shipped_package_manifests",
    "shipped_resource_manifests",
    "unmaintained_package_ids",
]

#: Repo root, from ``backend/tests/shipped_templates.py``.
_REPO = Path(__file__).resolve().parents[2]


def resources_root(repo_root: Path | None = None) -> Path:
    return (repo_root or _REPO) / "extensions" / "templates" / "resources"


def packages_root(repo_root: Path | None = None) -> Path:
    return (repo_root or _REPO) / "extensions" / "templates" / "packages"


def kind_folder(kind: str) -> str:
    """``schema`` -> ``schemas``. The one place pluralization is assumed."""
    return f"{kind}s"


def resource_dir(entry_id: str, version: str, repo_root: Path | None = None) -> Path:
    """One shipped resource version, located without knowing its kind.

    Raises:
        AssertionError: If no kind folder holds it, or more than one does. Both are
            authoring faults a test should surface by name rather than by an
            eventual ``FileNotFoundError`` on a path built from a guess.
    """
    root = resources_root(repo_root)
    matches = sorted(p for p in root.glob(f"*/{entry_id}/{version}") if p.is_dir())
    assert matches, (
        f"{entry_id}@{version} is not under any kind folder in {root} — check the "
        "id, the version, and that it was not left in the old flat layout"
    )
    assert len(matches) == 1, f"{entry_id}@{version} exists under several kinds: " + ", ".join(
        m.parent.parent.name for m in matches
    )
    return matches[0]


def shipped_resource_manifests(repo_root: Path | None = None) -> list[Path]:
    """Every shipped resource manifest, ordered.

    Refuses to return an empty list. A gate parametrized over this is the whole
    point of these files, and a glob that quietly matches nothing turns every such
    gate green — which is how a layout change could remove the coverage without
    removing a single test.
    """
    found = sorted(resources_root(repo_root).glob("*/*/*/manifest.yaml"))
    assert found, (
        f"no resource manifests under {resources_root(repo_root)} — the layout "
        "moved and this helper's glob depth no longer matches it"
    )
    return found


def shipped_package_manifests(repo_root: Path | None = None) -> list[Path]:
    """Every shipped package manifest, ordered. Also refuses to be empty."""
    found = sorted(packages_root(repo_root).glob("*/*/manifest.yaml"))
    assert found, f"no package manifests under {packages_root(repo_root)}"
    return found


def unmaintained_package_ids(repo_root: Path | None = None) -> frozenset[str]:
    """The packages ``extensions/templates/unmaintained.yaml`` holds back from publication.

    The gates that ask whether the shipped packages install together, and whether they
    keep up with the resources they carry, leave these out. No deployment's catalog
    offers them and they get no new release, so counting them would hold every resource
    they share with a maintained package at the version they accept today.

    An absent registry lists nothing, as it does for the catalog seeder
    (``infra/template_sources.py``).
    """
    path = (repo_root or _REPO) / "extensions" / "templates" / "unmaintained.yaml"
    if not path.is_file():
        return frozenset()
    packages = (yaml.safe_load(path.read_text(encoding="utf-8")) or {}).get("packages") or {}
    assert isinstance(packages, dict), f"{path}: 'packages' must be a mapping keyed by id"
    return frozenset(map(str, packages))


def package_resource_manifests(
    *package_manifests: Mapping[str, Any], repo_root: Path | None = None
) -> list[Path]:
    """Every shipped version of each resource the given package manifests reference, ordered.

    What a test must publish before it publishes those packages. A package release
    resolves each range against the versions available to it, so EVERY version of a
    referenced resource is included and range resolution still sees every candidate.

    Publishing the whole catalog for the same purpose made a test's runtime grow with
    every resource shipped anywhere — each publish runs the full gate set against a
    moto-backed store — until such fixtures crossed the 120 s per-test timeout in CI.
    ``test_example_content.py::test_example_package_publishes_cleanly`` still publishes
    the whole catalog, once, as the end-to-end check that all of it publishes.

    Raises:
        AssertionError: If a package names a resource that ships no version, which
            would otherwise surface later as an unresolvable range.
    """
    wanted = {
        (kind_folder(str(entry["kind"])), str(entry["resource_ref"]))
        for manifest in package_manifests
        for entry in (manifest.get("spec") or {}).get("resources") or []
    }
    assert wanted, "no package resources to collect — pass the packages' parsed manifests"
    # resources/{kind}s/{entry_id}/{version}/manifest.yaml
    shipped = shipped_resource_manifests(repo_root)
    by_id: dict[str, list[Path]] = {}
    for path in shipped:
        by_id.setdefault(path.parents[1].name, []).append(path)
    missing = sorted(w for w in wanted if w[1] not in by_id)
    assert not missing, f"packages reference resources that ship no version: {missing}"
    # An import also plans what each resource declares it depends on
    # (`infra/plan_loader.expand_dependencies`), so those are published too, transitively.
    ids = {entry_id for _kind, entry_id in wanted}
    pending = list(ids)
    while pending:
        entry_id = pending.pop()
        for path in by_id.get(entry_id, []):
            manifest = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
            for dep in (manifest.get("spec") or {}).get("dependencies") or []:
                target = str(dep.get("target") or "")
                if dep.get("type") in ("depends_on", "references") and target not in ids:
                    assert target in by_id, (
                        f"{entry_id} depends on {target}, which ships no version"
                    )
                    ids.add(target)
                    pending.append(target)
    return [path for path in shipped if path.parents[1].name in ids]
