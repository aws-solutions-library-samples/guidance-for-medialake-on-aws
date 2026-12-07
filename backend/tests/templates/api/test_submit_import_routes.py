"""Route tests for import submission.

Driven through the real ``handler()`` against moto DynamoDB, so the response, the
persisted item and the concurrency counter are all asserted on the same write.
"""

from __future__ import annotations

import boto3
import pytest

pytestmark = pytest.mark.usefixtures("templates_backend")

TENANT = "t-1"
PERMS = "templates:import"
PATH = "/templates/packages/pkg-1/releases/1.0.0/import"

# Reuse the preview suite's seeding so submit and preview are provably planning the
# same corpus — a second seeder would let the two drift.
from .test_preview_routes import (  # noqa: E402
    _seed_internal,
    _seed_package,
    _seed_standalone,
)


def _submit(invoke, claims, body=None, path=PATH):
    return invoke(
        "POST",
        path,
        claims=claims(tenant=TENANT, permissions=PERMS),
        body=body if body is not None else {},
    )


def _imports_table():
    return boto3.resource("dynamodb", region_name="us-east-1").Table("test-template-imports-table")


def _items(tenant=TENANT):
    return _imports_table().query(
        KeyConditionExpression="PK = :pk",
        ExpressionAttributeValues={":pk": f"TENANT#{tenant}"},
        ConsistentRead=True,
    )["Items"]


class TestAccepted:
    def test_a_submission_returns_202_with_the_job_id(self, invoke, claims):
        _seed_package()
        resp = _submit(invoke, claims)
        assert resp["statusCode"] == 202
        assert resp["body"]["data"]["jobId"]

    def test_the_response_carries_an_addressable_job_location(self, invoke, claims):
        _seed_package()
        data = _submit(invoke, claims)["body"]["data"]
        assert data["location"] == f"/templates/imports/{data['jobId']}"

    def test_the_job_is_persisted_on_the_tenant_partition(self, invoke, claims):
        _seed_package()
        job_id = _submit(invoke, claims)["body"]["data"]["jobId"]
        rows = [i for i in _items() if i["SK"].startswith("IMPORTJOB#")]
        assert len(rows) == 1
        assert rows[0]["SK"] == f"IMPORTJOB#{job_id}"
        assert rows[0]["PK"] == f"TENANT#{TENANT}"

    def test_the_job_starts_pending_with_every_row_pending(self, invoke, claims):
        _seed_package()
        data = _submit(invoke, claims)["body"]["data"]
        assert data["state"] == "pending"
        assert len(data["resourceStates"]) == 2
        for row in data["resourceStates"]:
            assert row["createStatus"] == "pending"
            assert row["rollbackStatus"] == "none"

    def test_a_preview_envelope_is_a_job_envelope_minus_the_persisted_fields(self, invoke, claims):
        # One renderer serves the preview and the running job. So the preview's
        # key set must be a SUBSET of the job's — never a different shape. The extra
        # keys a real job carries are named here rather than waved through, because
        # "the shapes differ somehow" is how the two drift into two renderers.
        _seed_package()
        preview = invoke(
            "POST",
            "/templates/packages/pkg-1/releases/1.0.0/preview",
            claims=claims(tenant=TENANT, permissions=PERMS),
            body={},
        )["body"]["data"]
        submitted = _submit(invoke, claims)["body"]["data"]

        # `installation` is the preview-only resolution report (create/adopt/upgrade/
        # blocked per resource); a job carries the same decisions on its plan rows.
        shared_preview = set(preview) - {"preview", "installation"}
        shared_job = set(submitted) - {"location"}
        assert shared_preview <= shared_job

        # Exactly the persisted operational facts a preview cannot have, because it
        # is not a job: no identity, no lock, no version, no timestamps, no warnings
        # about how *this run* was allowed to start, and no job kind — a preview is
        # neither an import nor an update.
        assert shared_job - shared_preview == {
            "activeAction",
            "inFlightTasks",
            "version",
            "createdAt",
            "updatedAt",
            "performedBy",
            "warnings",
            "kind",
        }

    def test_the_plan_is_frozen_into_run_parameters(self, invoke, claims):
        _seed_package()
        _submit(invoke, claims)
        row = next(i for i in _items() if i["SK"].startswith("IMPORTJOB#"))
        plan = row["run_parameters"]["plan"]
        assert [r["resource_logical_id"] for r in plan["resources"]] == ["greeting", "app"]

    def test_supplied_variables_are_recorded_verbatim(self, invoke, claims):
        _seed_package(variables=[{"name": "slack_channel_id_2"}])
        _submit(invoke, claims, body={"variables": {"slack_channel_id_2": "C1"}})
        row = next(i for i in _items() if i["SK"].startswith("IMPORTJOB#"))
        assert row["run_parameters"]["variables"] == {"slack_channel_id_2": "C1"}

    def test_the_initiating_actor_is_recorded(self, invoke, claims):
        _seed_package()
        _submit(invoke, claims)
        row = next(i for i in _items() if i["SK"].startswith("IMPORTJOB#"))
        assert row["performed_by"] == "u-1"

    def test_no_ttl_is_written_at_submission(self, invoke, claims):
        _seed_package()
        _submit(invoke, claims)
        row = next(i for i in _items() if i["SK"].startswith("IMPORTJOB#"))
        assert "ttl" not in row


