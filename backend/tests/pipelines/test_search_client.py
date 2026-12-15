"""Unit tests for Pipeline Search Client and document mappers.

Tests tenant isolation enforcement, search queries, document mapping,
filter application, cursor-based pagination, and SEARCH_UNAVAILABLE error.

"""

from __future__ import annotations

import base64
import json
from unittest.mock import MagicMock

import pytest
from domain.models import (
    DeploymentStatus,
    Execution,
    ExecutionPattern,
    ExecutionStatus,
    NodeCategory,
    NodeConfig,
    Pipeline,
    PipelineConfiguration,
    PipelineSettings,
)
from infra.playback_mappings import STATE_READ_ALIAS
from infra.search_client import (
    INDEX_PIPELINES,
    SEARCH_UNAVAILABLE,
    ExecutionDocumentMapper,
    ExecutionFilters,
    ExecutionSummary,
    PipelineDocumentMapper,
    PipelineFilters,
    PipelineSearchClient,
    PipelineSummary,
    SearchUnavailableError,
)
from opensearchpy.exceptions import OpenSearchException

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_pipeline(**overrides) -> Pipeline:
    defaults = {
        "pipeline_id": "pipe-001",
        "tenant_id": "t-abc",
        "name": "My Pipeline",
        "description": "A test pipeline",
        "active": True,
        "status": DeploymentStatus.DEPLOYED,
        "configuration": PipelineConfiguration(
            nodes=[
                NodeConfig(
                    instance_id="n_00000001",
                    node_type="s3-upload",
                    alias="s3_upload",
                    category=NodeCategory.MEDIA_PROCESSING,
                    execution_pattern=ExecutionPattern.LAMBDA,
                ),
                NodeConfig(
                    instance_id="n_00000002",
                    node_type="event-trigger",
                    alias="event_trigger",
                    category=NodeCategory.TRIGGER,
                    execution_pattern=ExecutionPattern.LAMBDA,
                ),
            ],
            edges=[],
            settings=PipelineSettings(),
        ),
        "current_version": 3,
        "team_id": "team-1",
        "project_id": "proj-1",
        "owner_id": "user-1",
        "created_by": "user-1",
        "created_at": "2024-01-01T00:00:00Z",
        "updated_at": "2024-06-01T00:00:00Z",
        "source_template_id": "tmpl-1",
    }
    defaults.update(overrides)
    return Pipeline(**defaults)


def _make_execution(**overrides) -> Execution:
    defaults = {
        "execution_id": "exec-001",
        "tenant_id": "t-abc",
        "pipeline_id": "pipe-001",
        "pipeline_name": "My Pipeline",
        "pipeline_version": 2,
        "status": ExecutionStatus.SUCCEEDED,
        "start_time": "2023-11-14T22:13:20Z",
        "end_time": "2023-11-14T22:14:20Z",
        "duration_seconds": 60,
        "error_type": None,
        "trigger_source": "eventbridge",
        "environment_slug": "production",
    }
    defaults.update(overrides)
    return Execution(**defaults)


def _os_search_response(hits: list[dict], sort_values: list | None = None) -> dict:
    """Build a mock OpenSearch search response."""
    os_hits = []
    for i, src in enumerate(hits):
        os_hits.append(
            {
                "_index": "test",
                "_id": str(i),
                "_source": src,
                "sort": sort_values[i] if sort_values else [i],
            }
        )
    return {"hits": {"hits": os_hits, "total": {"value": len(hits)}}}


# ---------------------------------------------------------------------------
# PipelineDocumentMapper tests
# ---------------------------------------------------------------------------


class TestPipelineDocumentMapper:
    def test_to_document_maps_all_fields(self):
        pipeline = _make_pipeline()
        doc = PipelineDocumentMapper.to_document(pipeline)

        assert doc["pipeline_id"] == "pipe-001"
        assert doc["tenant_id"] == "t-abc"
        assert doc["name"] == "My Pipeline"
        assert doc["description"] == "A test pipeline"
        assert doc["status"] == "deployed"
        assert doc["active"] is True
        assert doc["created_by"] == "user-1"
        assert doc["team_id"] == "team-1"
        assert doc["project_id"] == "proj-1"
        assert doc["owner_id"] == "user-1"
        assert doc["node_count"] == 2
        assert doc["trigger_count"] == 1
        assert doc["trigger_types"] == ["event-trigger"]
        assert doc["current_version"] == 3
        assert doc["source_template_id"] == "tmpl-1"
        assert doc["created_at"] == "2024-01-01T00:00:00Z"
        assert doc["updated_at"] == "2024-06-01T00:00:00Z"

    def test_to_document_handles_no_configuration(self):
        pipeline = _make_pipeline(configuration=None)
        doc = PipelineDocumentMapper.to_document(pipeline)
        assert doc["node_count"] == 0
        assert doc["trigger_count"] == 0
        assert doc["trigger_types"] == []

    def test_to_document_counts_a_canvas_authored_trigger(self):
        """A trigger whose `category` says "flow" is still a trigger.

        The canvas serializer defaults `category` to "flow", so every
        canvas-authored pipeline stores its trigger that way while seeded
        templates hard-code "trigger". Keying off `category` alone reported
        trigger_count 0 for the entire canvas-authored population.
        """
        pipeline = _make_pipeline(
            configuration=PipelineConfiguration(
                nodes=[
                    NodeConfig(
                        instance_id="n_00000001",
                        node_type="schedule-trigger",
                        alias="schedule_trigger",
                        category=NodeCategory.FLOW,
                        execution_pattern=ExecutionPattern.LAMBDA,
                    ),
                ],
                edges=[],
                settings=PipelineSettings(),
            )
        )
        doc = PipelineDocumentMapper.to_document(pipeline)
        assert doc["trigger_types"] == ["schedule-trigger"]
        assert doc["trigger_count"] == 1

    def test_to_document_deduplicates_and_sorts_trigger_types(self):
        # Two schedule triggers are one KIND of trigger, and the order must not
        # depend on node order or a document churns on every reindex.
        pipeline = _make_pipeline(
            configuration=PipelineConfiguration(
                nodes=[
                    NodeConfig(
                        instance_id="n_00000001",
                        node_type="schedule-trigger",
                        alias="nightly",
                        category=NodeCategory.FLOW,
                        execution_pattern=ExecutionPattern.LAMBDA,
                    ),
                    NodeConfig(
                        instance_id="n_00000002",
                        node_type="manual-trigger",
                        alias="manual",
                        category=NodeCategory.FLOW,
                        execution_pattern=ExecutionPattern.LAMBDA,
                    ),
                    NodeConfig(
                        instance_id="n_00000003",
                        node_type="schedule-trigger",
                        alias="hourly",
                        category=NodeCategory.FLOW,
                        execution_pattern=ExecutionPattern.LAMBDA,
                    ),
                ],
                edges=[],
                settings=PipelineSettings(),
            )
        )
        doc = PipelineDocumentMapper.to_document(pipeline)
        assert doc["trigger_types"] == ["manual-trigger", "schedule-trigger"]
        assert doc["trigger_count"] == 2
        assert doc["node_count"] == 3

    def test_from_document_maps_all_fields(self):
        doc = {
            "pipeline_id": "pipe-002",
            "tenant_id": "t-xyz",
            "name": "Test",
            "description": "Desc",
            "status": "DRAFT",
            "active": False,
            "created_at": "2024-01-01",
            "updated_at": "2024-02-01",
            "created_by": "u-1",
            "team_id": "tm-1",
            "project_id": "pj-1",
            "owner_id": "o-1",
            "node_count": 5,
            "trigger_count": 2,
            "trigger_types": ["manual-trigger", "schedule-trigger"],
            "current_version": 7,
            "source_template_id": "st-1",
        }
        summary = PipelineDocumentMapper.from_document(doc)
        assert isinstance(summary, PipelineSummary)
        assert summary.pipeline_id == "pipe-002"
        assert summary.active is False
        assert summary.node_count == 5
        assert summary.trigger_types == ["manual-trigger", "schedule-trigger"]
        assert summary.current_version == 7

    def test_from_document_defaults_for_missing_keys(self):
        summary = PipelineDocumentMapper.from_document({})
        assert summary.pipeline_id == ""
        assert summary.name == ""
        assert summary.active is False
        assert summary.node_count == 0
        assert summary.current_version == 1
        # Every document indexed before `trigger_types` existed lacks the key.
        # Reading one must yield "no triggers known", not raise.
        assert summary.trigger_types == []


# ---------------------------------------------------------------------------
# ExecutionDocumentMapper tests
# ---------------------------------------------------------------------------


