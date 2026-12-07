"""Every shipped package release accounts for its predecessor's logical ids (TEMPLATE-029).

The publish-time lint only runs when the platform template seeder publishes a release into a
catalog that already holds its predecessor, which is to say at deploy, on an upgraded
environment. ``news-persona-package`` 5.0.0 dropped ``pipeline.news.interview.lower_third``
without declaring it: every unit test passed, a fresh environment published it, and an
environment holding 3.0.1 failed its deploy in the seeder custom resource. This runs the same
check over the deploy tree, against each release's shipped SemVer predecessor.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
import yaml

_src = str(Path(__file__).resolve().parents[3] / "src")
if _src not in sys.path:
    sys.path.insert(0, _src)

from templates.domain.errors import LogicalIdStabilityError  # noqa: E402
from templates.domain.logical_id_stability import (  # noqa: E402
    assert_logical_ids_stable,
    predecessor_version,
)
from templates.domain.manifests import parse_source_manifest  # noqa: E402

_PACKAGES = Path(__file__).resolve().parents[4] / "extensions" / "templates" / "packages"


def _releases() -> list[tuple[str, str, Path]]:
    out = []
    for manifest in sorted(_PACKAGES.glob("*/*/manifest.yaml")):
        out.append((manifest.parent.parent.name, manifest.parent.name, manifest))
    return out


def _manifest(path: Path):
    return parse_source_manifest(yaml.safe_load(path.read_text(encoding="utf-8")))


_ALL = _releases()
_BY_PACKAGE: dict[str, dict[str, Path]] = {}
for _package, _version, _path in _ALL:
    _BY_PACKAGE.setdefault(_package, {})[_version] = _path


def test_the_shipped_packages_are_found():
    assert len(_BY_PACKAGE) > 5


@pytest.mark.parametrize(
    ("package", "version"),
    [(p, v) for p, v, _ in _ALL],
    ids=[f"{p}@{v}" for p, v, _ in _ALL],
)
def test_a_release_accounts_for_its_predecessors_logical_ids(package, version):
    versions = _BY_PACKAGE[package]
    prior = predecessor_version(version, versions)
    if prior is None:
        pytest.skip("first release")
    manifest = _manifest(versions[version])
    prior_manifest = _manifest(versions[prior])
    try:
        assert_logical_ids_stable(
            package_id=package,
            version=version,
            prior_version=prior,
            prior_logical_ids=[r.logical_id for r in prior_manifest.spec.resources],
            resources=manifest.spec.resources,
            removed=manifest.spec.removed_resources,
        )
    except LogicalIdStabilityError as exc:
        pytest.fail(f"{exc}. An environment holding {package}@{prior} fails its deploy on this.")