class TestParksRatherThanRefuses:
    def test_a_missing_required_variable_still_creates_the_job(self, invoke, claims):
        # An unresolved required variable parks the job so the value can
        # be collected against a durable record. Refusing here would lose the job the
        # user just committed to and make "collect later" unimplementable.
        _seed_package(variables=[{"name": "pipeline_name"}])
        resp = _submit(invoke, claims)
        assert resp["statusCode"] == 202
        assert resp["body"]["data"]["plan"]["wouldPark"] is True

    def test_a_blocked_entry_is_refused_rather_than_becoming_a_job(
        self, invoke, claims, monkeypatch
    ):
        # A later change changed this assertion's expectation. A blocked entry no longer
        # creates a job that can only ever fail — the gate is reported as a refusal at
        # submission. The plan is still inspectable through *preview*, which is
        # the surface whose whole job is showing what would happen.
        monkeypatch.setenv("PLATFORM_VERSION", "1.0.0")
        _seed_package(min_platform_version="99.0.0")
        resp = _submit(invoke, claims)
        assert resp["statusCode"] == 422
        assert resp["body"]["error"]["code"] == "TEMPLATE-012"
        assert _items() == []


class TestSecretFreeVariables:
    def test_a_credential_shaped_variable_value_is_refused(self, invoke, claims):
        # Variables are persisted verbatim in run_parameters and shown on the job for
        # audit — a token accepted here becomes a durable secret in a place nobody
        # treats as a secret store.
        _seed_package(variables=[{"name": "token"}])
        resp = _submit(invoke, claims, body={"variables": {"token": "xoxb-1234567890abcdef"}})
        assert resp["statusCode"] == 400
        assert resp["body"]["error"]["code"] == "TEMPLATE-004"

    def test_the_refusal_does_not_echo_the_secret(self, invoke, claims):
        _seed_package(variables=[{"name": "token"}])
        resp = _submit(invoke, claims, body={"variables": {"token": "xoxb-1234567890abcdef"}})
        assert "xoxb-1234567890abcdef" not in str(resp["body"])
        assert "slack_token" in resp["body"]["error"]["message"]

    def test_a_refused_submission_creates_no_job_and_consumes_no_slot(self, invoke, claims):
        _seed_package(variables=[{"name": "token"}])
        _submit(invoke, claims, body={"variables": {"token": "xoxb-1234567890abcdef"}})
        assert _items() == []

    def test_an_ordinary_value_is_accepted(self, invoke, claims):
        _seed_package(variables=[{"name": "pipeline_name"}])
        resp = _submit(invoke, claims, body={"variables": {"pipeline_name": "demo"}})
        assert resp["statusCode"] == 202


@pytest.mark.usefixtures("independent_submissions")
class TestConcurrency:
    def test_the_counter_is_incremented_in_the_creating_transaction(self, invoke, claims):
        _seed_package()
        _submit(invoke, claims)
        control = next(i for i in _items() if i["SK"] == "IMPORTCONTROL")
        assert int(control["active_imports"]) == 1

    def test_the_eleventh_concurrent_submission_is_rate_limited(self, invoke, claims):
        _seed_package()
        for _ in range(10):
            assert _submit(invoke, claims)["statusCode"] == 202
        resp = _submit(invoke, claims)
        assert resp["statusCode"] == 429
        assert resp["body"]["error"]["code"] == "TEMPLATE-020"

    def test_the_rejected_submission_is_not_queued_and_leaves_no_job(self, invoke, claims):
        _seed_package()
        for _ in range(10):
            _submit(invoke, claims)
        _submit(invoke, claims)
        jobs = [i for i in _items() if i["SK"].startswith("IMPORTJOB#")]
        assert len(jobs) == 10

    def test_another_tenant_is_unaffected_by_a_busy_tenants_cap(self, invoke, claims):
        _seed_package()
        for _ in range(10):
            _submit(invoke, claims)
        other = invoke(
            "POST",
            PATH,
            claims=claims(tenant="t-2", permissions=PERMS),
            body={},
        )
        assert other["statusCode"] == 202


