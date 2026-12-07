"""Unit tests for the entities Lineage Projector worker.

Covers the lineage and provenance acceptance criteria:

- Deterministic vertex ids derived from run ids — re-delivery is a no-op
  (duplicate-injection test: identical statements, MERGE semantics).
- Completed-before-Started arrival tolerance (get-or-create stubs).
- Edge derivations: OF_PIPELINE, HAS_STEP, PROCESSED, CONSUMED, GENERATED,
  USED_NODE, USED_MODEL, USED_PROMPT, SPAWNED, plus the representation
  projections (HAS_REPRESENTATION, HAS_COMPONENT, PRODUCED_BY, DERIVED_FROM).
- MetaVersion joins via created_by_run_id == node_run_id; human writes
  project nothing.
- Test executions project flagged is_test on the run vertex.
- No synchronous read-backs: projection is a pure function of the event.
- Batch handler partial-failure semantics.
"""

import json
from unittest.mock import patch

import pytest
from workers.lineage_projector import handler as handler_module
from workers.lineage_projector.projector import (
    project_entity_created,
    project_metadata_updated,
    project_node_run_completed,
    project_node_run_started,
    project_representation_registered,
)

_TENANT_ID = "tenant-abc"
_DIGEST = "sha256:" + "ab" * 32


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "dev")
    monkeypatch.setenv("POWERTOOLS_SERVICE_NAME", "entities")
    monkeypatch.setenv("POWERTOOLS_METRICS_NAMESPACE", "entities")
    monkeypatch.setenv(
        "NEPTUNE_ENDPOINT", "ml2-test-neptune.cluster-test.us-east-1.neptune.amazonaws.com"
    )
    monkeypatch.setenv("NEPTUNE_PORT", "8182")


def _started_detail(**overrides) -> dict:
    detail = {
        "tenant_id": _TENANT_ID,
        "node_run_id": "nr-001",
        "node_instance_id": "ni-transcode-01",
        "pipeline_run_id": "pr-001",
        "node_id": "transcode-video",
        "node_version": "2.1.0",
        "pipeline": {
            "pipelineId": "pl-1",
            "manifestDigest": _DIGEST,
            "pipelineVersion": 12,
        },
        "started_at": "2026-07-13T10:15:00Z",
    }
    detail.update(overrides)
    return detail


def _completed_detail(**overrides) -> dict:
    detail = _started_detail(
        status="succeeded",
        completed_at="2026-07-13T10:15:48Z",
        duration_ms=48211,
    )
    detail.update(overrides)
    return detail


def _rep_registered_detail(**overrides) -> dict:
    detail = {
        "tenant_id": _TENANT_ID,
        "asset_id": "asset-1",
        "representation_id": "rep-proxy-720",
        "purposes": ["viewing_proxy"],
        "structure": "single_file",
        "version": 1,
        "produced_by": {
            "kind": "node_run",
            "nodeRunId": "nr-001",
            "pipelineRunId": "pr-001",
            "nodeInstanceId": "ni-transcode-01",
            "nodeVersion": "2.1.0",
            "pipeline": {
                "pipelineId": "pl-1",
                "manifestDigest": _DIGEST,
                "pipelineVersion": 12,
            },
        },
        "components": [{"component_id": "comp-1", "kind": "video", "format": "mp4"}],
        "created_at": "2026-07-13T10:15:48Z",
    }
    detail.update(overrides)
    return detail


# ---------------------------------------------------------------------------
# Deterministic ids + idempotency
# ---------------------------------------------------------------------------


class TestDeterministicIdempotency:
    def test_redelivery_produces_identical_statements(self):
        """Duplicate injection: the same event derives byte-identical MERGEs."""
        first = project_node_run_completed(_completed_detail())
        second = project_node_run_completed(_completed_detail())
        assert first == second
        assert all(q.startswith(("MERGE", "MATCH")) for q in first)
        # Only MERGE-based upserts — never CREATE (re-delivery = no-op).
        assert not any("\nCREATE" in q or q.startswith("CREATE") for q in first)

    def test_node_run_vertex_id_is_derived_from_run_id(self):
        queries = project_node_run_started(_started_detail())
        assert any("'run:nr-001'" in q and "MERGE (v:NodeRun" in q for q in queries)

    def test_pipeline_version_keyed_on_digest(self):
        """PipelineVersion vertices are keyed on {pipelineId}:{manifestDigest}."""
        queries = project_node_run_started(_started_detail())
        assert any(f"'pipeline:pl-1:{_DIGEST}'" in q for q in queries)

    def test_completed_before_started_get_or_creates_the_same_vertex(self):
        """Completed arriving first creates the same deterministic vertex the
        later Started merges onto."""
        completed = project_node_run_completed(_completed_detail())
        started = project_node_run_started(_started_detail())
        completed_vertex = next(q for q in completed if "MERGE (v:NodeRun" in q)
        started_vertex = next(q for q in started if "MERGE (v:NodeRun" in q)
        assert "'run:nr-001'" in completed_vertex
        assert "'run:nr-001'" in started_vertex


# ---------------------------------------------------------------------------
# Edge derivations
# ---------------------------------------------------------------------------


