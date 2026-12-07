"""Unit tests for the ProvenanceGateway.

Mocks the Neptune client and validates:
- The provenance query is bounded/non-recursive (no variable-length paths)
  and keyed by the deterministic representation vertex id.
- Tenant isolation is enforced (missing tenant → TenantIsolationError;
  tenant literal present in the query text).
- Response parsing across raw (~properties) and plain shapes.
- is_test provenance is dropped by default and kept with include_test=True.
- 404 → None.
"""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from infra.provenance_gateway import ProvenanceGateway
from neptune_client import NeptuneClientError, TenantIsolationError

_TENANT_ID = "tenant-1"


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv(
        "NEPTUNE_ENDPOINT", "ml2-test-neptune.cluster-test.us-east-1.neptune.amazonaws.com"
    )
    monkeypatch.setenv("NEPTUNE_PORT", "8182")
    monkeypatch.setenv("AWS_REGION", "us-east-1")


def _record(
    *,
    run_props: dict | None = None,
    pr_props: dict | None = None,
    pv_props: dict | None = None,
    gen_props: dict | None = None,
    inputs: list | None = None,
    rep_props: dict | None = None,
) -> dict:
    rep = rep_props or {
        "id": "rep:rep-1",
        "representation_id": "rep-1",
        "asset_id": "asset-1",
        "purposes": ["viewing_proxy"],
        "version": 1,
    }
    return {
        "results": [
            {
                "rep": {"~id": "n1", "~properties": rep},
                "run": {"~id": "n2", "~properties": run_props} if run_props else None,
                "pr": {"~id": "n3", "~properties": pr_props} if pr_props else None,
                "pv": {"~id": "n4", "~properties": pv_props} if pv_props else None,
                "gen": {"~id": "n5", "~properties": gen_props} if gen_props else None,
                "inputs": inputs or [],
            }
        ]
    }


def _mock_client(result: dict) -> MagicMock:
    client = MagicMock()
    client.execute_query = AsyncMock(return_value=result)
    client.close = AsyncMock()
    return client


_RUN_PROPS = {
    "node_run_id": "nr-001",
    "node_id": "transcode-video",
    "node_version": "2.1.0",
    "node_instance_id": "ni-1",
    "status": "succeeded",
    "started_at": "2026-07-13T10:15:00Z",
    "completed_at": "2026-07-13T10:15:48Z",
}


