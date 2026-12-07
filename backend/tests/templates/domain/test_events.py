"""Unit tests for templates domain events + lineage anchor stability.

 (resource_logical_id stable anchor across releases),
9.2 (media-lake.templates events with snake_case detail), 9.3 (snake_case storage).
"""

from __future__ import annotations

import sys
from dataclasses import asdict
from pathlib import Path

_src = str(Path(__file__).resolve().parents[3] / "src")
if _src not in sys.path:
    sys.path.insert(0, _src)

from templates.domain.events import (
    PackagePublished,
    StandaloneResourcePublished,
    TemplatePublished,
)
from templates.domain.models import ResolvedResource


class TestEventShapes:
    def test_package_published_routing_and_detail(self) -> None:
        event = PackagePublished(package_id="sports-review-suite", package_release_version="1.2.0")
        assert event.source == "media-lake.templates"
        assert event.detail_type == "PackagePublished"
        detail = asdict(event)
        detail.pop("source")
        detail.pop("detail_type")
        assert detail == {
            "package_id": "sports-review-suite",
            "package_release_version": "1.2.0",
            "publication_state": "published",
        }
        # all detail keys are snake_case
        assert all("_" in k or k.islower() for k in detail)

    def test_standalone_resource_published(self) -> None:
        event = StandaloneResourcePublished(
            standalone_resource_id="review-system-prompt", resource_version="3.1.2", kind="prompt"
        )
        assert event.detail_type == "StandaloneResourcePublished"
        assert asdict(event)["kind"] == "prompt"

    def test_template_published_carries_tenant_and_breaking(self) -> None:
        event = TemplatePublished(
            template_id="tpl-7c2a",
            version="2.1.0",
            tenant_id="tenant-123",
            domain="pipeline",
            is_breaking=True,
        )
        detail = asdict(event)
        assert detail["tenant_id"] == "tenant-123"
        assert detail["is_breaking"] is True


class TestLineageAnchor:
    def test_resource_logical_id_stable_across_releases(self) -> None:
        v1 = ResolvedResource(
            resource_logical_id="pipeline.review.main",
            kind="pipeline",
            standalone_resource_id="sports-review-main-pipeline",
            resource_version="1.5.0",
        )
        v2 = ResolvedResource(
            resource_logical_id="pipeline.review.main",
            kind="pipeline",
            standalone_resource_id="sports-review-main-pipeline",
            resource_version="1.5.9",
        )
        # The logical id is the stable lineage anchor; only the version changes.
        assert v1.resource_logical_id == v2.resource_logical_id
        assert v1.resource_version != v2.resource_version