class TestExecutionDocumentMapper:
    # Write-side mapping (to_document) is gone with the legacy indexer:
    # state documents are produced by the Execution Stream Dispatcher
    # (domain/playback_state.build_state_document).

    def test_from_document_maps_all_fields(self):
        doc = {
            "execution_id": "exec-002",
            "tenant_id": "t-xyz",
            "pipeline_id": "pipe-002",
            "pipeline_name": "Other",
            "status": "failed",
            "start_time": 1700000000,
            "end_time": 1700000100,
            "duration_seconds": 100,
            "error_type": "States.TaskFailed",
            "trigger_source": "manual",
            "pipeline_version": 5,
            "environment_slug": "staging",
        }
        summary = ExecutionDocumentMapper.from_document(doc)
        assert isinstance(summary, ExecutionSummary)
        assert summary.execution_id == "exec-002"
        assert summary.status == "failed"
        assert summary.error_type == "States.TaskFailed"
        assert summary.pipeline_version == 5

    def test_from_document_defaults_for_missing_keys(self):
        summary = ExecutionDocumentMapper.from_document({})
        assert summary.execution_id == ""
        assert summary.start_time == 0
        assert summary.error_type is None
        # Pre-E-1 documents carry no cause vocabulary: the row says so explicitly
        # ("none") rather than leaving a graph to infer an edge from a missing field.
        assert summary.cause_resolution == "none"
        assert summary.cause_execution_id is None
        assert summary.trigger_depth is None

    def test_from_document_carries_the_cause_edge(self):
        """A list row is enough to draw the correlation graph without a per-row read."""
        doc = {
            "execution_id": "exec-child",
            "correlation_id": "corr-1",
            "correlation_quality": "event",
            "trigger_event_id": "evt-1",
            "trigger_detail_type": "RepresentationRegistered",
            "cause_node_run_id": "run-9",
            "cause_execution_id": "exec-parent",
            "cause_resolution": "resolved",
            "trigger_depth": "2",
            "root_execution_id": "exec-root",
            "parent_execution_id": None,
        }
        summary = ExecutionDocumentMapper.from_document(doc)
        assert summary.correlation_id == "corr-1"
        assert summary.correlation_quality == "event"
        assert summary.trigger_event_id == "evt-1"
        assert summary.trigger_detail_type == "RepresentationRegistered"
        assert summary.cause_node_run_id == "run-9"
        assert summary.cause_execution_id == "exec-parent"
        assert summary.cause_resolution == "resolved"
        assert summary.trigger_depth == 2
        assert summary.root_execution_id == "exec-root"


# ---------------------------------------------------------------------------
# PipelineSearchClient — construction
# ---------------------------------------------------------------------------


class TestPipelineSearchClientConstruction:
    def test_requires_tenant_id(self):
        with pytest.raises(ValueError, match="tenant_id is required"):
            PipelineSearchClient(tenant_id="", os_client=MagicMock())

    def test_accepts_valid_tenant_id(self):
        client = PipelineSearchClient(tenant_id="t-123", os_client=MagicMock())
        assert client._tenant_id == "t-123"


# ---------------------------------------------------------------------------
# PipelineSearchClient — search_pipelines
# ---------------------------------------------------------------------------