class TestEdgeDerivations:
    def test_of_pipeline_and_has_step(self):
        queries = "\n---\n".join(project_node_run_started(_started_detail()))
        assert "[r:OF_PIPELINE]" in queries
        assert "[r:HAS_STEP]" in queries
        assert "[r:USED_NODE]" in queries

    def test_consumed_and_processed_edges(self):
        detail = _started_detail(
            consumed=[
                {"kind": "representation", "id": "rep-in-1", "asset_id": "asset-9"},
                {"kind": "asset", "id": "asset-7"},
            ]
        )
        queries = "\n---\n".join(project_node_run_started(detail))
        assert "[r:CONSUMED]" in queries
        assert "'rep:rep-in-1'" in queries
        assert "[r:PROCESSED]" in queries
        assert "'asset-7'" in queries
        assert "'asset-9'" in queries

    def test_generated_edges_from_completed(self):
        detail = _completed_detail(
            generated=[
                {"kind": "representation", "id": "rep-out", "asset_id": "asset-1"},
                {"kind": "component", "id": "comp-out"},
            ]
        )
        queries = "\n---\n".join(project_node_run_completed(detail))
        assert "[r:GENERATED]" in queries
        assert "'rep:rep-out'" in queries
        assert "[r:PRODUCED_BY]" in queries
        assert "'comp-out'" in queries

    def test_used_model_and_used_prompt_edges(self):
        detail = _completed_detail(
            used_model={"model_id": "anthropic.claude", "version": "3"},
            used_prompt=[{"prompt_id": "pmt-1", "version": 4}],
        )
        queries = "\n---\n".join(project_node_run_completed(detail))
        assert "[r:USED_MODEL]" in queries
        assert "'model:anthropic.claude:3'" in queries
        assert "[r:USED_PROMPT]" in queries
        assert "'prompt:pmt-1:4'" in queries

    def test_spawned_edge_from_parent_node_run(self):
        detail = _started_detail(parent_node_run_id="nr-parent")
        queries = "\n---\n".join(project_node_run_started(detail))
        assert "[r:SPAWNED]" in queries
        assert "'run:nr-parent'" in queries

    def test_representation_registered_projections(self):
        queries = "\n---\n".join(
            project_representation_registered(
                _rep_registered_detail(derived_from={"representation_id": "rep-master"})
            )
        )
        assert "[r:HAS_REPRESENTATION]" in queries
        assert "[r:HAS_COMPONENT]" in queries
        assert "[r:PRODUCED_BY]" in queries
        assert "[r:GENERATED]" in queries
        assert "[r:DERIVED_FROM]" in queries
        assert "'rep:rep-master'" in queries
        # Pipeline context anchored from produced_by too.
        assert "[r:OF_PIPELINE]" in queries
        assert "[r:HAS_STEP]" in queries


class TestModelInvocationProducer:
    """Generated media has no NodeRun and no pipeline run.

    Before this branch existed, a representation the agent generated projected no
    producer at all, and the provenance read returned an answer indistinguishable
    from missing data.
    """

    def _detail(self, **produced_by):
        pb = {
            "kind": "model_invocation",
            "jobId": "job-abc",
            "provider": "vertex",
            "modelId": "imagen-3.0",
            "invocationType": "image",
            "prompt": "a lighthouse at dusk",
            "startedAt": "2026-09-01T10:00:00Z",
            "completedAt": "2026-09-01T10:00:12Z",
        }
        pb.update(produced_by)
        return _rep_registered_detail(produced_by=pb)

    def _queries(self, **produced_by):
        return "\n---\n".join(project_representation_registered(self._detail(**produced_by)))

    def test_the_invocation_is_projected(self):
        assert "ModelInvocation" in self._queries()

    def test_it_is_keyed_on_the_job_id(self):
        # The job id is already the durable handle: it outlives the artifact and
        # carries the cost row. Minting a separate lineage id would create a second
        # identity for one event with nothing to join them on.
        assert "'modelinvocation:job-abc'" in self._queries()

    def test_it_uses_the_same_edges_as_a_node_run(self):
        # PRODUCED_BY out, GENERATED back — so the one-hop provenance read reaches
        # the producer by the same traversal whichever kind it was. A distinct label
        # would make every reader branch.
        queries = self._queries()
        assert "[r:PRODUCED_BY]" in queries
        assert "[r:GENERATED]" in queries

    def test_the_prompt_travels_with_it(self):
        # For generated media the prompt IS the provenance: the input was an
        # instruction, not another asset.
        assert "a lighthouse at dusk" in self._queries()

    def test_the_model_is_a_shared_vertex(self):
        queries = self._queries()
        assert "ModelVersion" in queries
        assert "[r:USED_MODEL]" in queries

    def test_no_node_run_is_invented(self):
        # A generation has no NodeRun. Projecting an empty one would put a
        # producer-shaped vertex in the graph with nothing behind it.
        assert "NodeRun" not in self._queries()

    def test_no_pipeline_context_is_invented(self):
        queries = self._queries()
        assert "[r:HAS_STEP]" not in queries
        assert "[r:OF_PIPELINE]" not in queries

    def test_a_jobless_invocation_projects_no_producer(self):
        # Without the job id there is nothing to key the vertex on, and a
        # ModelInvocation with no id would collide with every other one.
        queries = self._queries(jobId="")
        assert "ModelInvocation" not in queries

    def test_redelivery_projects_the_same_statements(self):
        # Deterministic ids make MERGE re-delivery-safe, which is the whole
        # contract the projector runs under.
        assert self._queries() == self._queries()

    def test_a_node_run_producer_is_unaffected(self):
        # The pipeline path must be untouched.
        queries = "\n---\n".join(project_representation_registered(_rep_registered_detail()))
        assert "ModelInvocation" not in queries
        assert "[r:HAS_STEP]" in queries


