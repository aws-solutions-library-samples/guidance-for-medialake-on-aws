"""Pipeline tag validation/normalization and projection tests."""

from __future__ import annotations

import pytest
from domain.pipeline_tags import (
    MAX_TAG_LENGTH,
    MAX_TAGS_PER_PIPELINE,
    TagValidationError,
    normalize_tags,
)


class TestNormalizeTags:
    def test_lowercases_and_strips(self):
        assert normalize_tags(["  Prod ", "VIDEO"]) == ["prod", "video"]

    def test_deduplicates_preserving_order(self):
        assert normalize_tags(["prod", "Prod", "video", "prod"]) == ["prod", "video"]

    def test_empty_list_is_valid(self):
        assert normalize_tags([]) == []

    def test_rejects_empty_tag(self):
        with pytest.raises(TagValidationError, match="empty"):
            normalize_tags(["prod", "  "])

    def test_rejects_overlong_tag(self):
        with pytest.raises(TagValidationError, match="64"):
            normalize_tags(["a" * (MAX_TAG_LENGTH + 1)])

    def test_accepts_max_length_tag(self):
        assert normalize_tags(["a" * MAX_TAG_LENGTH]) == ["a" * MAX_TAG_LENGTH]

    def test_rejects_more_than_20_tags(self):
        tags = [f"tag-{i}" for i in range(MAX_TAGS_PER_PIPELINE + 1)]
        with pytest.raises(TagValidationError, match="at most 20"):
            normalize_tags(tags)

    def test_accepts_exactly_20_tags(self):
        tags = [f"tag-{i}" for i in range(MAX_TAGS_PER_PIPELINE)]
        assert normalize_tags(tags) == tags

    @pytest.mark.parametrize("bad", ["pro d", "prod_1", "prod!", "-prod", "prod-", "é"])
    def test_rejects_invalid_characters(self, bad):
        with pytest.raises(TagValidationError):
            normalize_tags([bad])

    @pytest.mark.parametrize("good", ["prod", "video-2024", "a", "0", "a-b-c"])
    def test_accepts_valid_shapes(self, good):
        assert normalize_tags([good]) == [good]


class TestPipelineModelTags:
    def test_pipeline_defaults_to_no_tags(self):
        from domain.models import DeploymentStatus, Pipeline

        p = Pipeline(
            pipeline_id="p1",
            tenant_id="t1",
            name="n",
            description="",
            active=True,
            status=DeploymentStatus.DRAFT,
        )
        assert p.tags == []

    def test_pipeline_hydrates_tags_from_dynamo_item(self):
        from domain.models import Pipeline

        item = {
            "pipeline_id": "p1",
            "tenant_id": "t1",
            "name": "n",
            "description": "",
            "active": True,
            "status": "draft",
            "tags": ["prod", "video"],
        }
        assert Pipeline.from_dynamo_item(item).tags == ["prod", "video"]


class TestSearchProjection:
    def test_indexer_document_carries_tags(self):
        from workers.pipelines_search_indexer.handler import _to_pipeline_document

        doc = _to_pipeline_document(
            {"pipeline_id": "p1", "tenant_id": "t1", "tags": ["prod", "video"]}
        )
        assert doc["tags"] == ["prod", "video"]

    def test_indexer_document_defaults_tags_empty(self):
        from workers.pipelines_search_indexer.handler import _to_pipeline_document

        doc = _to_pipeline_document({"pipeline_id": "p1", "tenant_id": "t1"})
        assert doc["tags"] == []

    def test_mapping_declares_tags_keyword(self):
        from infra.search_client import _PIPELINES_MAPPING

        assert _PIPELINES_MAPPING["mappings"]["properties"]["tags"] == {"type": "keyword"}

    def test_summary_roundtrips_tags(self):
        from infra.search_client import PipelineDocumentMapper

        summary = PipelineDocumentMapper.from_document(
            {"pipeline_id": "p1", "tenant_id": "t1", "tags": ["prod"]}
        )
        assert summary.tags == ["prod"]

    def test_tag_filter_is_term_clause(self):
        """The tag filter narrows within the mandatory tenant scope."""
        from unittest.mock import MagicMock

        from infra.search_client import PipelineFilters, PipelineSearchClient

        client = MagicMock()
        client.search.return_value = {"hits": {"hits": []}}
        sc = PipelineSearchClient(tenant_id="t1", os_client=client)
        sc.search_pipelines(filters=PipelineFilters(tag="prod"))

        body = client.search.call_args.kwargs["body"]
        must = body["query"]["bool"]["must"]
        assert {"term": {"tenant_id": "t1"}} in must
        assert {"term": {"tags": "prod"}} in must

    def test_visibility_filter_composes_as_must(self):
        from unittest.mock import MagicMock

        from infra.search_client import PipelineSearchClient

        client = MagicMock()
        client.search.return_value = {"hits": {"hits": []}}
        sc = PipelineSearchClient(tenant_id="t1", os_client=client)
        vis = {"bool": {"should": [{"terms": {"tags": ["prod"]}}], "minimum_should_match": 1}}
        sc.search_pipelines(visibility_filter=vis)

        body = client.search.call_args.kwargs["body"]
        must = body["query"]["bool"]["must"]
        assert {"term": {"tenant_id": "t1"}} in must
        assert vis in must