class TestSearchPipelines:
    def _make_client(self, search_return=None):
        mock_os = MagicMock()
        if search_return is not None:
            mock_os.search.return_value = search_return
        return PipelineSearchClient(tenant_id="t-abc", os_client=mock_os), mock_os

    def test_always_includes_tenant_filter(self):
        resp = _os_search_response([])
        client, mock_os = self._make_client(resp)
        client.search_pipelines()

        call_kwargs = mock_os.search.call_args
        body = call_kwargs.kwargs.get("body") or call_kwargs[1].get("body")
        must_clauses = body["query"]["bool"]["must"]
        # tenant_id is a plain `keyword` field in _PIPELINES_MAPPING, so the
        # mandatory tenant filter term-matches the bare field name (a
        # `.keyword` sub-field only exists on dynamically-mapped text fields
        # and matches nothing on the explicit mapping).
        tenant_terms = [c for c in must_clauses if "term" in c and "tenant_id" in c["term"]]
        assert len(tenant_terms) == 1
        assert tenant_terms[0]["term"]["tenant_id"] == "t-abc"

    def test_uses_correct_index(self):
        resp = _os_search_response([])
        client, mock_os = self._make_client(resp)
        client.search_pipelines()

        call_kwargs = mock_os.search.call_args
        assert call_kwargs.kwargs.get("index") or call_kwargs[1].get("index") == INDEX_PIPELINES

    def test_full_text_query(self):
        resp = _os_search_response([])
        client, mock_os = self._make_client(resp)
        client.search_pipelines(query="transcode")

        body = mock_os.search.call_args.kwargs.get("body") or mock_os.search.call_args[1].get(
            "body"
        )
        must = body["query"]["bool"]["must"]
        multi_match = [c for c in must if "multi_match" in c]
        assert len(multi_match) == 1
        assert multi_match[0]["multi_match"]["query"] == "transcode"

    def test_filters_applied(self):
        resp = _os_search_response([])
        client, mock_os = self._make_client(resp)
        filters = PipelineFilters(status="deployed", active=True, team_id="tm-1", project_id="pj-1")
        client.search_pipelines(filters=filters)

        body = mock_os.search.call_args.kwargs.get("body") or mock_os.search.call_args[1].get(
            "body"
        )
        must = body["query"]["bool"]["must"]
        # tenant + status + active + team_id + project_id = 5
        assert len(must) == 5

    def test_trigger_types_filter_uses_terms_so_selections_or(self):
        resp = _os_search_response([])
        client, mock_os = self._make_client(resp)
        client.search_pipelines(
            filters=PipelineFilters(trigger_types="schedule-trigger,manual-trigger")
        )

        body = mock_os.search.call_args.kwargs.get("body") or mock_os.search.call_args[1].get(
            "body"
        )
        must = body["query"]["bool"]["must"]
        terms = [c for c in must if "terms" in c]
        # `terms`, not `term`: the control in front of this is a multi-select, and a
        # single-value filter behind one drops every selection past the first.
        assert terms == [{"terms": {"trigger_types": ["schedule-trigger", "manual-trigger"]}}]

    def test_blank_trigger_types_is_no_filter(self):
        # A cleared control or a trailing comma must widen back to "all" rather than
        # matching nothing.
        for value in ("", "   ", ",", " , "):
            resp = _os_search_response([])
            client, mock_os = self._make_client(resp)
            client.search_pipelines(filters=PipelineFilters(trigger_types=value))

            body = mock_os.search.call_args.kwargs.get("body") or mock_os.search.call_args[1].get(
                "body"
            )
            must = body["query"]["bool"]["must"]
            assert not [c for c in must if "terms" in c], value

    def test_returns_mapped_summaries(self):
        hits = [
            {
                "pipeline_id": "p-1",
                "tenant_id": "t-abc",
                "name": "A",
                "description": "",
                "status": "deployed",
                "active": True,
            },
            {
                "pipeline_id": "p-2",
                "tenant_id": "t-abc",
                "name": "B",
                "description": "",
                "status": "DRAFT",
                "active": False,
            },
        ]
        resp = _os_search_response(hits, sort_values=[[100], [200]])
        client, _ = self._make_client(resp)
        # limit == hit count → the page is FULL, so a cursor is minted.
        items, cursor = client.search_pipelines(limit=2)

        assert len(items) == 2
        assert all(isinstance(i, PipelineSummary) for i in items)
        assert items[0].pipeline_id == "p-1"
        assert items[1].pipeline_id == "p-2"
        assert cursor is not None

    def test_short_page_returns_no_cursor(self):
        """A page shorter than the requested limit is the LAST page.

        Regression: any non-empty page minted a cursor, so the client was told
        another page existed even on the final one and always made one extra
        request that returned zero items (the grid's "Load more" did nothing).
        """
        hits = [
            {
                "pipeline_id": "p-1",
                "tenant_id": "t-abc",
                "name": "A",
                "description": "",
                "status": "deployed",
                "active": True,
            },
        ]
        resp = _os_search_response(hits, sort_values=[[100]])
        client, _ = self._make_client(resp)
        items, cursor = client.search_pipelines(limit=20)

        assert len(items) == 1
        assert cursor is None

    def test_empty_results_return_no_cursor(self):
        resp = _os_search_response([])
        client, _ = self._make_client(resp)
        items, cursor = client.search_pipelines()
        assert items == []
        assert cursor is None

    def test_cursor_pagination(self):
        resp = _os_search_response([])
        client, mock_os = self._make_client(resp)
        # A cursor carries one value per sort clause: the requested sort plus the
        # appended unique key.
        cursor_val = base64.b64encode(json.dumps([42, "p-9"]).encode()).decode()
        client.search_pipelines(cursor=cursor_val)

        body = mock_os.search.call_args.kwargs.get("body") or mock_os.search.call_args[1].get(
            "body"
        )
        assert body["search_after"] == [42, "p-9"]

    def test_cursor_from_a_different_sort_arity_is_discarded(self):
        """A stale cursor restarts the list instead of failing the search.

        ``search_after`` is positional against the sort clauses, so a cursor minted
        before the sort chain changed (e.g. across the deploy that appended the
        unique tiebreaker) would make OpenSearch reject the whole query. Dropping it
        degrades to a re-read of page one.
        """
        resp = _os_search_response([])
        client, mock_os = self._make_client(resp)
        stale = base64.b64encode(json.dumps([42]).encode()).decode()
        client.search_pipelines(cursor=stale)

        body = mock_os.search.call_args.kwargs.get("body") or mock_os.search.call_args[1].get(
            "body"
        )
        assert "search_after" not in body

    def test_unreadable_cursor_is_discarded(self):
        resp = _os_search_response([])
        client, mock_os = self._make_client(resp)
        client.search_pipelines(cursor="not-base64-at-all!!")

        body = mock_os.search.call_args.kwargs.get("body") or mock_os.search.call_args[1].get(
            "body"
        )
        assert "search_after" not in body

    def test_sort_configuration(self):
        resp = _os_search_response([])
        client, mock_os = self._make_client(resp)
        client.search_pipelines(sort_by="created_at", sort_order="asc")

        body = mock_os.search.call_args.kwargs.get("body") or mock_os.search.call_args[1].get(
            "body"
        )
        # ``unmapped_type`` is added by production so the sort succeeds on
        # an empty index (no dynamic mapping yet). ``date`` is the correct
        # sort hint for timestamp fields.
        assert body["sort"] == [
            {"created_at": {"order": "asc", "unmapped_type": "date"}},
            # Unique final clause — makes cursor pages deterministic when rows tie.
            {"pipeline_id": {"order": "desc", "unmapped_type": "keyword"}},
        ]

    def test_sorts_by_active(self):
        resp = _os_search_response([])
        client, mock_os = self._make_client(resp)
        client.search_pipelines(sort_by="active", sort_order="desc")

        body = mock_os.search.call_args.kwargs.get("body") or mock_os.search.call_args[1].get(
            "body"
        )
        assert body["sort"] == [
            {"active": {"order": "desc", "unmapped_type": "boolean"}},
            {"pipeline_id": {"order": "desc", "unmapped_type": "keyword"}},
        ]

    def test_sorting_by_trigger_types_pins_the_array_mode(self):
        resp = _os_search_response([])
        client, mock_os = self._make_client(resp)
        client.search_pipelines(sort_by="trigger_types", sort_order="asc")

        body = mock_os.search.call_args.kwargs.get("body") or mock_os.search.call_args[1].get(
            "body"
        )
        # `mode` is the part that matters: a document holds SEVERAL trigger types, and
        # without a mode OpenSearch sorts on the min ascending and the max descending —
        # so the two directions would group the list differently instead of reversing
        # it. Pinned to `min` in both.
        assert body["sort"] == [
            {"trigger_types": {"order": "asc", "unmapped_type": "keyword", "mode": "min"}},
            {"pipeline_id": {"order": "desc", "unmapped_type": "keyword"}},
        ]

    def test_single_valued_sorts_carry_no_mode(self):
        resp = _os_search_response([])
        client, mock_os = self._make_client(resp)
        client.search_pipelines(sort_by="name", sort_order="asc")

        body = mock_os.search.call_args.kwargs.get("body") or mock_os.search.call_args[1].get(
            "body"
        )
        assert "mode" not in body["sort"][0]["name.keyword"]

    def test_invalid_sort_field_falls_back(self):
        resp = _os_search_response([])
        client, mock_os = self._make_client(resp)
        client.search_pipelines(sort_by="invalid_field")

        body = mock_os.search.call_args.kwargs.get("body") or mock_os.search.call_args[1].get(
            "body"
        )
        assert body["sort"] == [
            {"updated_at": {"order": "desc", "unmapped_type": "date"}},
            {"pipeline_id": {"order": "desc", "unmapped_type": "keyword"}},
        ]

    def test_opensearch_error_raises_search_unavailable(self):
        client, mock_os = self._make_client()
        mock_os.search.side_effect = OpenSearchException("connection refused")

        with pytest.raises(SearchUnavailableError) as exc_info:
            client.search_pipelines()
        assert exc_info.value.response == SEARCH_UNAVAILABLE
        assert exc_info.value.response["retryable"] is True

    def test_name_sort_uses_keyword_subfield(self):
        resp = _os_search_response([])
        client, mock_os = self._make_client(resp)
        client.search_pipelines(sort_by="name")

        body = mock_os.search.call_args.kwargs.get("body") or mock_os.search.call_args[1].get(
            "body"
        )
        assert body["sort"] == [
            {"name.keyword": {"order": "desc", "unmapped_type": "keyword"}},
            {"pipeline_id": {"order": "desc", "unmapped_type": "keyword"}},
        ]

    def test_excludes_deleted_by_default(self):
        """Soft-deleted pipelines are hidden from default listings (recycle bin)."""
        resp = _os_search_response([])
        client, mock_os = self._make_client(resp)
        client.search_pipelines()

        body = mock_os.search.call_args.kwargs.get("body") or mock_os.search.call_args[1].get(
            "body"
        )
        must_not = body["query"]["bool"].get("must_not", [])
        deleted_terms = [
            c for c in must_not if "term" in c and c["term"].get("status") == "deleted"
        ]
        assert len(deleted_terms) == 1

    def test_excludes_empty_status_by_default(self):
        """Orphaned/malformed projections (empty status) are hidden from default listings."""
        resp = _os_search_response([])
        client, mock_os = self._make_client(resp)
        client.search_pipelines()

        body = mock_os.search.call_args.kwargs.get("body") or mock_os.search.call_args[1].get(
            "body"
        )
        must_not = body["query"]["bool"].get("must_not", [])
        empty_terms = [c for c in must_not if "term" in c and c["term"].get("status") == ""]
        assert len(empty_terms) == 1

    def test_include_deleted_skips_exclusion(self):
        """The admin recovery view passes include_deleted=True to surface them."""
        resp = _os_search_response([])
        client, mock_os = self._make_client(resp)
        client.search_pipelines(include_deleted=True)

        body = mock_os.search.call_args.kwargs.get("body") or mock_os.search.call_args[1].get(
            "body"
        )
        must_not = body["query"]["bool"].get("must_not", [])
        deleted_terms = [
            c for c in must_not if "term" in c and c["term"].get("status") == "deleted"
        ]
        assert deleted_terms == []


# ---------------------------------------------------------------------------
# PipelineSearchClient — search_executions
# ---------------------------------------------------------------------------