class TestGeneratedByFromTheRegistrationCore:
    """The path a SAVED generation actually takes.

    The core cannot put the model on ``produced_by``: for a saved generation
    ``produced_by`` is the connector run that registered the object, which is true.
    So it carries the model separately on ``generated_by``, derived from the object
    tags. Verified live — a saved image registered with
    ``produced_by.kind == "connector_run"``, which is why this second carrier
    exists at all.
    """

    def _queries(self, generated_by, **overrides):
        detail = _rep_registered_detail(
            produced_by={"kind": "connector_run"},
            generated_by=generated_by,
            **overrides,
        )
        return "\n---\n".join(project_representation_registered(detail))

    def test_a_connector_registration_still_names_the_model(self):
        queries = self._queries({"kind": "model_invocation", "jobId": "job-abc"})
        assert "ModelInvocation" in queries
        assert "'modelinvocation:job-abc'" in queries

    def test_the_connector_run_is_not_contradicted(self):
        # produced_by stays what it was. The connector DID register the object; the
        # model is a different fact, not a correction of that one.
        queries = self._queries({"kind": "model_invocation", "jobId": "job-abc"})
        assert "NodeRun" not in queries

    def test_a_plain_upload_names_no_model(self):
        # Every ordinary upload takes this same path. It must project no producer.
        queries = self._queries(None)
        assert "ModelInvocation" not in queries

    def test_a_transformed_save_records_what_it_consumed(self):
        # The source asset and the derivation travel together in the tags, so a
        # reader holding one can rely on the other.
        queries = self._queries(
            {
                "kind": "model_invocation",
                "jobId": "job-abc",
                "sourceAssetId": "asset-source",
                "derivation": "derivative_of",
            }
        )
        assert "[r:CONSUMED]" in queries
        assert "'asset-source'" in queries
        assert "derivative_of" in queries

    def test_a_net_new_generation_consumed_nothing(self):
        # Not an empty edge: a CONSUMED edge to nothing would claim a source that
        # does not exist.
        queries = self._queries({"kind": "model_invocation", "jobId": "job-abc"})
        assert "[r:CONSUMED]" not in queries

    def test_every_source_earns_its_own_consumed_edge(self):
        # A derivative composited from two assets consumed both. Projecting only
        # the first would leave the second's contribution invisible to a lineage
        # read — and invisible is indistinguishable from absent.
        queries = self._queries(
            {
                "kind": "model_invocation",
                "jobId": "job-abc",
                "sourceAssetIds": ["asset-a", "asset-b"],
                "derivation": "derivative_of",
            }
        )
        assert queries.count("[r:CONSUMED]") == 2
        assert "'asset-a'" in queries
        assert "'asset-b'" in queries

    def test_falls_back_to_the_primary_source_alone(self):
        # Representations registered before several sources were expressible carry
        # only `sourceAssetId`, and must still project.
        queries = self._queries(
            {
                "kind": "model_invocation",
                "jobId": "job-abc",
                "sourceAssetId": "asset-source",
                "derivation": "derivative_of",
            }
        )
        assert queries.count("[r:CONSUMED]") == 1
        assert "'asset-source'" in queries


class TestCostAttributionOnUsedModel:
    """Cost on the USED_MODEL edge — the graph's contribution to attribution.

    It makes "which model cost this run" and "which runs drive this model's cost"
    traversals instead of a join across storage tiers. The graph is not the
    ledger, so what matters here is that it cannot report a WRONG number.
    """

    def _queries(self, cost):
        detail = _completed_detail(
            used_model={"model_id": "anthropic.claude", "version": "3", "cost": cost}
        )
        return "\n---\n".join(project_node_run_completed(detail))

    def test_the_amount_is_stored_exactly_as_a_decimal_string(self):
        # Never a float: binary floating point cannot represent a decimal price
        # exactly, and a per-token cost is routinely in the 1e-8 range.
        queries = self._queries({"amount": "0.000065367000", "currency": "USD"})
        assert "r.cost_amount = '0.000065367000'" in queries

    def test_an_integer_pico_amount_is_stored_for_in_graph_maths(self):
        # So a traversal can sum() and order by with exact integer arithmetic.
        # 1e-12 is the same scale as the cold tier's decimal(38,12), so the graph
        # and the ledger cannot disagree by rounding.
        queries = self._queries({"amount": "0.000065367000"})
        assert "cost_pico = 65367000" in queries

    def test_a_sub_micro_cost_is_not_truncated_to_zero(self):
        # The reason the scale is pico and not micro: a single cheap call rounds
        # to 0 micro-dollars, and a column of zeroes reads as "this is free".
        queries = self._queries({"amount": "0.000000002"})
        assert "cost_pico = 2000" in queries

    def test_currency_defaults_rather_than_being_omitted(self):
        queries = self._queries({"amount": "0.01"})
        assert "currency = 'USD'" in queries

    def test_status_is_carried_so_unknown_differs_from_zero(self):
        queries = self._queries({"amount": "0", "status": "PRICING_UNAVAILABLE"})
        assert "cost_status = 'PRICING_UNAVAILABLE'" in queries

    def test_the_edge_is_still_written_without_a_cost(self):
        # Cost is open content, exactly like used_model itself. A producer that
        # does not report it must still get its lineage edge.
        queries = self._queries(None)
        assert "[r:USED_MODEL]" in queries
        assert "cost_amount" not in queries

    def test_an_unparseable_amount_does_not_lose_the_edge(self):
        # A malformed cost must not take the whole lineage projection down; a
        # missing property is visibly missing rather than silently wrong.
        queries = self._queries({"amount": "not-a-number"})
        assert "[r:USED_MODEL]" in queries
        assert "cost_amount" not in queries

    def test_no_total_is_written_onto_the_run_vertices(self):
        """The load-bearing constraint.

        A graph MERGE SETs a property rather than adding to it, so a redelivered
        lineage event either overwrites a running total (losing the other edges'
        contribution) or, written as an increment, double-counts. Per-edge cost
        summed at read time is idempotent; a stored total is not.
        """
        queries = self._queries({"amount": "0.05"})
        for forbidden in ("total_cost", "cost_total", "sum_cost"):
            assert forbidden not in queries

    def test_a_prompt_edge_carries_no_cost(self):
        # What a prompt costs IS the model call it drove. Recording it on both
        # edges would double-count it in any traversal that walks them together.
        detail = _completed_detail(
            used_model={"model_id": "m", "version": "1", "cost": {"amount": "0.05"}},
            used_prompt=[{"prompt_id": "pmt-1", "version": 4, "cost": {"amount": "0.05"}}],
        )
        queries = project_node_run_completed(detail)
        prompt_queries = [q for q in queries if "USED_PROMPT" in q]
        assert prompt_queries
        assert all("cost_amount" not in q for q in prompt_queries)

    def test_redelivery_produces_an_identical_query(self):
        # Idempotency is what makes summing at read time safe.
        first = self._queries({"amount": "0.05"})
        second = self._queries({"amount": "0.05"})
        assert first == second