class TestProvenanceQuery:
    def test_missing_tenant_raises(self):
        with pytest.raises(TenantIsolationError):
            ProvenanceGateway().get_representation_provenance("rep-1", "")

    @patch("infra.provenance_gateway._get_client")
    def test_query_is_bounded_and_deterministic(self, mock_get_client):
        client = _mock_client(_record(run_props=_RUN_PROPS))
        mock_get_client.return_value = client

        ProvenanceGateway().get_representation_provenance("rep-1", _TENANT_ID)

        query = client.execute_query.call_args.args[0]
        # Keyed on the deterministic representation vertex id.
        assert "'rep:rep-1'" in query
        # Tenant isolation on every matched vertex.
        assert query.count(f"'{_TENANT_ID}'") >= 5
        # Non-recursive: no variable-length path syntax anywhere.
        assert "*" not in query
        # Exactly the bounded shape.
        for edge in ("PRODUCED_BY", "HAS_STEP", "OF_PIPELINE", "CONSUMED"):
            assert f":{edge}]" in query

    @patch("infra.provenance_gateway._get_client")
    def test_parses_full_provenance(self, mock_get_client):
        result = _record(
            run_props=_RUN_PROPS,
            pr_props={"pipeline_run_id": "pr-001"},
            pv_props={
                "pipeline_id": "pl-1",
                "manifest_digest": "sha256:" + "ab" * 32,
                "pipeline_version": "12",
            },
            inputs=[
                {
                    "~id": "n9",
                    "~properties": {"representation_id": "rep-in", "asset_id": "asset-2"},
                }
            ],
        )
        mock_get_client.return_value = _mock_client(result)

        provenance = ProvenanceGateway().get_representation_provenance("rep-1", _TENANT_ID)

        assert provenance is not None
        assert provenance.representation.representation_id == "rep-1"
        assert provenance.representation.asset_id == "asset-1"
        assert provenance.produced_by.node_run_id == "nr-001"
        assert provenance.produced_by.node_id == "transcode-video"
        assert provenance.pipeline_run.pipeline_run_id == "pr-001"
        assert provenance.pipeline_run.pipeline_id == "pl-1"
        assert provenance.pipeline_run.pipeline_version == "12"
        assert len(provenance.inputs) == 1
        assert provenance.inputs[0].representation_id == "rep-in"
        assert provenance.inputs[0].asset_id == "asset-2"

    @patch("infra.provenance_gateway._get_client")
    def test_representation_without_run_still_answers(self, mock_get_client):
        mock_get_client.return_value = _mock_client(_record())

        provenance = ProvenanceGateway().get_representation_provenance("rep-1", _TENANT_ID)

        assert provenance is not None
        assert provenance.produced_by is None
        assert provenance.pipeline_run is None
        assert provenance.inputs == []

    @patch("infra.provenance_gateway._get_client")
    def test_unknown_representation_returns_none(self, mock_get_client):
        mock_get_client.return_value = _mock_client({"results": []})
        assert ProvenanceGateway().get_representation_provenance("rep-x", _TENANT_ID) is None

    @patch("infra.provenance_gateway._get_client")
    def test_404_returns_none(self, mock_get_client):
        client = MagicMock()
        client.execute_query = AsyncMock(
            side_effect=NeptuneClientError("not found", status_code=404)
        )
        client.close = AsyncMock()
        mock_get_client.return_value = client
        assert ProvenanceGateway().get_representation_provenance("rep-x", _TENANT_ID) is None


_GEN_PROPS = {
    "job_id": "job-abc",
    "provider": "vertex",
    "model_id": "imagen-3.0",
    "invocation_type": "image",
    "prompt": "a lighthouse at dusk",
    "started_at": "2026-09-01T10:00:00Z",
    "completed_at": "2026-09-01T10:00:12Z",
}


class TestModelInvocationProducer:
    """The generative producer, read by the SAME one hop.

    Media the agent generated has no NodeRun and no pipeline run, so before this
    the read returned a producer-less answer indistinguishable from missing data.
    """

    def _read(self, **record_kwargs):
        with patch("infra.provenance_gateway._get_client") as get_client:
            client = _mock_client(_record(**record_kwargs))
            get_client.return_value = client
            result = ProvenanceGateway().get_representation_provenance("rep-1", _TENANT_ID)
            return result, client.execute_query.call_args.args[0]

    def test_the_invocation_is_returned(self):
        provenance, _ = self._read(gen_props=_GEN_PROPS)
        assert provenance.generated_by is not None
        assert provenance.generated_by.job_id == "job-abc"
        assert provenance.generated_by.model_id == "imagen-3.0"

    def test_the_prompt_is_returned(self):
        # For generated media the prompt IS the provenance — the input was an
        # instruction, not another asset.
        provenance, _ = self._read(gen_props=_GEN_PROPS)
        assert provenance.generated_by.prompt == "a lighthouse at dusk"

    def test_the_producer_kind_is_model(self):
        provenance, _ = self._read(gen_props=_GEN_PROPS)
        assert provenance.producer_kind == "model"

    def test_it_is_read_in_one_statement(self):
        # A second query would double the round trips for an answer that is one hop
        # either way, and would let the two drift apart on tenant isolation.
        _, query = self._read(gen_props=_GEN_PROPS)
        assert query.count("MATCH (rep:Representation") == 1
        assert "ModelInvocation" in query

    def test_the_read_stays_non_recursive(self):
        _, query = self._read(gen_props=_GEN_PROPS)
        # No variable-length paths: the read is bounded by construction.
        assert "*" not in query

    def test_tenant_isolation_covers_the_invocation(self):
        _, query = self._read(gen_props=_GEN_PROPS)
        assert f"gen.tenantId = '{_TENANT_ID}'" in query

    def test_a_pipeline_producer_reports_pipeline(self):
        provenance, _ = self._read(run_props=_RUN_PROPS)
        assert provenance.producer_kind == "pipeline"
        assert provenance.generated_by is None

    def test_no_producer_is_reported_honestly(self):
        # A representation registered directly through the API has none, and
        # claiming one would be worse than admitting it.
        provenance, _ = self._read()
        assert provenance.producer_kind == "unknown"

    def test_an_unkeyed_invocation_is_not_a_producer(self):
        provenance, _ = self._read(gen_props={"provider": "vertex"})
        assert provenance.generated_by is None

    def test_a_test_node_run_does_not_hide_the_model(self):
        # is_test exclusion is about pipeline test runs. A generation is never one,
        # so dropping generated_by here would hide a real producer because an
        # unrelated NodeRun was flagged.
        provenance, _ = self._read(
            run_props={**_RUN_PROPS, "is_test": True},
            gen_props=_GEN_PROPS,
        )
        assert provenance.produced_by is None
        assert provenance.generated_by is not None