class TestSearchExecutions:
    def _make_client(self, search_return=None):
        mock_os = MagicMock()
        if search_return is not None:
            mock_os.search.return_value = search_return
        return PipelineSearchClient(tenant_id="t-abc", os_client=mock_os), mock_os

    def test_always_includes_tenant_filter(self):
        resp = _os_search_response([])
        client, mock_os = self._make_client(resp)
        client.search_executions()

        body = mock_os.search.call_args.kwargs.get("body") or mock_os.search.call_args[1].get(
            "body"
        )
        must = body["query"]["bool"]["must"]
        # Executions index types tenant_id as plain keyword (not text+.keyword).
        tenant_terms = [c for c in must if "term" in c and "tenant_id" in c["term"]]
        assert len(tenant_terms) == 1
        assert tenant_terms[0]["term"]["tenant_id"] == "t-abc"

    def test_uses_correct_index(self):
        resp = _os_search_response([])
        client, mock_os = self._make_client(resp)
        client.search_executions()

        call_kwargs = mock_os.search.call_args
        assert call_kwargs.kwargs.get("index") or call_kwargs[1].get("index") == STATE_READ_ALIAS

    def test_full_text_query(self):
        resp = _os_search_response([])
        client, mock_os = self._make_client(resp)
        client.search_executions(query="failed upload")

        body = mock_os.search.call_args.kwargs.get("body") or mock_os.search.call_args[1].get(
            "body"
        )
        must = body["query"]["bool"]["must"]
        text = [c for c in must if "should" in c.get("bool", {})]
        assert len(text) == 1
        assert text[0]["bool"]["minimum_should_match"] == 1
        multi_match = [c["multi_match"] for c in text[0]["bool"]["should"] if "multi_match" in c]
        assert len(multi_match) == 1
        assert multi_match[0]["query"] == "failed upload"
        # The file name is searched as text alongside the pipeline and the error.
        assert "subject_name^2" in multi_match[0]["fields"]

    def test_full_text_query_finds_part_of_a_file_name(self):
        """``hap`` must find ``hap.mov``: the analyzer keeps a file name as one token,
        so only a substring match on the stored name can."""
        resp = _os_search_response([{"execution_id": "e-1", "subject_name": "hap.mov"}])
        client, mock_os = self._make_client(resp)
        items, _ = client.search_executions(query="  Hap*?\\ ")

        body = mock_os.search.call_args.kwargs.get("body") or mock_os.search.call_args[1].get(
            "body"
        )
        (text,) = [c for c in body["query"]["bool"]["must"] if "should" in c.get("bool", {})]
        (wildcard,) = [c["wildcard"] for c in text["bool"]["should"] if "wildcard" in c]
        # Trimmed, and the query's own operators made literal: a typed `*` must not
        # turn the search into "everything".
        assert wildcard == {
            "subject_name.keyword": {"value": "*Hap\\*\\?\\\\*", "case_insensitive": True}
        }
        assert items[0].subject_name == "hap.mov"

    def test_a_row_carries_why_it_failed(self):
        """The list shows a failed run's reason without a per-row read."""
        resp = _os_search_response(
            [{"execution_id": "e-1", "status": "failed", "error_message": "Node 'x' failed."}]
        )
        client, _ = self._make_client(resp)
        items, _ = client.search_executions()
        assert items[0].error_message == "Node 'x' failed."

    def test_filters_applied(self):
        resp = _os_search_response([])
        client, mock_os = self._make_client(resp)
        filters = ExecutionFilters(
            status=["failed"],
            pipeline_id="pipe-001",
            start_time_from=1700000000,
            start_time_to=1700100000,
        )
        client.search_executions(filters=filters)

        body = mock_os.search.call_args.kwargs.get("body") or mock_os.search.call_args[1].get(
            "body"
        )
        must = body["query"]["bool"]["must"]
        # tenant + status + pipeline_id + range = 4
        assert len(must) == 4

    def test_multi_status_filter_uses_terms(self):
        """Every selected status matches — the filter is multi-value.

        The Hub and the dashboard widget both expose a multi-select status
        filter; a `term` clause would match only the first selection.
        """
        resp = _os_search_response([])
        client, mock_os = self._make_client(resp)
        client.search_executions(filters=ExecutionFilters(status=["failed", "timed_out"]))

        body = mock_os.search.call_args.kwargs.get("body") or mock_os.search.call_args[1].get(
            "body"
        )
        must = body["query"]["bool"]["must"]
        assert {"terms": {"status": ["failed", "timed_out"]}} in must

    def test_empty_status_list_is_no_filter(self):
        """A cleared multi-select must not narrow the query to nothing."""
        resp = _os_search_response([])
        client, mock_os = self._make_client(resp)
        client.search_executions(filters=ExecutionFilters(status=[]))

        body = mock_os.search.call_args.kwargs.get("body") or mock_os.search.call_args[1].get(
            "body"
        )
        must = body["query"]["bool"]["must"]
        assert not any("status" in clause.get("terms", {}) for clause in must)

    @pytest.mark.parametrize(
        ("field", "doc_field"),
        [("trigger_source", "trigger_source"), ("environment_slug", "environment_slug")],
    )
    def test_the_fr22_facets_use_terms_too(self, field, doc_field):
        """``trigger_source`` and ``environment_slug`` are multi-value like ``status``.

        As single ``term`` clauses these were the same latent defect: "the scheduled
        AND the manual runs" and "these two environments" are the asks the facets
        exist for, and a comma-separated value arrived as ONE term matching no run —
        so the page came back empty and read as "there are none".
        """
        resp = _os_search_response([])
        client, mock_os = self._make_client(resp)
        client.search_executions(filters=ExecutionFilters(**{field: ["a", "b"]}))

        body = mock_os.search.call_args.kwargs.get("body") or mock_os.search.call_args[1].get(
            "body"
        )
        must = body["query"]["bool"]["must"]
        assert {"terms": {doc_field: ["a", "b"]}} in must
        # And no leftover single-value clause for the same field, which would AND
        # against the terms clause and match nothing.
        assert not any(doc_field in clause.get("term", {}) for clause in must)

    @pytest.mark.parametrize("field", ["trigger_source", "environment_slug"])
    def test_an_empty_facet_list_is_no_filter(self, field):
        """`{"terms": {...: []}}` matches NO documents, so a cleared facet must
        emit nothing rather than an empty terms clause."""
        resp = _os_search_response([])
        client, mock_os = self._make_client(resp)
        client.search_executions(filters=ExecutionFilters(**{field: []}))

        body = mock_os.search.call_args.kwargs.get("body") or mock_os.search.call_args[1].get(
            "body"
        )
        must = body["query"]["bool"]["must"]
        assert not any(field in clause.get("terms", {}) for clause in must)

    def test_pipeline_id_uses_terms_so_several_pipelines_can_be_compared(self):
        """Widened with the Hub's pipeline multi-select.

        It was a single ``term`` on the argument that its only caller was the
        "executions of THIS pipeline" lens, and that a mixed-pipeline list would not
        say which pipeline each row belonged to. The second half stopped being true
        when the Hub list gained a Pipeline column, and "compare these two pipelines'
        runs" is the question the filter exists to answer.
        """
        resp = _os_search_response([])
        client, mock_os = self._make_client(resp)
        client.search_executions(filters=ExecutionFilters(pipeline_id=["pipe-1", "pipe-2"]))

        body = mock_os.search.call_args.kwargs.get("body") or mock_os.search.call_args[1].get(
            "body"
        )
        must = body["query"]["bool"]["must"]
        assert {"terms": {"pipeline_id": ["pipe-1", "pipe-2"]}} in must
        # No leftover single-value clause, which would AND against the terms clause
        # and match nothing.
        assert not any("pipeline_id" in clause.get("term", {}) for clause in must)

    def test_one_pipeline_id_still_narrows_to_that_pipeline(self):
        """A one-element ``terms`` is identical in meaning to the old ``term``.

        This is the row that says the widening is invisible to the single-pipeline
        lenses (the canvas Runs dock, the per-pipeline views) rather than something
        they have to be migrated for.
        """
        resp = _os_search_response([])
        client, mock_os = self._make_client(resp)
        client.search_executions(filters=ExecutionFilters(pipeline_id=["pipe-1"]))

        body = mock_os.search.call_args.kwargs.get("body") or mock_os.search.call_args[1].get(
            "body"
        )
        assert {"terms": {"pipeline_id": ["pipe-1"]}} in body["query"]["bool"]["must"]

    def test_a_bare_pipeline_id_string_is_not_shredded_into_characters(self):
        """``pipeline_id`` took a bare ``str`` for its whole life before it was widened.

        A ``str`` is iterable, so without the ``__post_init__`` guard this would emit
        ``{"terms": {"pipeline_id": ["p", "i", "p", "e", ...]}}`` — a query matching
        nothing, which reads as "this pipeline has never run" rather than as the type
        error it is. That failure mode is silent, which is why it is guarded rather
        than left to the annotation.
        """
        resp = _os_search_response([])
        client, mock_os = self._make_client(resp)
        client.search_executions(filters=ExecutionFilters(pipeline_id="pipe-1"))

        body = mock_os.search.call_args.kwargs.get("body") or mock_os.search.call_args[1].get(
            "body"
        )
        assert {"terms": {"pipeline_id": ["pipe-1"]}} in body["query"]["bool"]["must"]

    def test_fan_out_group_id_is_a_single_term_clause(self):
        """One Publish Event per Item step's announcement: the runs it started."""
        resp = _os_search_response([{"execution_id": "e-1", "fan_out_group_id": "fo_abc"}])
        client, mock_os = self._make_client(resp)
        items, _ = client.search_executions(filters=ExecutionFilters(fan_out_group_id="fo_abc"))

        body = mock_os.search.call_args.kwargs.get("body") or mock_os.search.call_args[1].get(
            "body"
        )
        assert {"term": {"fan_out_group_id": "fo_abc"}} in body["query"]["bool"]["must"]
        assert items[0].fan_out_group_id == "fo_abc"

    def test_run_group_id_stays_a_single_term_clause(self):
        """Deliberately NOT widened — pinned so it does not look forgotten.

        A bin launch's group is ONE group by construction, so there is no multi-select
        in front of it to drop selections from.
        """
        resp = _os_search_response([])
        client, mock_os = self._make_client(resp)
        client.search_executions(filters=ExecutionFilters(run_group_id="grp-1"))

        body = mock_os.search.call_args.kwargs.get("body") or mock_os.search.call_args[1].get(
            "body"
        )
        assert {"term": {"run_group_id": "grp-1"}} in body["query"]["bool"]["must"]

    @pytest.mark.parametrize(
        ("field", "value"),
        [
            ("correlation_id", "corr-1"),
            ("cause_execution_id", "exec-parent"),
            ("root_execution_id", "exec-root"),
        ],
    )
    def test_correlation_view_filters_are_single_term_clauses(self, field, value):
        """E-2: one story, one parent, one root — each is one id by construction."""
        resp = _os_search_response([])
        client, mock_os = self._make_client(resp)
        client.search_executions(filters=ExecutionFilters(**{field: value}))

        body = mock_os.search.call_args.kwargs.get("body") or mock_os.search.call_args[1].get(
            "body"
        )
        assert {"term": {field: value}} in body["query"]["bool"]["must"]

    def test_correlation_view_filters_are_absent_when_unset(self):
        """Not narrowing must not narrow — no stray ``term`` on a None value."""
        resp = _os_search_response([])
        client, mock_os = self._make_client(resp)
        client.search_executions(filters=ExecutionFilters())

        body = mock_os.search.call_args.kwargs.get("body") or mock_os.search.call_args[1].get(
            "body"
        )
        keys = {next(iter(c["term"])) for c in body["query"]["bool"]["must"] if "term" in c}
        assert not keys & {"correlation_id", "cause_execution_id", "root_execution_id"}

    def test_time_range_filter(self):
        resp = _os_search_response([])
        client, mock_os = self._make_client(resp)
        filters = ExecutionFilters(start_time_from=100, start_time_to=200)
        client.search_executions(filters=filters)

        body = mock_os.search.call_args.kwargs.get("body") or mock_os.search.call_args[1].get(
            "body"
        )
        must = body["query"]["bool"]["must"]
        range_clauses = [c for c in must if "range" in c]
        assert len(range_clauses) == 1
        assert range_clauses[0]["range"]["start_time"]["gte"] == 100
        assert range_clauses[0]["range"]["start_time"]["lte"] == 200

    def test_returns_mapped_summaries(self):
        hits = [
            {
                "execution_id": "e-1",
                "tenant_id": "t-abc",
                "pipeline_id": "p-1",
                "pipeline_name": "A",
                "status": "succeeded",
                "start_time": 100,
            },
        ]
        resp = _os_search_response(hits, sort_values=[[100]])
        client, _ = self._make_client(resp)
        # limit == hit count → the page is FULL, so a cursor is minted.
        items, cursor = client.search_executions(limit=1)

        assert len(items) == 1
        assert isinstance(items[0], ExecutionSummary)
        assert items[0].execution_id == "e-1"
        assert cursor is not None

    def test_short_page_returns_no_cursor(self):
        """The final (short) executions page must not advertise another page."""
        hits = [
            {
                "execution_id": "e-1",
                "tenant_id": "t-abc",
                "pipeline_id": "p-1",
                "pipeline_name": "A",
                "status": "succeeded",
                "start_time": 100,
            },
        ]
        resp = _os_search_response(hits, sort_values=[[100]])
        client, _ = self._make_client(resp)
        items, cursor = client.search_executions(limit=50)

        assert len(items) == 1
        assert cursor is None

    def test_empty_results_return_no_cursor(self):
        resp = _os_search_response([])
        client, _ = self._make_client(resp)
        items, cursor = client.search_executions()
        assert items == []
        assert cursor is None

    def test_opensearch_error_raises_search_unavailable(self):
        client, mock_os = self._make_client()
        mock_os.search.side_effect = OpenSearchException("timeout")

        with pytest.raises(SearchUnavailableError) as exc_info:
            client.search_executions()
        assert exc_info.value.response["retryable"] is True

    def test_default_sort_is_start_time_desc(self):
        resp = _os_search_response([])
        client, mock_os = self._make_client(resp)
        client.search_executions()

        body = mock_os.search.call_args.kwargs.get("body") or mock_os.search.call_args[1].get(
            "body"
        )
        assert body["sort"] == [
            {"start_time": {"order": "desc", "unmapped_type": "date"}},
            {"execution_id": {"order": "desc", "unmapped_type": "keyword"}},
        ]

    def test_invalid_sort_field_falls_back(self):
        resp = _os_search_response([])
        client, mock_os = self._make_client(resp)
        client.search_executions(sort_by="bogus")

        body = mock_os.search.call_args.kwargs.get("body") or mock_os.search.call_args[1].get(
            "body"
        )
        assert body["sort"] == [
            {"start_time": {"order": "desc", "unmapped_type": "date"}},
            {"execution_id": {"order": "desc", "unmapped_type": "keyword"}},
        ]

    def test_end_time_is_sortable_with_empties_last(self):
        """``end_time`` was in the allowlist but unreachable from the UI.

        Sortability used to be declared twice — an allowlist here and a lookup map in
        the frontend — and the two had drifted. ``missing: _last`` matters because a
        running execution has no ``end_time``: without it an ascending sort leads with
        every in-flight run, which reads as "these ended first".
        """
        resp = _os_search_response([])
        client, mock_os = self._make_client(resp)
        client.search_executions(sort_by="end_time", sort_order="asc", sort_nulls="last")

        body = mock_os.search.call_args.kwargs.get("body") or mock_os.search.call_args[1].get(
            "body"
        )
        assert body["sort"] == [
            {"end_time": {"order": "asc", "unmapped_type": "date", "missing": "_last"}},
            {"execution_id": {"order": "desc", "unmapped_type": "keyword"}},
        ]

    def test_duration_sort_uses_the_long_mapping_type(self):
        resp = _os_search_response([])
        client, mock_os = self._make_client(resp)
        client.search_executions(sort_by="duration_seconds", sort_nulls="last")

        body = mock_os.search.call_args.kwargs.get("body") or mock_os.search.call_args[1].get(
            "body"
        )
        assert body["sort"][0] == {
            "duration_seconds": {"order": "desc", "unmapped_type": "long", "missing": "_last"}
        }

    def test_secondary_sort_orders_ties_before_the_unique_key(self):
        """Low-cardinality primary -> readable tiebreak, then the unique key."""
        resp = _os_search_response([])
        client, mock_os = self._make_client(resp)
        client.search_executions(
            sort_by="status",
            sort_order="asc",
            secondary_sort_by="start_time",
            secondary_sort_order="desc",
        )

        body = mock_os.search.call_args.kwargs.get("body") or mock_os.search.call_args[1].get(
            "body"
        )
        assert body["sort"] == [
            {"status": {"order": "asc", "unmapped_type": "keyword"}},
            {"start_time": {"order": "desc", "unmapped_type": "date"}},
            {"execution_id": {"order": "desc", "unmapped_type": "keyword"}},
        ]

    def test_secondary_sort_is_not_emitted_twice_when_it_is_the_primary(self):
        resp = _os_search_response([])
        client, mock_os = self._make_client(resp)
        client.search_executions(sort_by="start_time", secondary_sort_by="start_time")

        body = mock_os.search.call_args.kwargs.get("body") or mock_os.search.call_args[1].get(
            "body"
        )
        assert body["sort"] == [
            {"start_time": {"order": "desc", "unmapped_type": "date"}},
            {"execution_id": {"order": "desc", "unmapped_type": "keyword"}},
        ]

    def test_invalid_secondary_sort_and_nulls_are_dropped(self):
        """Unknown values degrade to the default order rather than failing the page."""
        resp = _os_search_response([])
        client, mock_os = self._make_client(resp)
        client.search_executions(
            sort_by="status", sort_nulls="sideways", secondary_sort_by="nonexistent_field"
        )

        body = mock_os.search.call_args.kwargs.get("body") or mock_os.search.call_args[1].get(
            "body"
        )
        assert body["sort"] == [
            {"status": {"order": "desc", "unmapped_type": "keyword"}},
            {"execution_id": {"order": "desc", "unmapped_type": "keyword"}},
        ]
        assert "missing" not in body["sort"][0]["status"]

    def test_unique_key_is_never_duplicated_when_sorting_by_it(self):
        resp = _os_search_response([])
        client, mock_os = self._make_client(resp)
        # execution_id is deliberately NOT in the caller-facing allowlist, so asking
        # for it falls back — the point is that the chain still holds exactly one
        # clause for it.
        client.search_executions(sort_by="execution_id")

        body = mock_os.search.call_args.kwargs.get("body") or mock_os.search.call_args[1].get(
            "body"
        )
        fields = [next(iter(clause)) for clause in body["sort"]]
        assert fields.count("execution_id") == 1

    def test_tied_rows_paginate_without_duplicates_or_gaps(self):
        """The reason the unique clause exists, exercised end to end.

        Every row here shares the same ``status`` AND the same ``start_time`` — the
        realistic case, since runs fanned out from one trigger start together. With a
        single-clause sort their order between requests was undefined, so a row on a
        page boundary could come back twice or not at all. The unique final clause
        gives each row a distinct cursor position.
        """
        page_size = 2
        tied = {"status": "succeeded", "start_time": "2026-06-14T10:00:00Z"}

        def hit(exec_id: str) -> dict:
            return {
                "_source": {
                    "execution_id": exec_id,
                    "pipeline_id": "p1",
                    "pipeline_name": "Ingest",
                    **tied,
                },
                # OpenSearch echoes one sort value per clause, in order.
                "sort": [tied["status"], tied["start_time"], exec_id],
            }

        pages = [
            {"hits": {"hits": [hit("e-5"), hit("e-4")]}},
            {"hits": {"hits": [hit("e-3"), hit("e-2")]}},
            {"hits": {"hits": [hit("e-1")]}},  # short page -> end of list
        ]
        client, mock_os = self._make_client()
        mock_os.search.side_effect = pages

        seen: list[str] = []
        cursor = None
        for _ in range(len(pages)):
            items, cursor = client.search_executions(
                sort_by="status",
                secondary_sort_by="start_time",
                cursor=cursor,
                limit=page_size,
            )
            seen.extend(i.execution_id for i in items)
            if cursor is None:
                break

        assert seen == ["e-5", "e-4", "e-3", "e-2", "e-1"]
        assert len(seen) == len(set(seen)), "a tied row was returned on two pages"
        assert cursor is None, "pagination should end on the short page"

        # Each follow-up request resumed from the previous page's last row, including
        # its unique component — that is what makes the walk above deterministic.
        second_call_body = mock_os.search.call_args_list[1].kwargs["body"]
        assert second_call_body["search_after"] == ["succeeded", tied["start_time"], "e-4"]