# ---------------------------------------------------------------------------
# MetaVersion lineage (created_by_run_id == node_run_id join)
# ---------------------------------------------------------------------------


class TestMetaVersionLineage:
    def test_workflow_write_projects_generated_metaversion(self):
        detail = {
            "tenant_id": _TENANT_ID,
            "scope": "asset",
            "grain": "whole",
            "resource_id": "asset-1",
            "namespace": "video-analysis",
            "meta_version": 42,
            "alias": "production",
            "compliance_status": "compliant",
            "created_by_run_id": "nr-001",
            "at": "2026-07-13T10:16:00Z",
        }
        queries = "\n---\n".join(project_metadata_updated(detail))
        assert "'metaversion:asset:asset-1:video-analysis:42'" in queries
        assert "'run:nr-001'" in queries
        assert "[r:GENERATED]" in queries

    def test_human_write_projects_nothing(self):
        detail = {
            "tenant_id": _TENANT_ID,
            "scope": "asset",
            "grain": "whole",
            "resource_id": "asset-1",
            "namespace": "video-analysis",
            "meta_version": 42,
            "alias": "production",
            "compliance_status": "compliant",
            "created_by": "user-1",
            "at": "2026-07-13T10:16:00Z",
        }
        assert project_metadata_updated(detail) == []

    def test_an_unverified_run_id_projects_nothing(self):
        """A run id the scope owner could not verify is a caller's claim.
        Projecting it minted a NodeRun vertex and a GENERATED edge for any string
        a grant-holding user typed into createdByRunId."""
        detail = {
            "tenant_id": _TENANT_ID,
            "scope": "entity",
            "grain": "whole",
            "resource_id": "entity-1",
            "namespace": "bio",
            "meta_version": 3,
            "alias": "candidate",
            "compliance_status": "compliant",
            "created_by_run_id": "anything",
            "provenance_verified": False,
            "provenance": {"contributions": [{"invocationId": "inv-x"}]},
            "at": "2026-07-13T10:16:00Z",
        }
        assert project_metadata_updated(detail) == []

    def test_a_writer_that_predates_the_flag_still_projects(self):
        detail = {
            "tenant_id": _TENANT_ID,
            "scope": "asset",
            "grain": "whole",
            "resource_id": "asset-1",
            "namespace": "video-analysis",
            "meta_version": 42,
            "created_by_run_id": "nr-001",
            "at": "2026-07-13T10:16:00Z",
        }
        assert "'run:nr-001'" in "\n".join(project_metadata_updated(detail))

    @staticmethod
    def _segment_commit(asset_id: str) -> dict:
        return {
            "tenant_id": _TENANT_ID,
            "scope": "asset",
            "grain": "segment",
            # The segment plane names the NAMESPACE as resource_id: a lane version
            # has no single segment to point at.
            "resource_id": "appearances.people",
            "asset_id": asset_id,
            "namespace": "appearances.people",
            "meta_version": 1,
            "alias": "production",
            "compliance_status": "compliant",
            "created_by_run_id": f"nr-{asset_id}",
            "at": "2026-07-13T10:16:00Z",
        }

    def test_segment_lane_versions_of_different_assets_are_different_vertices(self):
        """Keyed on resource_id alone, v1 of appearances.people on EVERY asset would be
        one vertex, with every run that wrote any of them hanging a GENERATED edge off
        it. A lane version belongs to its asset."""
        first = "\n".join(project_metadata_updated(self._segment_commit("asset-1")))
        second = "\n".join(project_metadata_updated(self._segment_commit("asset-2")))
        assert "'metaversion:asset:asset-1:appearances.people:1'" in first
        assert "'metaversion:asset:asset-2:appearances.people:1'" in second
        assert "metaversion:asset:appearances.people:" not in first + second

    def test_a_segment_alias_move_lands_on_the_same_vertex_as_its_commit(self):
        from workers.lineage_projector.projector import project_alias_updated

        moved = "\n".join(
            project_alias_updated(
                {
                    "tenant_id": _TENANT_ID,
                    "scope": "asset",
                    "grain": "segment",
                    "resource_id": "appearances.people",
                    "asset_id": "asset-1",
                    "namespace": "appearances.people",
                    "alias": "production",
                    "action": "promoted",
                    "to_version": 1,
                    "at": "2026-07-13T10:16:00Z",
                }
            )
        )
        assert "'metaversion:asset:asset-1:appearances.people:1'" in moved


# ---------------------------------------------------------------------------
# Test executions flagged is_test
# ---------------------------------------------------------------------------


class TestIsTestFlag:
    def test_test_execution_projects_is_test_true(self):
        queries = project_node_run_started(_started_detail(execution_mode="test"))
        vertex = next(q for q in queries if "MERGE (v:NodeRun" in q)
        assert "is_test = true" in vertex

    def test_production_execution_projects_is_test_false(self):
        queries = project_node_run_started(_started_detail(execution_mode="production"))
        vertex = next(q for q in queries if "MERGE (v:NodeRun" in q)
        assert "is_test = false" in vertex


# ---------------------------------------------------------------------------
# Open-content tolerance + no read-backs
# ---------------------------------------------------------------------------