class TestIsTestExclusion:
    @patch("infra.provenance_gateway._get_client")
    def test_test_run_provenance_excluded_by_default(self, mock_get_client):
        run_props = {**_RUN_PROPS, "is_test": True}
        result = _record(
            run_props=run_props,
            pr_props={"pipeline_run_id": "pr-001"},
            inputs=[{"~properties": {"representation_id": "rep-in", "asset_id": "asset-2"}}],
        )
        mock_get_client.return_value = _mock_client(result)

        provenance = ProvenanceGateway().get_representation_provenance("rep-1", _TENANT_ID)

        assert provenance is not None
        # Behaves as if no test run produced this representation.
        assert provenance.produced_by is None
        assert provenance.pipeline_run is None
        assert provenance.inputs == []

    @patch("infra.provenance_gateway._get_client")
    def test_include_test_keeps_test_provenance(self, mock_get_client):
        run_props = {**_RUN_PROPS, "is_test": True}
        mock_get_client.return_value = _mock_client(_record(run_props=run_props))

        provenance = ProvenanceGateway().get_representation_provenance(
            "rep-1", _TENANT_ID, include_test=True
        )

        assert provenance is not None
        assert provenance.produced_by is not None
        assert provenance.produced_by.is_test is True


class TestPurposesAreDecoded:
    """A sequence property is ONE framed delimited scalar in the graph."""

    def _read(self, purposes):
        with patch("infra.provenance_gateway._get_client") as get_client:
            get_client.return_value = _mock_client(
                _record(
                    rep_props={
                        "id": "rep:rep-1",
                        "representation_id": "rep-1",
                        "asset_id": "asset-1",
                        "purposes": purposes,
                        "version": 1,
                    }
                )
            )
            return ProvenanceGateway().get_representation_provenance("rep-1", _TENANT_ID)

    def test_a_purpose_is_not_split_into_characters(self):
        # Seen live: list("|source/original|") reported sixteen purposes.
        assert self._read("|source/original|").representation.purposes == ["source/original"]

    def test_several_purposes_decode(self):
        assert self._read("|master|proxy/viewing|").representation.purposes == [
            "master",
            "proxy/viewing",
        ]

    def test_a_plain_list_still_works(self):
        # The fixture shape the older tests use.
        assert self._read(["viewing_proxy"]).representation.purposes == ["viewing_proxy"]

    def test_absent_purposes_are_empty(self):
        assert self._read(None).representation.purposes == []
