"""Tests for the lineage routes.

The asymmetry between the two directions is the design, so it is asserted rather than
left as an accident: forward mappings come from the job item, the reverse read comes
from the ``LINEAGE#`` item and keeps working after the job is gone.
"""

from __future__ import annotations

import deps
import pytest
from domain.import_job import RunParameters
from domain.import_state import JobState
from domain.lineage import ResourceLineage

READ = "templates:read"


def _import_one(
    *,
    tenant="t-1",
    destination="pipelines",
    runtime_id="pipe-1",
    entry_id="pkg-1",
    version="1.2.0",
):
    """Run a real one-resource import so the job, the lineage and the aggregate exist."""
    repo = deps.imports_repo()
    job = repo.create_job(
        tenant_id=tenant,
        run_parameters=RunParameters(
            entry={"plane": "package", "entry_id": entry_id, "version": version},
            plan={"resources": [{"resource_logical_id": "app", "destination": destination}]},
        ),
        resource_states={
            "app": {
                "create_status": "pending",
                "rollback_status": "none",
                "runtime_resource_id": None,
                "possibly_created": False,
            }
        },
        performed_by="u-1",
    )
    current = repo.transition(
        tenant_id=tenant,
        job_id=job.job_id,
        from_state=JobState.PENDING.value,
        to_state=JobState.VALIDATING.value,
        expected_version=job.version,
    )
    current = repo.transition(
        tenant_id=tenant,
        job_id=job.job_id,
        from_state=JobState.VALIDATING.value,
        to_state=JobState.IN_PROGRESS.value,
        expected_version=current.version,
    )
    current = repo.set_resource_state(
        tenant_id=tenant,
        job_id=job.job_id,
        resource_logical_id="app",
        create_status="created",
        runtime_resource_id=runtime_id,
    )
    repo.transition(
        tenant_id=tenant,
        job_id=job.job_id,
        from_state=JobState.IN_PROGRESS.value,
        to_state=JobState.COMPLETED.value,
        expected_version=current.version,
    )
    return job


class TestForwardMappings:
    """a job resolves forward to every runtime resource it created."""

    def test_the_job_resolves_to_what_it_created(self, invoke, templates_backend, claims) -> None:
        job = _import_one()
        resp = invoke(
            "GET",
            f"/templates/imports/{job.job_id}/mappings",
            claims=claims(tenant="t-1", permissions=READ),
        )
        assert resp["statusCode"] == 200, resp["body"]
        data = resp["body"]["data"]
        assert data["jobId"] == job.job_id
        assert len(data["items"]) == 1
        item = data["items"][0]
        assert item["runtimeResourceId"] == "pipe-1"
        assert item["destination"] == "pipelines"
        assert item["entryId"] == "pkg-1"
        assert item["entryVersion"] == "1.2.0"
        assert item["resourceLogicalId"] == "app"

    def test_a_resource_that_never_landed_is_absent_rather_than_null_mapped(
        self, invoke, templates_backend, claims
    ) -> None:
        # A mapping to nothing is not a mapping.
        repo = deps.imports_repo()
        job = repo.create_job(
            tenant_id="t-1",
            run_parameters=RunParameters(
                entry={"plane": "package", "entry_id": "pkg-1", "version": "1.0.0"},
                plan={"resources": [{"resource_logical_id": "app", "destination": "pipelines"}]},
            ),
            resource_states={
                "app": {"create_status": "failed", "rollback_status": "none"},
            },
            performed_by="u-1",
        )
        resp = invoke(
            "GET",
            f"/templates/imports/{job.job_id}/mappings",
            claims=claims(tenant="t-1", permissions=READ),
        )
        assert resp["body"]["data"]["items"] == []

    def test_another_tenants_job_is_not_found(self, invoke, templates_backend, claims) -> None:
        job = _import_one(tenant="t-1")
        resp = invoke(
            "GET",
            f"/templates/imports/{job.job_id}/mappings",
            claims=claims(tenant="t-2", permissions=READ),
        )
        assert resp["statusCode"] == 404