class TestOpenContent:
    def test_unknown_fields_are_ignored_never_rejected(self):
        detail = _completed_detail(x_extension_field="future stuff")
        queries = project_node_run_completed(detail)
        assert queries  # projection succeeded
        assert not any("x_extension_field" in q for q in queries)

    def test_draft_identity_projects_digest_keyed_version(self):
        detail = _started_detail(
            pipeline={"pipelineId": "pl-1", "manifestDigest": _DIGEST, "draftId": "draft-1"}
        )
        queries = "\n---\n".join(project_node_run_started(detail))
        assert f"'pipeline:pl-1:{_DIGEST}'" in queries
        assert "draft_id" in queries


# ---------------------------------------------------------------------------
# Handler batch semantics
# ---------------------------------------------------------------------------


def _sqs_event(bodies: list) -> dict:
    return {
        "Records": [
            {
                "messageId": f"msg-{i}",
                "body": body if isinstance(body, str) else json.dumps(body),
                "eventSource": "aws:sqs",
            }
            for i, body in enumerate(bodies)
        ]
    }


def _envelope(detail_type: str, detail: dict, source: str = "media-lake.pipelines") -> dict:
    return {
        "id": "evt-1",
        "source": source,
        "detail-type": detail_type,
        "detail": detail,
        "time": "2026-07-13T10:15:49Z",
    }


class TestHandler:
    @patch.object(handler_module, "_run_queries")
    def test_processes_all_lineage_families(self, mock_run, lambda_context):
        event = _sqs_event(
            [
                _envelope("NodeRunStarted", _started_detail()),
                _envelope("NodeRunCompleted", _completed_detail()),
                _envelope(
                    "RepresentationRegistered",
                    _rep_registered_detail(),
                    source="media-lake.assets",
                ),
            ]
        )
        result = handler_module.handler(event, lambda_context)
        assert result["batchItemFailures"] == []
        assert mock_run.call_count == 3
        # Tenant isolation threaded through every execution.
        for call in mock_run.call_args_list:
            assert call.args[1] == _TENANT_ID

    @patch.object(handler_module, "_run_queries")
    def test_malformed_record_fails_only_itself(self, mock_run, lambda_context):
        event = _sqs_event(
            [
                "not-json",
                _envelope("NodeRunStarted", _started_detail()),
            ]
        )
        result = handler_module.handler(event, lambda_context)
        assert result["batchItemFailures"] == [{"itemIdentifier": "msg-0"}]
        assert mock_run.call_count == 1

    @patch.object(handler_module, "_run_queries")
    def test_missing_tenant_id_fails_record(self, mock_run, lambda_context):
        detail = _started_detail()
        detail.pop("tenant_id")
        result = handler_module.handler(
            _sqs_event([_envelope("NodeRunStarted", detail)]), lambda_context
        )
        assert result["batchItemFailures"] == [{"itemIdentifier": "msg-0"}]
        mock_run.assert_not_called()

    @patch.object(handler_module, "_run_queries")
    def test_unsupported_detail_type_fails_record(self, mock_run, lambda_context):
        result = handler_module.handler(
            _sqs_event([_envelope("SomethingElse", {"tenant_id": _TENANT_ID})]),
            lambda_context,
        )
        assert result["batchItemFailures"] == [{"itemIdentifier": "msg-0"}]
        mock_run.assert_not_called()

    def test_projector_registered_as_contracts_consumer(self):
        """CI conformance: the projector is registered for every family it reads."""
        import pathlib

        manifest = json.loads(
            (pathlib.Path(__file__).parents[3].parent / "contracts" / "consumers.json").read_text()
        )
        projector = next(c for c in manifest["consumers"] if c["id"] == "entities-projector")
        assert projector["path"] == "backend/src/entities/workers/lineage_projector"
        assert set(projector["consumes"]["events"]) == {
            "node-run-started",
            "node-run-completed",
            "asset-metadata-updated",
            "entity-metadata-updated",
            "metadata-alias-updated",
            "representation-registered",
            "entity-created",
        }

    def test_handler_map_covers_every_registered_family(self):
        assert set(handler_module.EVENT_PROJECTORS) == set(handler_module.LINEAGE_EVENT_TYPES)


class TestCostMagnitudeAndScale:
    """The two properties must agree, and neither may take the projection down.

    ``cost_pico`` is written as an integer, and Neptune stores an integer property
    as a signed 64-bit long. An amount that is finite but enormous
    (``Decimal("1e30")``) produced a 42-digit integer, so the write failed and the
    WHOLE lineage projection for that record failed with it — the exact outcome the
    unparseable-amount branch beside it exists to avoid.
    """

    def _queries(self, amount):
        detail = _completed_detail(
            used_model={"model_id": "m", "version": "1", "cost": {"amount": amount}}
        )
        return "\n---\n".join(project_node_run_completed(detail))

    def test_an_absurd_amount_does_not_lose_the_edge(self):
        queries = self._queries("1e30")
        assert "[r:USED_MODEL]" in queries
        assert "cost_amount" not in queries
        assert "cost_pico" not in queries

    def test_a_large_but_writable_amount_is_kept(self):
        # ~$9.2M, which is 9.2e18 picos — still inside a signed 64-bit long.
        queries = self._queries("9200000.000000")
        assert "r.cost_pico = 9200000000000000000" in queries

    def test_the_two_properties_never_disagree(self):
        """cost_amount kept every input digit while cost_pico rounded to 12 places,
        so a 15-decimal amount stored two values the docstring claims are one."""
        queries = self._queries("0.000000000000999")
        # Quantized to the platform's 12 places, then derived from that.
        assert "r.cost_amount = '0.000000000001'" in queries
        assert "r.cost_pico = 1" in queries

    def test_rounding_is_half_up_at_the_quantum(self):
        queries = self._queries("0.0000000000005")
        assert "r.cost_pico = 1" in queries