# ---------------------------------------------------------------------------
# SEARCH_UNAVAILABLE structured error
# ---------------------------------------------------------------------------


class TestSearchUnavailableError:
    def test_structured_error_fields(self):
        assert SEARCH_UNAVAILABLE["error"] == "SEARCH_UNAVAILABLE"
        assert SEARCH_UNAVAILABLE["retryable"] is True
        assert "message" in SEARCH_UNAVAILABLE

    def test_exception_carries_response(self):
        err = SearchUnavailableError()
        assert err.response == SEARCH_UNAVAILABLE
        assert str(err) == SEARCH_UNAVAILABLE["message"]


# ---------------------------------------------------------------------------
# Mandatory asset-ownership predicate (central filter) + is_test
# ---------------------------------------------------------------------------


class TestExecutionAssetLensFilter:
    def _client(self):
        mock_os = MagicMock()
        mock_os.search.return_value = _os_search_response([])
        return PipelineSearchClient(tenant_id="t-abc", os_client=mock_os), mock_os

    def _body(self, mock_os):
        call = mock_os.search.call_args
        return call.kwargs.get("body") or call[1].get("body")

    def test_asset_lens_applies_mandatory_involved_assets_filter(self):
        client, mock_os = self._client()
        client.search_executions(asset_lens_ids={"a1", "a2"})

        must = self._body(mock_os)["query"]["bool"]["must"]
        terms = [c for c in must if "terms" in c and "involved_assets" in c["terms"]]
        assert len(terms) == 1
        assert terms[0]["terms"]["involved_assets"] == ["a1", "a2"]  # sorted
        # tenant filter still present alongside it (bare keyword field)
        assert any("tenant_id" in c.get("term", {}) for c in must)

    def test_no_asset_lens_means_no_asset_filter(self):
        client, mock_os = self._client()
        client.search_executions()  # full-lens / operator path
        must = self._body(mock_os)["query"]["bool"]["must"]
        assert not any("terms" in c and "involved_assets" in c.get("terms", {}) for c in must)

    def test_is_test_excluded_by_default(self):
        client, mock_os = self._client()
        client.search_executions()
        bool_q = self._body(mock_os)["query"]["bool"]
        assert {"term": {"is_test": True}} in bool_q.get("must_not", [])

    def test_is_test_included_when_opted_in(self):
        client, mock_os = self._client()
        client.search_executions(include_test=True)
        bool_q = self._body(mock_os)["query"]["bool"]
        assert {"term": {"is_test": True}} not in bool_q.get("must_not", [])

    def test_asset_filter_survives_alongside_other_filters(self):
        from infra.search_client import ExecutionFilters

        client, mock_os = self._client()
        client.search_executions(filters=ExecutionFilters(status=["failed"]), asset_lens_ids={"a1"})
        must = self._body(mock_os)["query"]["bool"]["must"]
        # Both the status filter AND the mandatory asset predicate are present —
        # the asset predicate can't be widened away by other filters.
        assert any("involved_assets" in c.get("terms", {}) for c in must)
        assert any("status" in c.get("terms", {}) for c in must)