class TestReverseLineage:
    """a runtime resource resolves to the exact source entry and version."""

    def test_a_runtime_resource_resolves_to_its_source(
        self, invoke, templates_backend, claims
    ) -> None:
        job = _import_one()
        resp = invoke(
            "GET",
            "/templates/lineage/pipelines/pipe-1",
            claims=claims(tenant="t-1", permissions=READ),
        )
        assert resp["statusCode"] == 200, resp["body"]
        data = resp["body"]["data"]
        assert data["plane"] == "package"
        assert data["entryId"] == "pkg-1"
        assert data["entryVersion"] == "1.2.0"
        assert data["jobId"] == job.job_id
        assert data["live"] is True

    def test_it_still_resolves_after_the_job_record_is_gone(
        self, invoke, templates_backend, claims
    ) -> None:
        # Provenance outlives the job. The lineage item carries the source coordinates
        # by value precisely so a reference into an expired item is never needed.
        job = _import_one()
        repo = deps.imports_repo()
        repo.table.delete_item(
            Key={"PK": "TENANT#t-1", "SK": f"IMPORTJOB#{job.job_id}"},
        )
        resp = invoke(
            "GET",
            "/templates/lineage/pipelines/pipe-1",
            claims=claims(tenant="t-1", permissions=READ),
        )
        assert resp["statusCode"] == 200
        assert resp["body"]["data"]["entryId"] == "pkg-1"
        # And the forward direction expires with the job, as documented.
        forward = invoke(
            "GET",
            f"/templates/imports/{job.job_id}/mappings",
            claims=claims(tenant="t-1", permissions=READ),
        )
        assert forward["statusCode"] == 404

    def test_the_destination_is_part_of_the_identity(
        self, invoke, templates_backend, claims
    ) -> None:
        # Runtime ids are minted by five independent domains; only the pair is unique.
        _import_one(destination="pipelines", runtime_id="shared-id", entry_id="pkg-pipe")
        _import_one(destination="agents", runtime_id="shared-id", entry_id="pkg-agent")
        pipe = invoke(
            "GET",
            "/templates/lineage/pipelines/shared-id",
            claims=claims(tenant="t-1", permissions=READ),
        )
        agent = invoke(
            "GET",
            "/templates/lineage/agents/shared-id",
            claims=claims(tenant="t-1", permissions=READ),
        )
        assert pipe["body"]["data"]["entryId"] == "pkg-pipe"
        assert agent["body"]["data"]["entryId"] == "pkg-agent"

    def test_a_hand_made_resource_has_no_provenance(
        self, invoke, templates_backend, claims
    ) -> None:
        resp = invoke(
            "GET",
            "/templates/lineage/pipelines/made-by-hand",
            claims=claims(tenant="t-1", permissions=READ),
        )
        assert resp["statusCode"] == 404
        assert resp["body"]["error"]["code"] == "TEMPLATE-001"

    def test_another_tenants_resource_is_not_found(self, invoke, templates_backend, claims) -> None:
        _import_one(tenant="t-1")
        resp = invoke(
            "GET",
            "/templates/lineage/pipelines/pipe-1",
            claims=claims(tenant="t-2", permissions=READ),
        )
        assert resp["statusCode"] == 404

    def test_a_removed_resource_still_resolves_and_says_it_was_removed(
        self, invoke, templates_backend, claims
    ) -> None:
        # Lineage is never orphaned — the mapping is retained and *marked*.
        _import_one()
        deps.imports_repo().record_lifecycle(
            tenant_id="t-1",
            destination="pipelines",
            runtime_resource_id="pipe-1",
            live=False,
            reason="rolled_back",
            event_id="evt-1",
        )
        resp = invoke(
            "GET",
            "/templates/lineage/pipelines/pipe-1",
            claims=claims(tenant="t-1", permissions=READ),
        )
        assert resp["statusCode"] == 200
        data = resp["body"]["data"]
        assert data["live"] is False
        assert data["removedReason"] == "rolled_back"
        assert data["entryId"] == "pkg-1"


class TestBothDirectionsAgree:
    def test_the_two_reads_describe_the_same_set(self, invoke, templates_backend, claims) -> None:
        # Both fold `landed_resources`, so "what did this job create" has one answer
        # whichever end it is asked from.
        job = _import_one()
        forward = invoke(
            "GET",
            f"/templates/imports/{job.job_id}/mappings",
            claims=claims(tenant="t-1", permissions=READ),
        )["body"]["data"]["items"]
        reverse = [
            invoke(
                "GET",
                f"/templates/lineage/{row['destination']}/{row['runtimeResourceId']}",
                claims=claims(tenant="t-1", permissions=READ),
            )["body"]["data"]
            for row in forward
        ]
        assert [row["entryId"] for row in reverse] == [row["entryId"] for row in forward]
        assert [row["entryVersion"] for row in reverse] == [row["entryVersion"] for row in forward]


class TestPermissions:
    @pytest.mark.parametrize(
        "path",
        ["/templates/imports/job-1/mappings", "/templates/lineage/pipelines/pipe-1"],
    )
    def test_a_caller_without_read_is_refused(
        self, invoke, templates_backend, claims, path
    ) -> None:
        resp = invoke("GET", path, claims=claims(permissions="templates:list"))
        assert resp["statusCode"] == 403

    def test_the_lineage_model_round_trips_through_the_envelope(self) -> None:
        # Business fields are snake_case internally and camelCase on the wire.
        payload = ResourceLineage(
            destination="pipelines",
            runtime_resource_id="pipe-1",
            plane="package",
            entry_id="pkg-1",
            entry_version="1.0.0",
            resource_logical_id="app",
            job_id="job-1",
        ).to_api_response()
        assert payload["runtime_resource_id"] == "pipe-1"
        assert "runtimeResourceId" not in payload
