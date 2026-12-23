"""Every shipped package pins resource ranges some shipped resource version satisfies.

The platform seeder publishes every package release in the repository, and
``publish_package`` resolves each resource's ``version_range`` against the resource
releases it has just published (TEMPLATE-007). A range no shipped version satisfies
fails the release, the failure fails the seeding custom resource, and
``PipelineHydrationStack`` rolls back. That is exactly what happened when the prompts
v3 rewrite shipped every prompt at a new major and deleted the old versions: 86
package releases still pinned ``^1.0.0`` of prompts that now exist only at 2.0.0 or
3.0.0 (dev14, 2026-11-27). Nothing in CI resolved the ranges before the deploy did.

This resolves every range of every shipped package release against the resource
versions in the tree, the way the seeder will.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from domain.errors import UnresolvableRangeError
from domain.manifests import parse_source_manifest
from domain.semver import resolve_range

TEMPLATES = Path(__file__).resolve().parents[3] / "extensions" / "templates"
PACKAGES = TEMPLATES / "packages"
RESOURCES = TEMPLATES / "resources"

# Package resource ``kind`` → the shipped resource folder.
_FOLDERS = {
    "prompt": "prompts",
    "pipeline": "pipelines",
    "schema": "schemas",
    "entity-view": "entity-views",
    "agent": "agents",
    "skill": "skills",
}


def _shipped_versions(kind: str, resource_ref: str) -> set[str]:
    folder = _FOLDERS.get(kind)
    if folder is None:
        return set()
    root = RESOURCES / folder / resource_ref
    if not root.is_dir():
        return set()
    return {p.name for p in root.iterdir() if p.is_dir() and p.name[:1].isdigit()}


def _releases() -> list[Path]:
    return sorted(
        version
        for package in PACKAGES.iterdir()
        if package.is_dir()
        for version in package.iterdir()
        if (version / "manifest.yaml").is_file()
    )


@pytest.mark.parametrize("release", _releases(), ids=lambda p: f"{p.parent.name}@{p.name}")
def test_every_resource_range_is_satisfied_by_a_shipped_version(release: Path) -> None:
    manifest = parse_source_manifest(
        yaml.safe_load((release / "manifest.yaml").read_text(encoding="utf-8"))
    )
    unresolved: list[str] = []
    for resource in manifest.spec.resources:
        shipped = _shipped_versions(resource.kind, resource.resource_ref)
        if resource.kind not in _FOLDERS:
            continue
        if not shipped:
            unresolved.append(f"{resource.kind} {resource.resource_ref}: no shipped versions")
            continue
        try:
            resolve_range(resource.version_range, shipped)
        except UnresolvableRangeError:
            unresolved.append(
                f"{resource.kind} {resource.resource_ref} {resource.version_range!r}: "
                f"shipped {sorted(shipped)}"
            )
    assert not unresolved, (
        f"{release.parent.name}@{release.name} pins ranges the seeder cannot resolve, so "
        "PipelineHydrationStack would roll back:\n  " + "\n  ".join(unresolved)
    )