# ---------------------------------------------------------------------------
# ensure_index_mappings — schema convergence (templates + create + put_mapping)
# ---------------------------------------------------------------------------


class TestEnsureIndexMappings:
    """The three defence layers against dynamic-mapping poisoning.

    A July 2026 environment rebuild left both pipeline indexes dynamically
    mapped (bare-index creation at deploy + silent failure here), which made
    every bare-field term filter match nothing. These tests pin the healing
    behavior: templates for any creation path, create-if-missing, put_mapping
    convergence for existing indexes, and LOUD (error-level) failure logging.
    """

    def _import(self):
        from infra.search_client import ensure_index_mappings

        return ensure_index_mappings

    def test_puts_index_template_for_pipelines_index(self):
        """Playback: only the pipelines index converges here — the state
        alias pair is provisioned + templated by the SearchPlatform
        provisioner, and the legacy executions index is deleted."""
        ensure_index_mappings = self._import()
        mock_os = MagicMock()
        mock_os.indices.exists.return_value = True

        ensure_index_mappings(mock_os)

        template_names = [
            c.kwargs["name"] for c in mock_os.indices.put_index_template.call_args_list
        ]
        assert template_names == [f"{INDEX_PIPELINES}-template"]
        for call in mock_os.indices.put_index_template.call_args_list:
            body = call.kwargs["body"]
            assert body["template"]["mappings"]["properties"]
            assert body["priority"] == 100

    def test_creates_missing_indexes_with_explicit_mapping(self):
        ensure_index_mappings = self._import()
        mock_os = MagicMock()
        mock_os.indices.exists.return_value = False

        ensure_index_mappings(mock_os)

        created = {
            c.kwargs["index"]: c.kwargs["body"] for c in mock_os.indices.create.call_args_list
        }
        assert set(created) == {INDEX_PIPELINES}
        # Explicit keyword mapping present — the property that was lost when
        # the index was auto-created by a plain document write.
        assert created[INDEX_PIPELINES]["mappings"]["properties"]["pipeline_id"] == {
            "type": "keyword"
        }
        mock_os.indices.put_mapping.assert_not_called()

    def test_converges_existing_indexes_via_put_mapping(self):
        """A bare (provisioner-created, mapping-less) index gets the schema
        added in place BEFORE any document write can dynamic-map it."""
        ensure_index_mappings = self._import()
        mock_os = MagicMock()
        mock_os.indices.exists.return_value = True

        ensure_index_mappings(mock_os)

        mock_os.indices.create.assert_not_called()
        converged = {c.kwargs["index"] for c in mock_os.indices.put_mapping.call_args_list}
        assert converged == {INDEX_PIPELINES}
        for call in mock_os.indices.put_mapping.call_args_list:
            assert "properties" in call.kwargs["body"]

    def test_template_failure_is_loud_but_not_fatal(self):
        """FGAC may deny template PUTs until the CDK role update deploys —
        convergence must continue and the failure must be ERROR-visible."""
        from unittest.mock import patch as mock_patch

        ensure_index_mappings = self._import()
        mock_os = MagicMock()
        mock_os.indices.put_index_template.side_effect = OpenSearchException("403 forbidden")
        mock_os.indices.exists.return_value = False

        with mock_patch("infra.search_client.logger") as mock_logger:
            ensure_index_mappings(mock_os)

        # The pipelines index is still created despite template failures.
        assert mock_os.indices.create.call_count == 1
        # And the failure was surfaced at exception (ERROR) level, not DEBUG —
        # the silent-DEBUG swallow is how the July 2026 drift went unnoticed.
        assert mock_logger.exception.call_count == 1
        assert "index template" in mock_logger.exception.call_args_list[0].args[0].lower()

    def test_mapping_conflict_is_loud_but_not_fatal(self):
        """put_mapping on a drifted (dynamic-mapped) index conflicts — the
        indexer must keep draining its stream, but the drift must be
        ERROR-visible with the reindex runbook."""
        from unittest.mock import patch as mock_patch

        ensure_index_mappings = self._import()
        mock_os = MagicMock()
        mock_os.indices.exists.return_value = True
        mock_os.indices.put_mapping.side_effect = OpenSearchException(
            "mapper [tenant_id] cannot be changed from type [text] to [keyword]"
        )

        with mock_patch("infra.search_client.logger") as mock_logger:
            ensure_index_mappings(mock_os)  # must not raise

        assert mock_logger.exception.call_count == 1
        assert "reindex" in mock_logger.exception.call_args_list[0].args[0]

    def test_concurrent_creation_race_is_quiet(self):
        """resource_already_exists is the benign race — no error noise."""
        from unittest.mock import patch as mock_patch

        ensure_index_mappings = self._import()
        mock_os = MagicMock()
        mock_os.indices.exists.return_value = False
        exc = OpenSearchException("boom")
        exc.error = "resource_already_exists_exception"
        mock_os.indices.create.side_effect = exc

        with mock_patch("infra.search_client.logger") as mock_logger:
            ensure_index_mappings(mock_os)

        mock_logger.exception.assert_not_called()
        assert mock_logger.debug.call_count == 1


