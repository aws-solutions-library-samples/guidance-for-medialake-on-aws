"""The `uses_presets` projection and the "used by" filter.

"Which pipelines use this preset?" is the question that makes a deprecation decision
possible, and it is a LIST-level question. Answering it by reading every pipeline's
`configuration` is one full read per row, so the answer is projected onto the search
document instead — following the precedent `node_versions` set for exactly the same
reason ("does any node here have an update?").

The subtle part, and the reason these tests exist rather than a comment: the
projected value is `presetId@origin`, not the bare id. A preset id is unique only
WITHIN an origin — a tenant copy keeps the id of the system preset it was copied
from — so a bare-id key would credit one preset's usage to the other, which is
precisely the confusion a usage view is supposed to resolve.

Two writers produce this document and both must agree: `search_client.to_document`
(domain objects, on the API write path) and the stream indexer's `_to_document` (the
raw DynamoDB image). A projection present in one and absent from the other is a list
that changes shape depending on which path last wrote the row.

Covers: preset lineage, reverse direction
"""

from __future__ import annotations

from typing import Any

from domain.models import (
    ExecutionPattern,
    NodeCategory,
    NodeConfig,
    PipelineConfiguration,
    PipelineSettings,
)
from infra.search_client import PipelineFilters, PipelineSummary

from pipelines.infra.search_client import PipelineSearchClient
from pipelines.workers.pipelines_search_indexer.handler import _uses_presets_of


def _node(instance_id: str, **provenance: Any) -> NodeConfig:
    return NodeConfig(
        instance_id=instance_id,
        node_type="mediaconvert-submit",
        alias=instance_id,
        category=NodeCategory.MEDIA_PROCESSING,
        execution_pattern=ExecutionPattern.LAMBDA,
        configuration={},
        version="2.2.0",
        **provenance,
    )


class _FakePipeline:
    def __init__(self, nodes: list[NodeConfig]) -> None:
        self.pipeline_id = "pl-1"
        self.tenant_id = "t-1"
        self.name = "Archive"
        self.description = ""
        self.status = "deployed"
        self.active = True
        self.created_by = "u1"
        self.team_id = None
        self.project_id = None
        self.owner_id = None
        self.tags = []
        self.current_version = 1
        self.source_template_id = None
        self.created_at = "2026-01-01T00:00:00Z"
        self.updated_at = "2026-01-01T00:00:00Z"
        self.configuration = PipelineConfiguration(
            nodes=nodes, edges=[], settings=PipelineSettings()
        )


def _doc(nodes: list[NodeConfig]) -> dict[str, Any]:
    from pipelines.infra.search_client import PipelineDocumentMapper

    return PipelineDocumentMapper.to_document(_FakePipeline(nodes))


class TestTheApiWritePathProjection:
    def test_a_preset_backed_node_is_projected_with_its_origin(self):
        doc = _doc(
            [_node("n_001", source_preset_id="archive-4k-hevc", source_preset_origin="system")]
        )
        assert doc["uses_presets"] == ["archive-4k-hevc@system"]

    def test_two_nodes_from_one_preset_collapse_to_one_entry(self):
        # The projection answers "is this pipeline related to that preset", not
        # "how many nodes used it" — a 12-node ladder from one preset would
        # otherwise list it 12 times in every list payload.
        doc = _doc(
            [
                _node("n_001", source_preset_id="p", source_preset_origin="system"),
                _node("n_002", source_preset_id="p", source_preset_origin="system"),
            ]
        )
        assert doc["uses_presets"] == ["p@system"]

    def test_the_same_id_on_two_origins_stays_two_entries(self):
        doc = _doc(
            [
                _node("n_001", source_preset_id="web-proxy", source_preset_origin="system"),
                _node("n_002", source_preset_id="web-proxy", source_preset_origin="tenant"),
            ]
        )
        assert doc["uses_presets"] == ["web-proxy@system", "web-proxy@tenant"]

    def test_a_node_with_an_id_but_no_origin_is_recorded_not_dropped(self):
        # The usage is real. Dropping it would undercount silently; `@unknown` at
        # least shows up as something to look at.
        doc = _doc([_node("n_001", source_preset_id="legacy")])
        assert doc["uses_presets"] == ["legacy@unknown"]

    def test_a_pipeline_with_no_presets_projects_an_empty_list(self):
        assert _doc([_node("n_001")])["uses_presets"] == []

    def test_the_projection_is_sorted(self):
        # A document that reorders itself between reindexes is a diff that never
        # settles.
        doc = _doc(
            [
                _node("n_001", source_preset_id="zebra", source_preset_origin="system"),
                _node("n_002", source_preset_id="alpha", source_preset_origin="system"),
            ]
        )
        assert doc["uses_presets"] == ["alpha@system", "zebra@system"]