class TestNotFoundParity:
    def test_a_nonexistent_package_is_404(self, invoke, claims):
        resp = _submit(invoke, claims)
        assert resp["statusCode"] == 404
        assert resp["body"]["error"]["code"] == "TEMPLATE-001"

    def test_an_excluded_tenant_gets_the_same_answer(self, invoke, claims):
        from domain.models import TenantAvailability

        _seed_package(targeting=TenantAvailability(mode="deny_tenants", tenant_ids=[TENANT]))
        resp = _submit(invoke, claims)
        assert resp["statusCode"] == 404
        assert resp["body"]["error"]["code"] == "TEMPLATE-001"

    def test_a_refused_submission_consumes_no_concurrency_slot(self, invoke, claims):
        # A 404 that still burned a slot would let an attacker exhaust a tenant's
        # import capacity by probing ids.
        _submit(invoke, claims)
        assert _items() == []

    def test_a_missing_version_is_404_template_002(self, invoke, claims):
        _seed_package()
        resp = _submit(invoke, claims, path="/templates/packages/pkg-1/releases/9.9.9/import")
        assert resp["statusCode"] == 404
        assert resp["body"]["error"]["code"] == "TEMPLATE-002"


class TestAuthorization:
    def test_submission_requires_the_import_permission(self, invoke, claims):
        _seed_package()
        resp = invoke(
            "POST",
            PATH,
            claims=claims(tenant=TENANT, permissions="templates:read"),
            body={},
        )
        assert resp["statusCode"] == 403
        assert resp["body"]["error"]["code"] == "TEMPLATE-003"

    def test_an_unauthorized_caller_creates_no_job(self, invoke, claims):
        _seed_package()
        invoke("POST", PATH, claims=claims(tenant=TENANT, permissions=""), body={})
        assert _items() == []


# ---------------------------------------------------------------------------
# The machine start, the other two planes, and the job read
# ---------------------------------------------------------------------------


@pytest.fixture
def started(monkeypatch):
    """Capture ``orchestrator.start_import`` calls and return a fake execution ARN."""
    from infra import orchestrator

    calls: list[dict] = []

    def _start(*, tenant_id, job_id):
        calls.append({"tenant_id": tenant_id, "job_id": job_id})
        return f"arn:aws:states:us-east-1:123456789012:execution:m:import-{job_id}"

    monkeypatch.setattr(orchestrator, "start_import", _start)
    return calls


class TestExecutionStart:
    def test_submission_starts_the_import_machine(self, invoke, claims, started):
        _seed_package()
        job_id = _submit(invoke, claims)["body"]["data"]["jobId"]
        assert [c["job_id"] for c in started] == [job_id]

    def test_the_start_input_carries_two_references_and_nothing_else(self, invoke, claims, started):
        # SFN caps task/execution payloads at 256 KiB, tighter than the item
        # budget, and execution history is not a place variable values accumulate.
        # Two ids is the whole payload — the plan, the levels, the resource ids and
        # the variables all live on the job item and are read by the plan task, so no
        # fact travels twice.
        _seed_package()
        _submit(invoke, claims, body={"variables": {"pipeline_name": "demo"}})
        assert set(started[0]) == {"tenant_id", "job_id"}

    def test_the_execution_arn_is_recorded_on_the_job(self, invoke, claims, started):
        _seed_package()
        data = _submit(invoke, claims)["body"]["data"]
        row = next(i for i in _items() if i["SK"].startswith("IMPORTJOB#"))
        assert row["active_execution_arn"].endswith(f"import-{data['jobId']}")

    def test_a_failed_start_still_leaves_an_addressable_job(self, invoke, claims, monkeypatch):
        # The job is durable before the execution exists. A start failure must not
        # lose the submission the user just made.
        from infra import orchestrator

        monkeypatch.setattr(orchestrator, "start_import", lambda **_kwargs: None)
        _seed_package()
        resp = _submit(invoke, claims)
        assert resp["statusCode"] == 202
        assert resp["body"]["data"]["jobId"]
        assert len([i for i in _items() if i["SK"].startswith("IMPORTJOB#")]) == 1

    def test_the_api_never_reads_the_state_machine_back(self, invoke, claims, started):
        # No read path may call DescribeExecution. Asserted on the source,
        # because a read added later would pass every behavioural test.
        from pathlib import Path

        import infra.orchestrator as orch_mod

        source = Path(orch_mod.__file__).read_text()
        assert "describe_execution" not in source
        assert "get_execution_history" not in source