# ---------------------------------------------------------------------------
# PipelineSearchClient — facet_executions
# ---------------------------------------------------------------------------


def _os_facet_response(axes: dict[str, dict]) -> dict:
    """Build a mock aggregation response in the ``axis`` -> ``values`` shape.

    ``axes`` maps an axis name to ``{"buckets": [...], "sum_other_doc_count": n}``,
    i.e. the ``values`` terms-aggregation body, so a test states only the buckets it
    cares about and the nesting stays in one place.
    """
    return {
        "hits": {"hits": [], "total": {"value": 0}},
        "aggregations": {axis: {"doc_count": 0, "values": values} for axis, values in axes.items()},
    }


def _bucket(key: str, count: int, label: str | None = None) -> dict:
    bucket: dict = {"key": key, "doc_count": count}
    if label is not None:
        bucket["label"] = {"buckets": [{"key": label, "doc_count": count}]}
    return bucket


class TestFacetExecutions:
    """The filter-option enumeration behind the Executions Hub's controls.

    The load-bearing property throughout is that the options describe the SAME rows
    the list would return: same tenant, same lens, same test-run exclusion, same other
    filters. An option that yields an empty page is worse than no option at all,
    because the user reads it as "this pipeline has no runs".
    """

    def _make_client(self, search_return=None):
        mock_os = MagicMock()
        mock_os.search.return_value = search_return if search_return is not None else {}
        return PipelineSearchClient(tenant_id="t-abc", os_client=mock_os), mock_os

    @staticmethod
    def _body(mock_os) -> dict:
        return mock_os.search.call_args.kwargs.get("body") or mock_os.search.call_args[1].get(
            "body"
        )

    @staticmethod
    def _scope_filter(body: dict, axis: str) -> list[dict]:
        return body["aggs"][axis]["filter"]["bool"]["filter"]

    @staticmethod
    def _values_agg(body: dict, axis: str) -> dict:
        return body["aggs"][axis]["aggs"]["values"]

    # --- request shape ----------------------------------------------------

    def test_uses_the_state_read_alias(self):
        client, mock_os = self._make_client(_os_facet_response({}))
        client.facet_executions()

        call = mock_os.search.call_args
        assert (call.kwargs.get("index") or call[1].get("index")) == STATE_READ_ALIAS

    def test_asks_for_no_documents(self):
        """Aggregation-only. Fetching rows here would double the cost of every
        filter-panel open for data nobody reads."""
        client, mock_os = self._make_client(_os_facet_response({}))
        client.facet_executions()

        assert self._body(mock_os)["size"] == 0

    def test_one_request_covers_every_axis(self):
        """A request per axis would be four round trips to open one panel."""
        client, mock_os = self._make_client(_os_facet_response({}))
        client.facet_executions()

        assert mock_os.search.call_count == 1
        assert set(self._body(mock_os)["aggs"]) == {
            "status",
            "pipeline",
            "trigger_source",
            "environment",
        }

    def test_the_main_query_matches_everything(self):
        """The per-axis filters are the ONLY narrowing, and that depends on this.

        Each axis drops its own selection so a multi-select can show the siblings of a
        value already picked. That only works while the request itself selects nothing:
        give this query a real predicate and every axis silently narrows to it too, with
        no symptom other than options quietly going missing.

        (The templates facet code wraps each axis in a ``global`` aggregation for
        exactly this reason — its main query DOES narrow. Here the query matches
        everything, so ``global`` would buy a second collection tree and an extra
        response level for nothing.)
        """
        client, mock_os = self._make_client(_os_facet_response({}))
        client.facet_executions()

        body = self._body(mock_os)
        assert body["query"] == {"match_all": {}}
        # And no axis re-escapes the query, which would be the redundant shape.
        for axis, agg in body["aggs"].items():
            assert "global" not in agg, axis
            assert "filter" in agg, axis

    # --- the predicates that must match the list --------------------------

    def test_every_axis_scope_carries_the_tenant_filter(self):
        """`global` escapes the main query, so tenancy must be re-applied per axis.

        Omitting it would count another tenant's runs — a disclosure bug, not a
        cosmetic one, since a bucket key IS the pipeline id.
        """
        client, mock_os = self._make_client(_os_facet_response({}))
        client.facet_executions()

        body = self._body(mock_os)
        for axis in body["aggs"]:
            assert {"term": {"tenant_id": "t-abc"}} in self._scope_filter(body, axis), axis

    def test_every_axis_scope_excludes_test_runs_by_default(self):
        """A facet counting runs the list hides would advertise a pipeline and then
        show an empty page."""
        client, mock_os = self._make_client(_os_facet_response({}))
        client.facet_executions()

        body = self._body(mock_os)
        for axis in body["aggs"]:
            must_not = body["aggs"][axis]["filter"]["bool"]["must_not"]
            assert {"term": {"is_test": True}} in must_not, axis

    def test_include_test_drops_the_exclusion(self):
        client, mock_os = self._make_client(_os_facet_response({}))
        client.facet_executions(include_test=True)

        body = self._body(mock_os)
        for axis in body["aggs"]:
            assert "must_not" not in body["aggs"][axis]["filter"]["bool"], axis

    def test_the_asset_lens_predicate_applies_to_every_axis(self):
        """An option list is a read: leaking a value discloses that a pipeline exists
        just as surely as returning its rows would."""
        client, mock_os = self._make_client(_os_facet_response({}))
        client.facet_executions(asset_lens_ids={"asset-1"})

        body = self._body(mock_os)
        for axis in body["aggs"]:
            assert {"terms": {"involved_assets": ["asset-1"]}} in self._scope_filter(body, axis)

    def test_the_free_text_query_applies_to_every_axis(self):
        """Options that contradict the search box are options that yield no rows."""
        client, mock_os = self._make_client(_os_facet_response({}))
        client.facet_executions(query="broken")

        body = self._body(mock_os)
        for axis in body["aggs"]:
            assert any(
                "multi_match" in should
                for clause in self._scope_filter(body, axis)
                for should in clause.get("bool", {}).get("should", [])
            ), axis

    # --- the skip, which is the whole point -------------------------------

    def test_an_axis_does_not_narrow_by_its_own_selection(self):
        """Otherwise every unpicked sibling counts zero and reads as unavailable.

        This is what makes the pipeline control a working multi-select: having picked
        pipe-1, the user must still see pipe-2 as available to add.
        """
        client, mock_os = self._make_client(_os_facet_response({}))
        client.facet_executions(filters=ExecutionFilters(pipeline=["pipe-1"]))

        scope = self._scope_filter(self._body(mock_os), "pipeline")
        assert not any("pipeline_lineage_id" in clause.get("terms", {}) for clause in scope)

    def test_an_axis_still_narrows_by_every_other_selection(self):
        """Cross-axis narrowing is retained: with status=failed applied, the pipeline
        options are the pipelines that have FAILED runs, which is the question asked."""
        client, mock_os = self._make_client(_os_facet_response({}))
        client.facet_executions(filters=ExecutionFilters(pipeline=["pipe-1"], status=["failed"]))

        scope = self._scope_filter(self._body(mock_os), "pipeline")
        assert {"terms": {"status": ["failed"]}} in scope

    def test_each_axis_skips_only_itself(self):
        client, mock_os = self._make_client(_os_facet_response({}))
        client.facet_executions(
            filters=ExecutionFilters(
                status=["failed"],
                pipeline=["pipe-1"],
                trigger_source=["scheduled"],
                environment_slug=["prod"],
            )
        )

        body = self._body(mock_os)
        # Each axis's own document field must be absent from its own scope and present
        # in all three others.
        for axis, doc_field in [
            ("status", "status"),
            ("pipeline", "pipeline_lineage_id"),
            ("trigger_source", "trigger_source"),
            ("environment", "environment_slug"),
        ]:
            for other in body["aggs"]:
                present = any(
                    doc_field in clause.get("terms", {})
                    for clause in self._scope_filter(body, other)
                )
                assert present is (other != axis), f"{doc_field} in {other}"

    def test_the_date_range_narrows_every_axis_including_its_own(self):
        """The range is not a facet axis, so nothing skips it: "which pipelines ran in
        the last hour" is exactly what the options should answer."""
        client, mock_os = self._make_client(_os_facet_response({}))
        client.facet_executions(filters=ExecutionFilters(start_time_from=100, start_time_to=200))

        body = self._body(mock_os)
        for axis in body["aggs"]:
            assert {"range": {"start_time": {"gte": 100, "lte": 200}}} in self._scope_filter(
                body, axis
            )

    # --- the pipeline axis's label ----------------------------------------

    def test_the_pipeline_axis_buckets_on_the_lineage_and_labels_with_the_name(self):
        """Bucketing on the NAME would be wrong twice over: a name is not stable (a
        rename leaves older runs on the old name) and not unique (two pipelines may
        share one, and would merge into a single option)."""
        client, mock_os = self._make_client(_os_facet_response({}))
        client.facet_executions()

        values = self._values_agg(self._body(mock_os), "pipeline")
        assert values["terms"]["field"] == "pipeline_lineage_id"
        assert values["aggs"]["label"]["terms"]["field"] == "pipeline_name.keyword"

    def test_the_label_is_taken_from_the_most_recent_run(self):
        """After a rename the current name is the one a reader recognises, while the
        most COMMON name across history would be the old one for a long time."""
        client, mock_os = self._make_client(_os_facet_response({}))
        client.facet_executions()

        label = self._values_agg(self._body(mock_os), "pipeline")["aggs"]["label"]
        assert label["terms"]["size"] == 1
        assert label["terms"]["order"] == {"latest_run": "desc"}
        assert label["aggs"]["latest_run"] == {"max": {"field": "start_time"}}

    def test_only_the_pipeline_axis_carries_a_label(self):
        """A status or trigger source IS its own label; a redundant sub-aggregation
        would be paid for on every panel open."""
        client, mock_os = self._make_client(_os_facet_response({}))
        client.facet_executions()

        body = self._body(mock_os)
        for axis in ("status", "trigger_source", "environment"):
            assert "aggs" not in self._values_agg(body, axis), axis

    # --- reading the response ---------------------------------------------

    def test_returns_one_facet_per_axis_in_declaration_order(self):
        """Ordered server-side so the client renders the axes without its own sort."""
        client, _ = self._make_client(_os_facet_response({}))
        facets = client.facet_executions()

        assert [f.axis for f in facets] == [
            "status",
            "pipeline",
            "trigger_source",
            "environment",
        ]

    def test_maps_buckets_to_values_with_counts(self):
        resp = _os_facet_response(
            {"status": {"buckets": [_bucket("failed", 6), _bucket("succeeded", 41)]}}
        )
        client, _ = self._make_client(resp)
        facets = {f.axis: f for f in client.facet_executions()}

        assert [(v.value, v.count) for v in facets["status"].values] == [
            ("failed", 6),
            ("succeeded", 41),
        ]

    def test_maps_the_pipeline_label(self):
        resp = _os_facet_response(
            {"pipeline": {"buckets": [_bucket("pipe-1", 3, label="Ingest video")]}}
        )
        client, _ = self._make_client(resp)
        facets = {f.axis: f for f in client.facet_executions()}

        value = facets["pipeline"].values[0]
        assert (value.value, value.label, value.count) == ("pipe-1", "Ingest video", 3)

    def test_a_value_with_no_label_sub_aggregation_reports_none(self):
        """``None``, not the key and not an empty string: the caller must be able to
        tell "no separate label" (show the value) from "the label is blank" (which
        would render an unclickable-looking blank row)."""
        resp = _os_facet_response({"trigger_source": {"buckets": [_bucket("scheduled", 2)]}})
        client, _ = self._make_client(resp)
        facets = {f.axis: f for f in client.facet_executions()}

        assert facets["trigger_source"].values[0].label is None

    def test_empty_keys_are_not_offered_as_options(self):
        """Selecting one would filter to "runs whose environment is the empty string"."""
        resp = _os_facet_response(
            {"environment": {"buckets": [_bucket("", 5), _bucket("prod", 2)]}}
        )
        client, _ = self._make_client(resp)
        facets = {f.axis: f for f in client.facet_executions()}

        assert [v.value for v in facets["environment"].values] == ["prod"]

    def test_truncation_is_reported_from_sum_other_doc_count(self):
        """OpenSearch says exactly how many documents fell into buckets it did not
        return, so truncation is a fact rather than the guess `len(buckets) == size`
        would be."""
        resp = _os_facet_response(
            {"pipeline": {"buckets": [_bucket("pipe-1", 1)], "sum_other_doc_count": 12}}
        )
        client, _ = self._make_client(resp)
        facets = {f.axis: f for f in client.facet_executions()}

        assert facets["pipeline"].truncated is True

    def test_a_complete_axis_is_not_marked_truncated(self):
        resp = _os_facet_response(
            {"pipeline": {"buckets": [_bucket("pipe-1", 1)], "sum_other_doc_count": 0}}
        )
        client, _ = self._make_client(resp)
        facets = {f.axis: f for f in client.facet_executions()}

        assert facets["pipeline"].truncated is False

    def test_a_missing_axis_degrades_to_no_options(self):
        """An alias pointing at an index projected before an axis existed must yield
        "nothing to pick" rather than take the whole filter panel down."""
        client, _ = self._make_client({"hits": {"hits": []}})
        facets = {f.axis: f for f in client.facet_executions()}

        assert facets["pipeline"].values == []
        assert facets["pipeline"].truncated is False

    def test_bucket_size_is_capped(self):
        """ "Tens of pipelines" is the expected scale; the cap is headroom, and when it
        IS reached `truncated` says so rather than passing a partial list off as
        complete."""
        client, mock_os = self._make_client(_os_facet_response({}))
        client.facet_executions()

        values = self._values_agg(self._body(mock_os), "pipeline")
        assert values["terms"]["size"] == 200

    def test_opensearch_error_raises_search_unavailable(self):
        """So the caller can degrade to "no options" — the filters are an aid, not the
        page's content."""
        mock_os = MagicMock()
        mock_os.search.side_effect = OpenSearchException("down")
        client = PipelineSearchClient(tenant_id="t-abc", os_client=mock_os)

        with pytest.raises(SearchUnavailableError):
            client.facet_executions()

    def test_the_exact_pipeline_filter_narrows_every_axis_and_is_not_one(self):
        """``pipeline_id`` is one incarnation: a filter, never an option list."""
        client, mock_os = self._make_client(_os_facet_response({}))
        client.facet_executions(filters=ExecutionFilters(pipeline_id=["pipe-1"]))
        body = self._body(mock_os)
        assert "pipeline_id" not in body["aggs"]
        for axis in ("status", "pipeline", "trigger_source", "environment"):
            scope = self._scope_filter(body, axis)
            assert {"terms": {"pipeline_id": ["pipe-1"]}} in scope, axis


