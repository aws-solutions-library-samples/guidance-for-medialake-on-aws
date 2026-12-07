"""Unit tests for the templates domain entities.

 (resource_logical_id lineage anchor; snake_case
storage attributes) and the entity shapes used by the repository.
"""

from __future__ import annotations

import sys
from pathlib import Path

_src = str(Path(__file__).resolve().parents[3] / "src")
if _src not in sys.path:
    sys.path.insert(0, _src)

from templates.domain.manifests import ResourceKind
from templates.domain.models import (
    InternalTemplate,
    Package,
    PackageRelease,
    ResolvedResource,
    StandaloneResourceRecord,
    TemplateVersion,
)


class TestPackage:
    def test_to_api_response_is_snake_case_dict(self) -> None:
        body = Package(
            package_id="sports-review-suite", name="Sports Review Suite"
        ).to_api_response()
        assert body["package_id"] == "sports-review-suite"
        assert body["origin"] == "external"
        assert body["tenant_availability"]["mode"] == "all_tenants"

    def test_model_validate_drops_structural_keys(self) -> None:
        pkg = Package.model_validate(
            {
                "PK": "TENANT#SYSTEM",
                "SK": "PACKAGE#sports-review-suite#META",
                "entity_type": "Package",
                "package_id": "sports-review-suite",
                "name": "Sports Review Suite",
            }
        )
        assert pkg.package_id == "sports-review-suite"
        assert not hasattr(pkg, "PK")


class TestResolvedResourceAnchor:
    def test_lineage_anchor_field_present(self) -> None:
        assert "resource_logical_id" in ResolvedResource.model_fields
        rr = ResolvedResource(
            resource_logical_id="pipeline.review.main",
            kind="pipeline",
            standalone_resource_id="sports-review-main-pipeline",
            resource_version="1.5.9",
        )
        assert rr.resource_logical_id == "pipeline.review.main"
        assert rr.kind is ResourceKind.PIPELINE


class TestPackageRelease:
    def test_resolved_resources_coerced(self) -> None:
        release = PackageRelease(
            package_id="sports-review-suite",
            package_release_version="1.2.0",
            resolved_resources=[
                {
                    "resource_logical_id": "schema.review.output",
                    "kind": "schema",
                    "standalone_resource_id": "review-output-schema",
                    "resource_version": "1.2.4",
                }
            ],
        )
        assert release.importability_state == "importable"
        assert release.resolved_resources[0].kind is ResourceKind.SCHEMA


class TestStandaloneAndInternal:
    def test_standalone_record(self) -> None:
        rec = StandaloneResourceRecord(
            standalone_resource_id="review-system-prompt",
            resource_version="3.1.2",
            kind="prompt",
        )
        assert rec.to_api_response()["kind"] == "prompt"
        assert rec.origin == "external"

    def test_internal_template_defaults(self) -> None:
        tpl = InternalTemplate(template_id="tpl-7c2a", name="Acme Ingest", domain="pipeline")
        assert tpl.origin == "internal"
        assert tpl.scope == "tenant"
        assert tpl.draft_present is True
        assert tpl.is_deleted is False
        assert tpl.aliases == {}  # reserved for R18, empty in foundation

    def test_scope_derives_from_the_owning_partition(self) -> None:
        def _tpl(owner: str) -> InternalTemplate:
            return InternalTemplate(
                template_id="tpl-1", name="N", domain="pipeline", owner_tenant_id=owner
            )

        assert _tpl("t-1").scope == "tenant"
        assert _tpl("SYSTEM").scope == "platform"
        assert _tpl("PLATFORM").scope == "platform"
        # Reserved ids are matched case-insensitively, so a stray casing can
        # never derive tenant scope for shared content.
        assert _tpl("system").scope == "platform"

    def test_scope_is_not_settable(self) -> None:
        """``scope`` is computed; passing it must not override the partition."""
        tpl = InternalTemplate.model_validate(
            {
                "template_id": "tpl-1",
                "name": "N",
                "domain": "pipeline",
                "owner_tenant_id": "t-1",
                "scope": "platform",
            }
        )
        assert tpl.scope == "tenant"
        assert "scope" not in InternalTemplate.model_fields
        assert tpl.to_api_response()["scope"] == "tenant"

    def test_template_version_reserved_deprecation_fields(self) -> None:
        version = TemplateVersion(template_id="tpl-7c2a", version="2.1.0", domain="pipeline")
        assert version.is_deprecated is False
        assert version.deprecation_message is None
        assert version.deprecation_sunset is None
