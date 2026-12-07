"""Lineage routes — provenance, readable from both ends.

    GET /templates/imports/<job_id>/mappings
    GET /templates/lineage/<destination>/<runtime_resource_id>

Two routes because provenance is two questions asked by different people at
different times:

* **Forward** — "what did this import create" — is asked while the job is fresh, by
  the person who ran it. It is answered from the job item, which is already the sole
  authority on what an import did; a separate store would be a second answer
  to a question that has one.
* **Reverse** — "where did this pipeline come from" — is asked of a resource that has
  been running for a year, by an auditor who has never heard of the job. It is
  answered from the ``LINEAGE#`` item, which carries the source coordinates by value
  and is deliberately not TTL'd, so it survives the job's 90-day expiry.

That asymmetry is the design, not an oversight. The imports table has **no GSIs**,
so a forward read cannot be a query over lineage items keyed by job — and it
does not need to be, because the job item already enumerates them. The consequence is
stated rather than hidden: once a job expires, forward traceability expires with it
while every resource it created still resolves backwards.

"""

from __future__ import annotations

import deps
import rbac
from aws_lambda_powertools import Logger
from domain.errors import JobNotFoundError, TemplateNotFoundError
from domain.lineage import lineage_rows_for_job
from handler import app, tracer

from shared_utilities import json_response

logger = Logger(child=True)


@app.get("/templates/imports/<job_id>/mappings")
@tracer.capture_method
def get_job_mappings(job_id: str):
    """Every runtime resource this job created, paired with what it was minted from.

    Derived from the job's own rows through the same fold the lineage items are
    written from, so the two directions cannot describe different sets. Resources that
    never landed are absent rather than listed as null-mapped: a mapping to nothing is
    not a mapping.
    """
    ctx = rbac.require_permission("templates:read")
    job = deps.imports_repo().get_job(ctx.tenant_id, job_id)
    if job is None:
        # Same shape as any other cross-tenant read: a job in another partition is
        # indistinguishable from one that never existed.
        raise JobNotFoundError(f"import job {job_id} not found")

    rows = lineage_rows_for_job(
        entry=dict(job.run_parameters.entry or {}),
        resource_states=job.resource_states,
        plan=dict(job.run_parameters.plan or {}),
        job_id=job.job_id,
        at=job.updated_at,
    )
    return json_response(
        {
            "job_id": job.job_id,
            "state": job.state,
            "items": [row.to_api_response() for row in rows],
        }
    )


@app.get("/templates/lineage/<destination>/<runtime_resource_id>")
@tracer.capture_method
def get_resource_lineage(destination: str, runtime_resource_id: str):
    """Resolve one runtime resource back to the exact entry and version it came from.

    Keyed by ``(destination, runtimeResourceId)`` because runtime ids are minted by
    five independent domains and only the pair is unique platform-wide.

    A resource with no record answers ``TEMPLATE-001``. It genuinely has no import
    provenance — it was created by hand — and saying so as a not-found is the same
    answer the catalog gives for anything this tenant cannot resolve.
    """
    ctx = rbac.require_permission("templates:read")
    lineage = deps.imports_repo().get_lineage(
        ctx.tenant_id,
        destination=destination,
        runtime_resource_id=runtime_resource_id,
    )
    if lineage is None:
        raise TemplateNotFoundError(
            f"no import lineage recorded for {destination} resource {runtime_resource_id}"
        )
    return json_response(lineage.to_api_response())
