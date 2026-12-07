"""Neptune graph read adapter for the provenance read.

Executes the exact, bounded provenance query — representation → producing
NodeRun → pipeline run → direct CONSUMED inputs — with **no recursion** into
input producers (one hop only; the lineage explorer owns traversal). All
queries enforce tenant isolation and return pure domain models.

A representation has ONE producer but there are two kinds of producer, so the
same ``PRODUCED_BY`` hop also resolves a ``ModelInvocation``: media the agent
generated has no NodeRun and no pipeline run, and before that branch existed the
read returned a producer-less answer indistinguishable from missing data. Both
are read in the SAME statement — a second query would double the round trips for
an answer that is one hop either way, and would let the two drift apart on
tenant isolation.
"""

from __future__ import annotations

import asyncio

from aws_lambda_powertools import Logger
from domain.lineage_ids import representation_vertex_id
from domain.provenance import (
    ProvenanceInput,
    ProvenanceModelInvocation,
    ProvenanceNodeRun,
    ProvenancePipelineRun,
    ProvenanceRepresentation,
    RepresentationProvenance,
)
from neptune_client import (
    NeptuneClient,
    NeptuneClientError,
    TenantIsolationError,
)
from neptune_client.queries import _escape, decode_multivalue

logger = Logger(child=True)


def _get_client() -> NeptuneClient:
    """Build a Neptune client from NEPTUNE_ENDPOINT / NEPTUNE_PORT."""
    return NeptuneClient.from_env()


def _validate_tenant_id(tenant_id: str) -> None:
    """Raise TenantIsolationError when tenant_id is missing or empty."""
    if not tenant_id:
        raise TenantIsolationError()


def _props(record_value: object) -> dict:
    """Extract a property map from a projected vertex value.

    Neptune returns raw graph elements with tilde-prefixed keys
    (``~properties``); explicitly column-projected results and test fixtures
    use plain ``properties`` or the bare dict itself.
    """
    if not isinstance(record_value, dict):
        return {}
    props = record_value.get("~properties")
    if props is None:
        props = record_value.get("properties", record_value)
    return props if isinstance(props, dict) else {}


