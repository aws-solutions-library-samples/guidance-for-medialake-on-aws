"""Every shipped package release passes the publish-time logical-id check (TEMPLATE-029).

The platform seeder publishes each package's releases in version order and holds each
one to its predecessor with ``assert_logical_ids_stable``. A release that drops a
logical id without ``renamed_from`` or ``spec.removed_resources`` is refused, and the
refusal fails the whole seeding custom resource, so ``PipelineHydrationStack`` cannot
deploy. Nothing caught that before a deploy: news-persona-package 5.0.0 dropped the
unrouted lower-third consumer undeclared, and a fresh test deploy failed on it
(2026-11-22). This runs the same check, in the same order, over the repository.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from domain.errors import LogicalIdStabilityError
from domain.logical_id_stability import assert_logical_ids_stable, predecessor_version
from domain.manifests import parse_source_manifest

PACKAGES = Path(__file__).resolve().parents[3] / "extensions" / "templates" / "packages"


def _semver(name: str) -> tuple[int, ...]:
    return tuple(int(part) for part in name.split("."))


def _packages() -> list[Path]:
    return sorted(p for p in PACKAGES.iterdir() if p.is_dir())


@pytest.mark.parametrize("package", _packages(), ids=lambda p: p.name)
def test_every_release_publishes_against_its_predecessor(package: Path) -> None:
    versions = sorted(
        (v.name for v in package.iterdir() if (v / "manifest.yaml").is_file()), key=_semver
    )
    published: list[str] = []
    ids: dict[str, list[str]] = {}
    refused: list[str] = []
    for version in versions:
        manifest = parse_source_manifest(
            yaml.safe_load((package / version / "manifest.yaml").read_text(encoding="utf-8"))
        )
        spec = manifest.spec
        prior = predecessor_version(version, published)
        if prior is not None:
            try:
                assert_logical_ids_stable(
                    package_id=package.name,
                    version=version,
                    prior_version=prior,
                    prior_logical_ids=ids[prior],
                    resources=spec.resources,
                    removed=spec.removed_resources,
                )
            except LogicalIdStabilityError as exc:
                refused.append(str(exc))
                continue
        published.append(version)
        ids[version] = [r.logical_id for r in spec.resources]
    assert not refused, "\n".join(refused)