class TestExecutionSortByPipelineName:
    """Sorting the Hub list by pipeline, the companion to filtering by it.

    Having narrowed to three pipelines, "show me them one block at a time" is the next
    question, and the list had no way to ask it.
    """

    def _make_client(self):
        mock_os = MagicMock()
        mock_os.search.return_value = _os_search_response([])
        return PipelineSearchClient(tenant_id="t-abc", os_client=mock_os), mock_os

    def test_pipeline_name_sorts_on_the_keyword_subfield(self):
        """``pipeline_name`` is ``text`` in STATE_MAPPING, and sorting a ``text`` field
        is an OpenSearch error rather than an odd order."""
        client, mock_os = self._make_client()
        client.search_executions(sort_by="pipeline_name", sort_order="asc")

        body = mock_os.search.call_args.kwargs.get("body") or mock_os.search.call_args[1].get(
            "body"
        )
        assert body["sort"][0] == {
            "pipeline_name.keyword": {"order": "asc", "unmapped_type": "keyword"}
        }

    def test_the_unique_key_is_still_appended(self):
        """Pipeline name is low-cardinality on this index — every run of one pipeline
        ties — so cursor pages would duplicate or skip rows without it."""
        client, mock_os = self._make_client()
        client.search_executions(sort_by="pipeline_name")

        body = mock_os.search.call_args.kwargs.get("body") or mock_os.search.call_args[1].get(
            "body"
        )
        assert "execution_id" in body["sort"][-1]