class ProvenanceGateway:
    """Bounded provenance read over the Neptune run-graph."""

    def get_representation_provenance(
        self,
        representation_id: str,
        tenant_id: str,
        *,
        include_test: bool = False,
    ) -> RepresentationProvenance | None:
        """Answer "what produced this representation" — exactly one hop.

        Args:
            representation_id: The keyed representation's domain id.
            tenant_id: Tenant identifier for isolation. Required.
            include_test: When False (default), provenance produced by
                ``is_test`` runs is excluded — the read behaves as if the
                run-graph had no test provenance for this representation.

        Returns:
            RepresentationProvenance, or None when the representation vertex
            does not exist in the graph.

        Raises:
            TenantIsolationError: If tenant_id is missing or empty.
        """
        _validate_tenant_id(tenant_id)

        rep_vid = representation_vertex_id(representation_id)
        tenant_literal = _escape(tenant_id)

        # One statement, one bounded shape: the keyed representation, its
        # producing NodeRun (via PRODUCED_BY), that run's PipelineRun (via
        # HAS_STEP) + PipelineVersion (via OF_PIPELINE), and the run's direct
        # CONSUMED inputs. OPTIONAL MATCH keeps the read honest when the run
        # graph is partially projected. No variable-length paths — the read
        # is non-recursive by construction.
        query = (
            f"MATCH (rep:Representation {{id: {_escape(rep_vid)}, tenantId: {tenant_literal}}})\n"
            f"OPTIONAL MATCH (rep)-[:PRODUCED_BY]->(run:NodeRun)\n"
            f"WHERE run.tenantId = {tenant_literal}\n"
            f"OPTIONAL MATCH (pr:PipelineRun)-[:HAS_STEP]->(run)\n"
            f"WHERE pr.tenantId = {tenant_literal}\n"
            f"OPTIONAL MATCH (pr)-[:OF_PIPELINE]->(pv:PipelineVersion)\n"
            f"WHERE pv.tenantId = {tenant_literal}\n"
            f"OPTIONAL MATCH (run)-[:CONSUMED]->(input:Representation)\n"
            f"WHERE input.tenantId = {tenant_literal}\n"
            # The generative producer, reached by the SAME PRODUCED_BY hop. Still
            # non-recursive and still one statement: a model invocation consumed no
            # representations, so there is nothing further to traverse from it.
            f"OPTIONAL MATCH (rep)-[:PRODUCED_BY]->(gen:ModelInvocation)\n"
            f"WHERE gen.tenantId = {tenant_literal}\n"
            f"RETURN rep, run, pr, pv, gen, collect(DISTINCT input) AS inputs"
        )

        client = _get_client()
        try:
            result = asyncio.run(client.execute_query(query, tenant_id=tenant_id))
        except NeptuneClientError as e:
            if e.status_code == 404:
                return None
            raise
        finally:
            asyncio.run(client.close())

        return self._parse(result, representation_id, include_test=include_test)

    # ------------------------------------------------------------------
    # Parsing
    # ------------------------------------------------------------------

    def _parse(
        self,
        result: dict,
        representation_id: str,
        *,
        include_test: bool,
    ) -> RepresentationProvenance | None:
        records = result.get("results", []) if isinstance(result, dict) else []
        if not records:
            return None

        record = records[0]
        rep_props = _props(record.get("rep"))
        if not rep_props:
            return None

        representation = ProvenanceRepresentation(
            representation_id=rep_props.get("representation_id", representation_id),
            asset_id=rep_props.get("asset_id", ""),
            # Decoded, not ``list(...)``. A sequence property is stored as ONE framed
            # delimited scalar, so ``list()`` iterates the string and reported
            # sixteen single-character purposes for ``|source/original|``.
            purposes=decode_multivalue(rep_props.get("purposes")),
        )

        run_props = _props(record.get("run"))
        produced_by: ProvenanceNodeRun | None = None
        if run_props.get("node_run_id"):
            produced_by = ProvenanceNodeRun(
                node_run_id=run_props.get("node_run_id", ""),
                node_id=run_props.get("node_id", ""),
                node_version=run_props.get("node_version", ""),
                node_instance_id=run_props.get("node_instance_id", ""),
                status=run_props.get("status", ""),
                started_at=run_props.get("started_at", ""),
                completed_at=run_props.get("completed_at", ""),
                is_test=bool(run_props.get("is_test", False)),
            )

        gen_props = _props(record.get("gen"))
        generated_by: ProvenanceModelInvocation | None = None
        if gen_props.get("job_id"):
            generated_by = ProvenanceModelInvocation(
                job_id=gen_props.get("job_id", ""),
                provider=gen_props.get("provider", ""),
                model_id=gen_props.get("model_id", ""),
                invocation_type=gen_props.get("invocation_type", ""),
                # For generated media the prompt IS the provenance — the input was
                # an instruction, not another asset.
                prompt=gen_props.get("prompt", ""),
                started_at=gen_props.get("started_at", ""),
                completed_at=gen_props.get("completed_at", ""),
            )

        # Test executions are excluded by default: the provenance read
        # answers as if no test run produced this representation.
        #
        # ``generated_by`` is preserved through the exclusion. There is no test-mode
        # model invocation — a generation is never a pipeline test run — so dropping
        # it here would hide a real producer because an unrelated NodeRun was
        # flagged.
        if produced_by is not None and produced_by.is_test and not include_test:
            return RepresentationProvenance(
                representation=representation,
                generated_by=generated_by,
            )

        pipeline_run: ProvenancePipelineRun | None = None
        pr_props = _props(record.get("pr"))
        pv_props = _props(record.get("pv"))
        if pr_props.get("pipeline_run_id"):
            pipeline_run = ProvenancePipelineRun(
                pipeline_run_id=pr_props.get("pipeline_run_id", ""),
                pipeline_id=pv_props.get("pipeline_id", pr_props.get("pipeline_id", "")),
                manifest_digest=pv_props.get("manifest_digest", ""),
                pipeline_version=str(pv_props.get("pipeline_version", "") or ""),
                draft_id=pv_props.get("draft_id", ""),
            )

        inputs: list[ProvenanceInput] = []
        if produced_by is not None:
            raw_inputs = record.get("inputs") or []
            if isinstance(raw_inputs, list):
                for raw in raw_inputs:
                    input_props = _props(raw)
                    if not input_props:
                        continue
                    inputs.append(
                        ProvenanceInput(
                            representation_id=input_props.get("representation_id", ""),
                            asset_id=input_props.get("asset_id", ""),
                        )
                    )

        return RepresentationProvenance(
            representation=representation,
            produced_by=produced_by,
            pipeline_run=pipeline_run,
            generated_by=generated_by,
            inputs=inputs,
        )

    # ------------------------------------------------------------------
    # Representation → asset lookup (for the asset-read gate)
    # ------------------------------------------------------------------

    def get_representation_asset_id(self, representation_id: str, tenant_id: str) -> str | None:
        """Return the owning asset id of a representation vertex, or None.

        Used by the API route to gate the read on asset-read of the keyed
        representation's asset before running the provenance query.
        """
        _validate_tenant_id(tenant_id)

        rep_vid = representation_vertex_id(representation_id)
        query = (
            f"MATCH (rep:Representation {{id: {_escape(rep_vid)}, "
            f"tenantId: {_escape(tenant_id)}}})\n"
            f"RETURN rep"
        )
        client = _get_client()
        try:
            result = asyncio.run(client.execute_query(query, tenant_id=tenant_id))
        except NeptuneClientError as e:
            if e.status_code == 404:
                return None
            raise
        finally:
            asyncio.run(client.close())

        records = result.get("results", []) if isinstance(result, dict) else []
        if not records:
            return None
        rep_props = _props(records[0].get("rep"))
        if not rep_props:
            return None
        return rep_props.get("asset_id") or ""
