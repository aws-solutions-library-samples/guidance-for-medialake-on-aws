"""Every shipped package release accounts for its predecessor's logical ids.

Publish runs ``assert_logical_ids_stable`` against the release's immediate SemVer
predecessor and refuses an undeclared drop. On a deployment that refusal fails the
platform template seeder, and with it ``PipelineHydrationStack``, which is the first
place the omission used to show. This gate runs the same check over the shipped catalog
so the author finds out at merge-request time.

"""

from __future__ import annotations

import pytest
import yaml
from domain.logical_id_stability import assert_logical_ids_stable, predecessor_version
from domain.manifests import TemplatePackageSpec

from tests.shipped_templates import packages_root


def _spec(package_id: str, version: str) -> dict:
    path = packages_root() / package_id / version / "manifest.yaml"
    return yaml.safe_load(path.read_text())["spec"]


def _releases() -> list[tuple[str, str, str]]:
    pairs = []
    for package in sorted(p for p in packages_root().iterdir() if p.is_dir()):
        versions = [v.name for v in package.iterdir() if (v / "manifest.yaml").is_file()]
        for version in versions:
            prior = predecessor_version(version, versions)
            if prior is not None:
                pairs.append((package.name, version, prior))
    return pairs


@pytest.mark.parametrize(("package_id", "version", "prior"), _releases())
def test_release_accounts_for_every_prior_logical_id(
    package_id: str, version: str, prior: str
) -> None:
    spec = TemplatePackageSpec.model_validate(_spec(package_id, version))
    assert_logical_ids_stable(
        package_id=package_id,
        version=version,
        prior_version=prior,
        prior_logical_ids=[r["logical_id"] for r in _spec(package_id, prior)["resources"]],
        resources=spec.resources,
        removed=spec.removed_resources,
    )