class TestModelInvocationProjection:
    """``model_invocations`` — what the middleware ACTUALLY emits — projects edges.

    The ``used_model``/``used_prompt`` shapes were the planned contract and no
    runtime ever sent them, so no real run had a USED_PROMPT edge.
    """

    def test_node_run_model_invocations_project_prompt_and_model_edges(self):
        detail = _completed_detail(
            model_invocations=[
                {
                    "prompt_id": "news-segment-metadata",
                    "prompt_version": 4,
                    "provider_id": "twelvelabs",
                    "model_id": "pegasus1.5",
                    "invocation_id": "inv-1",
                }
            ]
        )
        queries = "\n---\n".join(project_node_run_completed(detail))
        assert "'prompt:news-segment-metadata:4'" in queries
        assert "[r:USED_PROMPT]" in queries
        assert "'model:pegasus1.5:twelvelabs'" in queries
        assert "[r:USED_MODEL]" in queries

    def test_alias_only_invocation_projects_the_model_alone(self):
        """An alias names a moving pointer, not what ran — no PromptVersion vertex."""
        detail = _completed_detail(
            model_invocations=[{"prompt_id": "p", "prompt_alias": "latest", "model_id": "m"}]
        )
        queries = "\n---\n".join(project_node_run_completed(detail))
        assert "USED_PROMPT" not in queries
        assert "[r:USED_MODEL]" in queries

    def test_prompt_less_model_call_projects_the_model(self):
        detail = _completed_detail(model_invocations=[{"model_id": "transcribe"}])
        queries = "\n---\n".join(project_node_run_completed(detail))
        assert "'model:transcribe:unknown'" in queries

    def test_meta_version_hangs_off_every_contribution_in_its_stamp(self):
        """The value's calls often ran upstream of the WRITER, so the edges are on the
        MetaVersion, not only on the writing NodeRun — and a value merged from two
        prompts hangs off BOTH, through one ModelInvocation vertex per call."""
        detail = {
            "tenant_id": _TENANT_ID,
            "scope": "asset",
            "grain": "segment",
            "resource_id": "editorial.stories",
            "asset_id": "asset-1",
            "namespace": "editorial.stories",
            "meta_version": 1,
            "alias": "production",
            "created_by_run_id": "nr-write",
            "execution_id": "exec-1",
            "provenance": {
                "origin": "pipeline",
                "actor": {"kind": "pipeline", "id": "pipe-1"},
                "producerLabel": "transcript",
                "writerRun": {
                    "executionId": "exec-1",
                    "nodeRunId": "nr-write",
                    "nodeInstanceId": "n_write",
                    "pipeline": {
                        "kind": "pipeline",
                        "id": "pipe-1",
                        "nameAtWrite": "News",
                        "version": 3,
                    },
                    "node": {
                        "kind": "node",
                        "id": "update-asset-metadata",
                        "coordinate": "update-asset-metadata@3.0.0",
                        "nameAtWrite": "update-asset-metadata",
                    },
                },
                "contributions": [
                    {
                        "role": "segmentation",
                        "invocationId": "inv-1",
                        "assurance": "asserted",
                        "hops": 2,
                        "model": {
                            "kind": "model",
                            "id": "mdl_pegasus",
                            "coordinate": "twelvelabs/pegasus1.5",
                            "nameAtWrite": "Pegasus 1.5",
                        },
                        "prompt": {
                            "kind": "prompt",
                            "id": "01M3DPF5QVE85DQ512P6KMSZPW",
                            "version": 4,
                            "coordinate": "news-segment-metadata",
                            "nameAtWrite": "News Segment Metadata",
                        },
                    },
                    {
                        "role": "on-screen-text",
                        "invocationId": "inv-2",
                        "assurance": "asserted",
                        "model": {
                            "kind": "model",
                            "id": "mdl_claude",
                            "coordinate": "bedrock/anthropic.claude-sonnet-4-5",
                            "nameAtWrite": "Claude Sonnet 4.5",
                        },
                        "prompt": {
                            "kind": "prompt",
                            "id": "01M3PPVAHXZKHSG8T28C3P53RG",
                            "version": 1,
                            "nameAtWrite": "Lower Third Extraction",
                        },
                    },
                ],
                "derivedFrom": [
                    {
                        "kind": "segment_version",
                        "id": "asset-1",
                        "namespace": "audio.transcript",
                        "version": 4,
                    }
                ],
                "writtenAt": "2026-09-26T20:38:27Z",
            },
            "at": "2026-09-26T20:38:27Z",
        }
        queries = project_metadata_updated(detail)
        joined = "\n---\n".join(queries)
        mv = "'metaversion:asset:asset-1:editorial.stories:1'"
        # One ModelInvocation vertex per call, keyed on the invocation id.
        assert "'modelinvocation:inv-1'" in joined and "'modelinvocation:inv-2'" in joined
        contributed = [q for q in queries if "CONTRIBUTED_BY" in q]
        assert len(contributed) == 2 and all(mv in q for q in contributed)
        # Both prompts, by stable id and version, with their names snapshotted.
        assert "'prompt:01M3DPF5QVE85DQ512P6KMSZPW:4'" in joined
        assert "'prompt:01M3PPVAHXZKHSG8T28C3P53RG:1'" in joined
        assert "News Segment Metadata" in joined and "Lower Third Extraction" in joined
        # The MetaVersion keeps direct USED_PROMPT edges (one-hop "which versions came
        # from prompt X") alongside the invocation's own.
        mv_prompt_edges = [q for q in queries if "USED_PROMPT" in q and mv in q]
        assert len(mv_prompt_edges) == 2
        # The model is keyed on its provider coordinate and labelled.
        assert "'model:pegasus1.5:twelvelabs'" in joined and "Pegasus 1.5" in joined
        # What it was derived from, and the writer snapshots as properties.
        derived = [q for q in queries if "DERIVED_FROM" in q]
        assert len(derived) == 1 and "'metaversion:asset:asset-1:audio.transcript:4'" in derived[0]
        assert "exec-1" in joined and "pipeline_name_at_write" in joined and "News" in joined

    def test_a_human_write_projects_nothing_even_with_a_stamp(self):
        detail = {
            "tenant_id": _TENANT_ID,
            "scope": "asset",
            "resource_id": "asset-1",
            "namespace": "descriptive",
            "meta_version": 2,
            "created_by": "u1",
            "provenance": {
                "origin": "user",
                "actor": {"kind": "user", "id": "u1"},
                "contributions": [],
            },
        }
        assert project_metadata_updated(detail) == []

    def test_meta_version_without_attribution_is_unchanged(self):
        detail = {
            "tenant_id": _TENANT_ID,
            "scope": "asset",
            "grain": "whole",
            "resource_id": "asset-1",
            "namespace": "descriptive",
            "meta_version": 2,
            "created_by_run_id": "nr-001",
        }
        queries = "\n---\n".join(project_metadata_updated(detail))
        assert "USED_PROMPT" not in queries
        assert "USED_MODEL" not in queries