class TestTheStreamIndexerProjection:
    """The second writer. It sees raw DynamoDB images, not domain objects."""

    def test_it_agrees_with_the_api_write_path(self):
        nodes = [{"node_type": "x", "source_preset_id": "p", "source_preset_origin": "system"}]
        assert _uses_presets_of(nodes) == ["p@system"]

    def test_it_reads_camelCase_too(self):
        # The canvas and the seeded platform templates disagree on casing, which is
        # why `_node_versions_of` reads both — this must not be the one projection
        # that only understands half the corpus.
        nodes = [{"nodeType": "x", "sourcePresetId": "p", "sourcePresetOrigin": "tenant"}]
        assert _uses_presets_of(nodes) == ["p@tenant"]

    def test_a_missing_origin_is_unknown_not_dropped(self):
        assert _uses_presets_of([{"source_preset_id": "legacy"}]) == ["legacy@unknown"]

    def test_non_list_and_non_dict_input_degrade_to_empty(self):
        # Raw images are untrusted shapes; a malformed node must not fail the whole
        # batch, because a stream failure retries the batch forever.
        assert _uses_presets_of(None) == []
        assert _uses_presets_of("nodes") == []
        assert _uses_presets_of(["not-a-dict", {"source_preset_id": "p"}]) == ["p@unknown"]

    def test_a_node_with_no_provenance_contributes_nothing(self):
        assert _uses_presets_of([{"node_type": "x"}]) == []


class TestTheSummaryDegradesToEmpty:
    """Documents indexed before the field existed must read as "unknown", not raise."""

    def test_an_old_document_yields_an_empty_list(self):
        summary = PipelineSummary(
            pipeline_id="pl-1",
            tenant_id="t-1",
            name="n",
            description="",
            status="draft",
            active=True,
        )
        assert summary.uses_presets == []

    def test_from_document_tolerates_a_missing_field(self):
        from pipelines.infra.search_client import PipelineDocumentMapper

        summary = PipelineDocumentMapper.from_document({"pipeline_id": "pl-1"})
        # Reading as "no preset lineage known" is the safe direction: "used by"
        # undercounts visibly rather than attributing usage to the wrong preset.
        assert summary.uses_presets == []

    def test_from_document_tolerates_an_explicit_null(self):
        from pipelines.infra.search_client import PipelineDocumentMapper

        summary = PipelineDocumentMapper.from_document(
            {"pipeline_id": "pl-1", "uses_presets": None}
        )
        assert summary.uses_presets == []


class TestTheUsedByFilter:
    """The reverse lookup, as a term query on the projection."""

    @staticmethod
    def _must_clauses(filters: PipelineFilters) -> list[dict]:
        captured: dict[str, Any] = {}

        class _FakeSearch:
            def search(self, *, index, body):  # noqa: ARG002
                captured["body"] = body
                return {"hits": {"hits": [], "total": {"value": 0}}}

        client = PipelineSearchClient(tenant_id="t-1", os_client=_FakeSearch())
        client.search_pipelines(filters=filters)
        return captured["body"]["query"]["bool"]["must"]

    def test_it_emits_a_term_on_the_projection(self):
        must = self._must_clauses(PipelineFilters(uses_preset="archive-4k-hevc@system"))
        assert {"term": {"uses_presets": "archive-4k-hevc@system"}} in must

    def test_it_is_absent_when_not_asked_for(self):
        must = self._must_clauses(PipelineFilters())
        assert not any("uses_presets" in str(clause) for clause in must)

    def test_the_tenant_filter_is_still_mandatory(self):
        # The whole point of the client's constructor-time tenant filter: a new
        # filter axis must never be a way to widen past it.
        must = self._must_clauses(PipelineFilters(uses_preset="p@system"))
        assert {"term": {"tenant_id": "t-1"}} in must
