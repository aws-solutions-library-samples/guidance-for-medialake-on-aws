"""Resolving which version an update targets.

One place, and the same function the update chip uses: the nudge that told a user an update
exists and the planner that acts on it must agree about which version "newest" means, or
a user follows a nudge to 1.3.7 and is handed 1.3.6.

Validates: target resolution
"""

from __future__ import annotations

import sys
from dataclasses import dataclass
from pathlib import Path

import pytest

_src = str(Path(__file__).resolve().parents[3] / "src")
if _src not in sys.path:
    sys.path.insert(0, _src)

from templates.domain.errors import TemplateNotFoundError
from templates.infra.update_planner import newest_target_version


@dataclass
class _Version:
    version: str
    publication_state: str = "published"
    is_deprecated: bool = False


@dataclass
class _Release:
    package_release_version: str
    publication_state: str = "published"


@dataclass
class _Standalone:
    resource_version: str
    publication_state: str = "published"


class _Catalog:
    """Only the reads the resolver makes, so a wrong partition shows up as empty."""

    def __init__(self, *, packages=(), standalones=(), templates=None, owner=None):
        self.packages = list(packages)
        self.standalones = list(standalones)
        #: ``{(owner_tenant_id, template_id): [versions]}`` — keyed by partition on
        #: purpose: reading the wrong one has to return nothing, which is exactly how
        #: the live defect presented.
        self.templates = dict(templates or {})
        self.owner = owner
        self.resolve_calls: list[tuple[str, str]] = []

    def list_package_releases(self, package_id):
        return self.packages

    def list_standalone_releases(self, resource_id):
        return self.standalones

    def list_template_versions(self, owner_tenant_id, template_id):
        return self.templates.get((owner_tenant_id, template_id), [])

    def resolve_internal_template(self, template_id, *, tenant_id):
        self.resolve_calls.append((template_id, tenant_id))
        return (self.owner, object()) if self.owner else None


class TestPackagePlane:
    def test_it_picks_the_highest_semver_not_the_write_order(self):
        catalog = _Catalog(packages=[_Release("1.10.0"), _Release("1.9.0")])
        assert (
            newest_target_version(catalog, plane="package", entry_id="pkg", tenant_id="t-1")
            == "1.10.0"
        )

    def test_a_draft_release_is_never_a_target(self):
        """Inherited from `newest_eligible_version`: a draft or deprecated release is not
        something to nudge anyone toward, so it is not something to update to either."""
        catalog = _Catalog(
            packages=[_Release("1.0.0"), _Release("2.0.0", publication_state="draft")]
        )
        assert (
            newest_target_version(catalog, plane="package", entry_id="pkg", tenant_id="t-1")
            == "1.0.0"
        )

    def test_no_releases_means_no_target(self):
        assert (
            newest_target_version(_Catalog(), plane="package", entry_id="pkg", tenant_id="t-1")
            is None
        )


class TestResourcePlane:
    def test_it_reads_the_standalone_version_field(self):
        catalog = _Catalog(standalones=[_Standalone("3.4.0"), _Standalone("3.3.0")])
        assert (
            newest_target_version(catalog, plane="resource", entry_id="res", tenant_id="t-1")
            == "3.4.0"
        )


class TestInternalTemplatePlane:
    """The partition matters, and reading the wrong one fails **silently**.

    A shipped internal template lives in the SYSTEM partition and is resolved into a
    tenant. Reading versions under the caller's tenant finds none, so the planner reports
    "no version is available to update to" for an entry that has several: for example
    `default-image-pipeline`, which the catalog listed
    at 1.4.1 while the preview claimed there was nothing to update to.
    """

    def test_it_reads_the_owner_partition_the_job_recorded(self):
        catalog = _Catalog(templates={("SYSTEM", "tpl"): [_Version("1.4.1"), _Version("1.4.0")]})
        assert (
            newest_target_version(
                catalog,
                plane="internal_template",
                entry_id="tpl",
                tenant_id="t-1",
                owner_tenant_id="SYSTEM",
            )
            == "1.4.1"
        )
        # The recorded owner is enough; no second resolution is needed.
        assert catalog.resolve_calls == []

    def test_the_callers_tenant_is_not_assumed(self):
        catalog = _Catalog(templates={("SYSTEM", "tpl"): [_Version("1.4.1")]}, owner="SYSTEM")
        assert (
            newest_target_version(
                catalog, plane="internal_template", entry_id="tpl", tenant_id="t-1"
            )
            == "1.4.1"
        )
        # Falls back to the same resolution the loader uses, walking tenant → system.
        assert catalog.resolve_calls == [("tpl", "t-1")]

    def test_a_tenant_owned_template_resolves_to_its_own_partition(self):
        catalog = _Catalog(templates={("t-1", "tpl"): [_Version("2.0.0")]}, owner="t-1")
        assert (
            newest_target_version(
                catalog, plane="internal_template", entry_id="tpl", tenant_id="t-1"
            )
            == "2.0.0"
        )

    def test_an_unresolvable_template_has_no_target(self):
        assert (
            newest_target_version(
                _Catalog(), plane="internal_template", entry_id="tpl", tenant_id="t-1"
            )
            is None
        )

    def test_a_deprecated_version_is_never_a_target(self):
        catalog = _Catalog(
            templates={
                ("SYSTEM", "tpl"): [_Version("1.0.0"), _Version("2.0.0", is_deprecated=True)]
            }
        )
        assert (
            newest_target_version(
                catalog,
                plane="internal_template",
                entry_id="tpl",
                tenant_id="t-1",
                owner_tenant_id="SYSTEM",
            )
            == "1.0.0"
        )


class TestUnknownPlane:
    def test_it_refuses_rather_than_returning_none(self):
        """`None` would read as "nothing to update to", which is a different fact from
        "this plane does not exist" and would hide a wiring error."""
        with pytest.raises(TemplateNotFoundError):
            newest_target_version(_Catalog(), plane="spaceship", entry_id="x", tenant_id="t-1")