class TestModelInvokedProjection:
    def test_the_services_record_lands_on_the_same_invocation_vertex(self):
        from workers.lineage_projector.projector import project_model_invoked

        detail = {
            "tenantId": _TENANT_ID,
            "invocationId": "inv-1",
            "invocationType": "video_analysis",
            "timestamp": "2026-10-02T21:20:10.000Z",
            "callerContext": {"executionId": "exec-1", "nodeRunId": "nr-analyze"},
            "cost": {"totalCost": 0.12, "currency": "USD"},
            "generation": {
                "invocationId": "inv-1",
                "invokedAt": "2026-10-02T21:20:10.000Z",
                "model": {
                    "kind": "model",
                    "id": "mdl_pegasus",
                    "coordinate": "twelvelabs/pegasus1.5",
                    "nameAtWrite": "Pegasus 1.5",
                },
                "prompt": {
                    "kind": "prompt",
                    "id": "01M3DPF5QVE85DQ512P6KMSZPW",
                    "version": 4,
                    "nameAtWrite": "News Segment Metadata",
                },
            },
        }
        queries = project_model_invoked(detail)
        joined = "\n---\n".join(queries)
        assert "'modelinvocation:inv-1'" in joined
        assert any("INVOKED" in q and "'run:nr-analyze'" in q for q in queries)
        assert "'prompt:01M3DPF5QVE85DQ512P6KMSZPW:4'" in joined
        assert "'model:pegasus1.5:twelvelabs'" in joined
        # Cost stays in the ledger: nothing of it reaches the graph.
        assert "0.12" not in joined and "cost" not in joined.lower()

    def test_without_a_calling_run_the_prompt_and_model_are_still_recorded(self):
        from workers.lineage_projector.projector import project_model_invoked

        detail = {
            "tenantId": _TENANT_ID,
            "invocationId": "inv-9",
            "provider": "bedrock",
            "providerModelId": "amazon.titan-embed-text-v2",
            "logicalModelId": "titan-embed",
        }
        queries = project_model_invoked(detail)
        joined = "\n---\n".join(queries)
        assert "'modelinvocation:inv-9'" in joined
        assert "'model:amazon.titan-embed-text-v2:bedrock'" in joined
        assert "SELF" not in joined and "INVOKED" not in joined


class TestEmbeddingSetProjection:
    def test_a_vector_set_hangs_off_its_run_model_and_representation(self):
        from workers.lineage_projector.projector import project_embedding_set_ready

        detail = {
            "tenant_id": _TENANT_ID,
            "embedding_set_id": "es_abc",
            "asset_id": "asset-1",
            "representation_id": "rep-1",
            "status": "ready",
            "vector_count": 300,
            "provenance": {
                "origin": "pipeline",
                "actor": {"kind": "pipeline", "id": "pipe-1"},
                "writerRun": {
                    "executionId": "exec-1",
                    "nodeRunId": "nr-finalize",
                    "pipeline": {"kind": "pipeline", "id": "pipe-1", "nameAtWrite": "Embeddings"},
                    "node": {
                        "kind": "node",
                        "id": "finalize-embedding-set",
                        "nameAtWrite": "finalize-embedding-set",
                    },
                },
                "contributions": [
                    {
                        "role": "embedding",
                        "invocationId": "inv-e1",
                        "assurance": "asserted",
                        "model": {
                            "kind": "model",
                            "id": "mdl_m",
                            "coordinate": "twelvelabs/marengo-3.5",
                            "nameAtWrite": "Marengo 3.5",
                        },
                    }
                ],
                "derivedFrom": [{"kind": "representation", "id": "rep-1"}],
                "writtenAt": "2026-10-02T21:30:00Z",
            },
        }
        queries = project_embedding_set_ready(detail)
        joined = "\\n---\\n".join(queries)
        assert "'vectorset:es_abc'" in joined
        assert any("HAS_VECTOR_SET" in q and "'asset-1'" in q for q in queries)
        assert any("GENERATED" in q and "'run:nr-finalize'" in q for q in queries)
        assert any("CONTRIBUTED_BY" in q and "'modelinvocation:inv-e1'" in q for q in queries)
        assert "'model:marengo-3.5:twelvelabs'" in joined and "Marengo 3.5" in joined
        assert any("DERIVED_FROM" in q and "'rep:rep-1'" in q for q in queries)