class TestOtherPlanes:
    def test_a_standalone_resource_submits_a_job(self, invoke, claims, started):
        _seed_standalone(variables=[{"name": "tone", "default": "neutral"}])
        resp = invoke(
            "POST",
            "/templates/resources/res-solo/releases/1.0.0/import",
            claims=claims(tenant=TENANT, permissions=PERMS),
            body={},
        )
        assert resp["statusCode"] == 202
        assert resp["body"]["data"]["plan"]["entry"]["plane"] == "resource"

    def test_an_internal_template_submits_a_job_at_the_former_shim_path(
        self, invoke, claims, started
    ):
        # The path that used to synchronously invoke the pipelines Lambda with
        # fabricated claims now creates an ordinary job.
        _seed_internal()
        resp = invoke(
            "POST",
            "/templates/tpl-1/versions/1.0.0/import",
            claims=claims(tenant=TENANT, permissions=PERMS),
            body={},
        )
        assert resp["statusCode"] == 202
        assert resp["body"]["data"]["jobId"]
        assert resp["body"]["data"]["plan"]["entry"]["plane"] == "internal_template"

    def test_the_former_shim_path_no_longer_returns_a_pipeline_id(self, invoke, claims, started):
        _seed_internal()
        data = invoke(
            "POST",
            "/templates/tpl-1/versions/1.0.0/import",
            claims=claims(tenant=TENANT, permissions=PERMS),
            body={},
        )["body"]["data"]
        assert "pipelineId" not in data
        assert "pipeline_id" not in data

    def test_all_three_planes_share_the_same_job_shape(self, invoke, claims, started):
        _seed_package()
        _seed_standalone()
        _seed_internal()
        shapes = []
        for path in (
            "/templates/packages/pkg-1/releases/1.0.0/import",
            "/templates/resources/res-solo/releases/1.0.0/import",
            "/templates/tpl-1/versions/1.0.0/import",
        ):
            resp = invoke("POST", path, claims=claims(tenant=TENANT, permissions=PERMS), body={})
            assert resp["statusCode"] == 202, path
            shapes.append(set(resp["body"]["data"]))
        assert shapes[0] == shapes[1] == shapes[2]


class TestJobRead:
    def test_a_submitted_job_is_readable_at_its_location(self, invoke, claims, started):
        _seed_package()
        data = _submit(invoke, claims)["body"]["data"]
        resp = invoke(
            "GET",
            f"/templates/imports/{data['jobId']}",
            claims=claims(tenant=TENANT, permissions="templates:read"),
        )
        assert resp["statusCode"] == 200
        assert resp["body"]["data"]["jobId"] == data["jobId"]

    def test_the_read_carries_the_version_for_a_monotonic_client(self, invoke, claims, started):
        # The client discards any response whose version is lower than the one
        # it holds, which is what stops the surface moving backwards.
        _seed_package()
        job_id = _submit(invoke, claims)["body"]["data"]["jobId"]
        data = invoke(
            "GET",
            f"/templates/imports/{job_id}",
            claims=claims(tenant=TENANT, permissions="templates:read"),
        )["body"]["data"]
        assert isinstance(data["version"], int)
        assert data["settled"] is False

    def test_the_task_token_never_appears_in_a_job_read(self, invoke, claims, started):
        _seed_package()
        job_id = _submit(invoke, claims)["body"]["data"]["jobId"]
        body = invoke(
            "GET",
            f"/templates/imports/{job_id}",
            claims=claims(tenant=TENANT, permissions="templates:read"),
        )["body"]
        assert "taskToken" not in str(body)
        assert "task_token" not in str(body)

    def test_a_missing_job_is_404_template_021(self, invoke, claims):
        resp = invoke(
            "GET",
            "/templates/imports/nope",
            claims=claims(tenant=TENANT, permissions="templates:read"),
        )
        assert resp["statusCode"] == 404
        assert resp["body"]["error"]["code"] == "TEMPLATE-021"

    def test_another_tenants_job_is_unreachable(self, invoke, claims, started):
        _seed_package()
        job_id = _submit(invoke, claims)["body"]["data"]["jobId"]
        resp = invoke(
            "GET",
            f"/templates/imports/{job_id}",
            claims=claims(tenant="t-other", permissions="templates:read"),
        )
        # Not-found rather than forbidden: it is unreachable by key shape, and saying
        # "forbidden" would confirm the job exists.
        assert resp["statusCode"] == 404

    def test_reading_a_job_requires_read_permission(self, invoke, claims, started):
        _seed_package()
        job_id = _submit(invoke, claims)["body"]["data"]["jobId"]
        resp = invoke(
            "GET",
            f"/templates/imports/{job_id}",
            claims=claims(tenant=TENANT, permissions=""),
        )
        assert resp["statusCode"] == 403