class TestEntityCreatedProjection:
    """An entity a run created hangs its ONE stamp off the Entity vertex the
    GraphSyncWorker owns — the two consumers converge on the id."""

    @staticmethod
    def _detail(provenance):
        return {
            "tenant_id": _TENANT_ID,
            "entity_id": "entity-jd",
            "name": "Rt Kessler",
            "entity_type": "person",
            "created_by": "nr-collect",
            "provenance": provenance,
        }

    def test_entity_hangs_off_its_contributions_and_writer_run(self):
        detail = self._detail(
            {
                "origin": "pipeline",
                "actor": {"kind": "pipeline", "id": "pipe-lt"},
                "writerRun": {
                    "executionId": "exec-lt",
                    "nodeRunId": "nr-collect",
                    "nodeInstanceId": "n_collect_entities",
                    "pipeline": {
                        "kind": "pipeline",
                        "id": "pipe-lt",
                        "nameAtWrite": "News-Interview-Lower-Third",
                        "version": 6,
                    },
                    "node": {
                        "kind": "node",
                        "id": "collect-entities",
                        "coordinate": "collect-entities@1.1.0",
                        "nameAtWrite": "collect-entities",
                    },
                },
                "contributions": [
                    {
                        "role": "analyze-text",
                        "invocationId": "inv-dialogue",
                        "assurance": "asserted",
                        "hops": 3,
                        "model": {
                            "kind": "model",
                            "id": "bedrock/anthropic.claude-sonnet-4-6",
                            "coordinate": "bedrock/anthropic.claude-sonnet-4-6",
                            "nameAtWrite": "Claude Sonnet 4.6",
                        },
                        "prompt": {
                            "kind": "prompt",
                            "id": "01M3PPVAXFVHQ7FSFF63G1QP4R",
                            "version": 1,
                            "nameAtWrite": "Dialogue Interview Extraction",
                        },
                    }
                ],
                "derivedFrom": [],
                "writtenAt": "2026-10-03T03:35:11Z",
            }
        )
        queries = project_entity_created(detail)
        joined = "\n---\n".join(queries)
        assert "'entity-jd'" in joined
        assert "'modelinvocation:inv-dialogue'" in joined
        contributed = [q for q in queries if "CONTRIBUTED_BY" in q]
        assert len(contributed) == 1 and "'entity-jd'" in contributed[0]
        generated = [q for q in queries if "GENERATED" in q and "CONTRIBUTED_BY" not in q]
        assert len(generated) == 1 and "nr-collect" in generated[0]
        assert "Dialogue Interview Extraction" in joined
        assert "pipeline_name_at_write" in joined and "News-Interview-Lower-Third" in joined

    def test_hand_made_entity_projects_nothing(self):
        assert project_entity_created(self._detail(None)) == []
        assert project_entity_created({**self._detail({}), "entity_id": ""}) == []

    def test_handler_routes_entity_created(self):
        assert handler_module.EVENT_PROJECTORS["EntityCreated"] is project_entity_created
        assert "EntityCreated" in handler_module.LINEAGE_EVENT_TYPES


class TestGeneratedMediaAndAgentWrites:
    """The two stamps the follow-up added: a saved generation, and an agent's write."""

    INLINE_ID = "sha256:" + "ab" * 32

    def _generated_rep(self):
        return {
            "tenant_id": _TENANT_ID,
            "asset_id": "asset-gen",
            "representation_id": "rep-gen",
            "purposes": ["source/original"],
            "origin": "connector_run",
            "provenance": {
                "origin": "model",
                "actor": {"kind": "user", "id": "u-1"},
                "contributions": [
                    {
                        "role": "generation",
                        "invocationId": "job-1",
                        "assurance": "asserted",
                        "model": {
                            "kind": "model",
                            "id": "higgsfield-soul-v2",
                            "coordinate": "higgsfield/higgsfield-ai/soul/v2/standard",
                            "nameAtWrite": "Higgsfield SOUL V2",
                        },
                        "inlinePrompt": {"id": self.INLINE_ID, "text": "x" * 500, "length": 500},
                    }
                ],
                "derivedFrom": [{"kind": "asset", "id": "asset-src"}],
                "writtenAt": "2026-10-03T20:31:00Z",
            },
        }

    def test_a_saved_generation_hangs_off_its_model_and_its_prompt_text(self):
        queries = project_representation_registered(self._generated_rep())
        joined = "\n---\n".join(queries)
        inline_vid = f"'inlineprompt:{self.INLINE_ID}'"
        assert "InlinePrompt" in joined and inline_vid in joined
        # The graph keeps a preview, never the whole prompt.
        assert "x" * 280 in joined and "x" * 281 not in joined
        prompt_edges = [q for q in queries if "USED_PROMPT" in q and inline_vid in q]
        assert len(prompt_edges) == 2  # invocation -> prompt, and representation -> prompt
        assert "'modelinvocation:job-1'" in joined and "Higgsfield SOUL V2" in joined
        assert any("DERIVED_FROM" in q and "'asset-src'" in q for q in queries)
        assert "origin" in joined and "'model'" in joined

    def test_an_agent_write_names_the_run_and_the_agent(self):
        detail = {
            "tenant_id": _TENANT_ID,
            "scope": "asset",
            "resource_id": "asset-1",
            "asset_id": "asset-1",
            "namespace": "descriptive",
            "meta_version": 2,
            "created_by_run_id": "inv-1",
            "provenance": {
                "origin": "agent",
                "actor": {"kind": "agent", "id": "agent_interface"},
                "agentRun": {
                    "invocationId": "inv-1",
                    "agent": {
                        "kind": "agent",
                        "id": "agent_interface",
                        "version": "rev-3",
                        "nameAtWrite": "Assistant",
                    },
                    "sessionId": "sess-1",
                    "kind": "interactive",
                    "principal": {"kind": "user", "id": "u-1"},
                },
                "contributions": [],
                "derivedFrom": [],
                "writtenAt": "2026-10-03T20:40:00Z",
            },
        }
        queries = project_metadata_updated(detail)
        joined = "\n---\n".join(queries)
        assert "AgentRun" in joined and "'agentrun:inv-1'" in joined
        assert any("RUN_OF" in q and "'agent:agent_interface'" in q for q in queries)
        assert any(
            "GENERATED" in q and "'agentrun:inv-1'" in q and "metaversion:" in q for q in queries
        )
        assert "user:u-1" in joined and "Assistant" in joined
