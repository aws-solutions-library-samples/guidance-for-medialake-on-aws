"""Tests for resuming a parked job when bindings are submitted.

The property the whole story rests on is a negative: **there is no second job**. So the
assertions are about sameness — one job id, one plan, one set of run parameters — and
about the credential that makes it possible being handled as the bearer token it is.
"""

from __future__ import annotations

import deps
import pytest
from domain.import_state import JobState
from domain.manifests import IntegrationBindingDecl, NodeRequirementDecl
from domain.models import (
    Package,
    PackageRelease,
    ResolvedResource,
    StandaloneResourceRecord,
    StandaloneResourceRoot,
)

IMPORT = "templates:import"
READ = "templates:read"
TENANT = "t-1"


def _requirement(logical_node_ref="node.notify", ref="slack", required=True):
    return NodeRequirementDecl(
        logical_node_ref=logical_node_ref,
        node_type="slack-post",
        version_range="^1.0.0",
        integration_bindings=[
            IntegrationBindingDecl(ref=ref, provider="slack", auth_type="oauth2", required=required)
        ],
    )


def _seed(*, node_requirements=None):
    repo = deps.repo()
    repo.put_package(Package(package_id="pkg-1", name="Suite", latest_release_version="1.0.0"))
    repo.put_standalone_root(
        StandaloneResourceRoot(
            standalone_resource_id="member",
            name="Member",
            kind="pipeline",
            latest_release_version="1.0.0",
        )
    )
    repo.put_standalone_release(
        StandaloneResourceRecord(
            standalone_resource_id="member",
            resource_version="1.0.0",
            name="Member",
            kind="pipeline",
            snapshot_s3_key="templates/m.json",
            checksum_sha256="feed",
        )
    )
    repo.put_package_release(
        PackageRelease(
            package_id="pkg-1",
            package_release_version="1.0.0",
            resolved_resources=[
                ResolvedResource(
                    resource_logical_id="app",
                    kind="pipeline",
                    standalone_resource_id="member",
                    resource_version="1.0.0",
                )
            ],
            node_requirements=list(node_requirements or [_requirement()]),
        )
    )


@pytest.fixture(autouse=True)
def _no_step_functions(monkeypatch):
    """No real Step Functions. Records what the callback custodian was asked to do."""
    import infra.orchestrator as orchestrator
    import infra.sfn_callback as callback

    calls: dict[str, list] = {"resume": [], "fail": []}
    monkeypatch.setattr(orchestrator, "start_import", lambda **_: "arn:exec:1")
    monkeypatch.setattr(orchestrator, "stop_execution", lambda *a, **k: None)
    monkeypatch.setattr(
        callback,
        "resume_waiting_task",
        lambda **kw: calls["resume"].append(kw),
    )
    monkeypatch.setattr(callback, "fail_waiting_task", lambda **kw: calls["fail"].append(kw))
    return calls


def _park(invoke, claims, *, bindings=None):
    """Submit, run the plan phase, and return the parked job id."""
    job_id = invoke(
        "POST",
        "/templates/packages/pkg-1/releases/1.0.0/import",
        claims=claims(tenant=TENANT, permissions=IMPORT),
        body={"bindings": bindings or {}},
    )["body"]["data"]["jobId"]
    import templates.workers.import_task.handler as task

    task._plan(TENANT, job_id)
    return job_id


def _issue_token(job_id, token="tok-1"):
    """What the waiting state's own invocation does."""
    import templates.workers.import_task.handler as task

    return task._park(TENANT, job_id, token)


class TestResume:
    def test_submitting_bindings_resumes_the_same_job(
        self, invoke, templates_backend, claims, _no_step_functions
    ) -> None:
        _seed()
        job_id = _park(invoke, claims)
        _issue_token(job_id)

        resp = invoke(
            "POST",
            f"/templates/imports/{job_id}/bindings",
            claims=claims(tenant=TENANT, permissions=IMPORT),
            body={"bindings": {"node.notify::slack": "int-1"}},
        )
        assert resp["statusCode"] == 202, resp["body"]
        # The same job id — no restart, no second job.
        assert resp["body"]["data"]["jobId"] == job_id
        assert resp["body"]["data"]["state"] == JobState.IN_PROGRESS.value
        # And the *same execution* was handed its callback back.
        assert _no_step_functions["resume"] == [{"task_token": "tok-1", "job_id": job_id}]

    def test_the_plan_and_run_parameters_are_unchanged(
        self, invoke, templates_backend, claims
    ) -> None:
        _seed()
        job_id = _park(invoke, claims)
        before = deps.imports_repo().get_job(TENANT, job_id).run_parameters
        _issue_token(job_id)
        invoke(
            "POST",
            f"/templates/imports/{job_id}/bindings",
            claims=claims(tenant=TENANT, permissions=IMPORT),
            body={"bindings": {"node.notify::slack": "int-1"}},
        )
        after = deps.imports_repo().get_job(TENANT, job_id).run_parameters
        # Only `bindings` moved. The plan, the variables, the entry and the actor
        # permissions are the audit answer to "what did this import run with".
        assert after.plan == before.plan
        assert after.variables == before.variables
        assert after.entry == before.entry
        assert after.actor_permissions == before.actor_permissions
        # Stored in one canonical shape rather than whatever the client happened to send,
        # so every later reader — the plan phase, the body injector, the activation gate —
        # sees the same thing.
        assert after.bindings == {"node.notify::slack": {"integration_id": "int-1"}}

    def test_only_one_job_exists_afterwards(self, invoke, templates_backend, claims) -> None:
        _seed()
        job_id = _park(invoke, claims)
        _issue_token(job_id)
        invoke(
            "POST",
            f"/templates/imports/{job_id}/bindings",
            claims=claims(tenant=TENANT, permissions=IMPORT),
            body={"bindings": {"node.notify::slack": "int-1"}},
        )
        jobs, _ = deps.imports_repo().list_jobs(TENANT)
        assert [j.job_id for j in jobs] == [job_id]

    def test_answers_accumulate_across_submissions(self, invoke, templates_backend, claims) -> None:
        # A submission that resolves *some* requirements must not be lost. The user picks
        # up where they left off rather than re-entering everything.
        _seed(node_requirements=[_requirement("node.a"), _requirement("node.b")])
        job_id = _park(invoke, claims)
        _issue_token(job_id)

        first = invoke(
            "POST",
            f"/templates/imports/{job_id}/bindings",
            claims=claims(tenant=TENANT, permissions=IMPORT),
            body={"bindings": {"node.a::slack": "int-1"}},
        )
        assert first["statusCode"] == 422
        assert first["body"]["error"]["code"] == "TEMPLATE-014"
        assert "node.b::slack" in first["body"]["error"]["message"]
        # Still parked, and the accepted half survived.
        job = deps.imports_repo().get_job(TENANT, job_id)
        assert job.state == JobState.AWAITING_BINDINGS.value
        assert job.run_parameters.bindings == {"node.a::slack": {"integration_id": "int-1"}}

        second = invoke(
            "POST",
            f"/templates/imports/{job_id}/bindings",
            claims=claims(tenant=TENANT, permissions=IMPORT),
            body={"bindings": {"node.b::slack": "int-2"}},
        )
        assert second["statusCode"] == 202, second["body"]
        assert deps.imports_repo().get_job(TENANT, job_id).run_parameters.bindings == {
            "node.a::slack": {"integration_id": "int-1"},
            "node.b::slack": {"integration_id": "int-2"},
        }

    def test_bindings_cannot_be_submitted_to_a_job_that_is_not_parked(
        self, invoke, templates_backend, claims
    ) -> None:
        _seed(node_requirements=[_requirement(required=False)])
        job_id = invoke(
            "POST",
            "/templates/packages/pkg-1/releases/1.0.0/import",
            claims=claims(tenant=TENANT, permissions=IMPORT),
            body={},
        )["body"]["data"]["jobId"]
        resp = invoke(
            "POST",
            f"/templates/imports/{job_id}/bindings",
            claims=claims(tenant=TENANT, permissions=IMPORT),
            body={"bindings": {}},
        )
        assert resp["statusCode"] == 409
        assert resp["body"]["error"]["code"] == "TEMPLATE-023"

    def test_a_second_submission_loses_the_race(self, invoke, templates_backend, claims) -> None:
        # The lock is claimed in the same conditional write as the transition, so a
        # concurrent resume cannot advance the execution twice.
        _seed()
        job_id = _park(invoke, claims)
        _issue_token(job_id)
        body = {"bindings": {"node.notify::slack": "int-1"}}
        first = invoke(
            "POST",
            f"/templates/imports/{job_id}/bindings",
            claims=claims(tenant=TENANT, permissions=IMPORT),
            body=body,
        )
        assert first["statusCode"] == 202
        second = invoke(
            "POST",
            f"/templates/imports/{job_id}/bindings",
            claims=claims(tenant=TENANT, permissions=IMPORT),
            body=body,
        )
        assert second["statusCode"] == 409


class TestTheCredential:
    def test_the_token_is_persisted_only_on_the_job_item(
        self, invoke, templates_backend, claims
    ) -> None:
        _seed()
        job_id = _park(invoke, claims)
        _issue_token(job_id, "tok-secret")
        raw = deps.imports_repo().table.get_item(
            Key={"PK": f"TENANT#{TENANT}", "SK": f"IMPORTJOB#{job_id}"}, ConsistentRead=True
        )["Item"]
        assert raw["task_token"] == "tok-secret"

    def test_the_token_never_reaches_an_api_response(
        self, invoke, templates_backend, claims
    ) -> None:
        import json

        _seed()
        job_id = _park(invoke, claims)
        _issue_token(job_id, "tok-secret")
        detail = invoke(
            "GET", f"/templates/imports/{job_id}", claims=claims(tenant=TENANT, permissions=READ)
        )
        assert "tok-secret" not in json.dumps(detail["body"])
        listing = invoke(
            "GET", "/templates/imports", claims=claims(tenant=TENANT, permissions=READ)
        )
        assert "tok-secret" not in json.dumps(listing["body"])

    def test_the_transition_out_of_the_park_clears_the_token(
        self, invoke, templates_backend, claims
    ) -> None:
        # A token left behind is a live callback against a job nobody will resume.
        _seed()
        job_id = _park(invoke, claims)
        _issue_token(job_id)
        invoke(
            "POST",
            f"/templates/imports/{job_id}/bindings",
            claims=claims(tenant=TENANT, permissions=IMPORT),
            body={"bindings": {"node.notify::slack": "int-1"}},
        )
        assert deps.imports_repo().get_job(TENANT, job_id).task_token is None

    def test_a_token_is_refused_on_a_job_that_is_no_longer_parked(
        self, invoke, templates_backend, claims
    ) -> None:
        # Two guards, asserted together, because between a late park invocation and a
        # resumed-after-cancel import there is nothing else.
        from domain.errors import JobStateConflictError

        _seed()
        job_id = _park(invoke, claims)
        invoke(
            "POST",
            f"/templates/imports/{job_id}/cancel",
            claims=claims(tenant=TENANT, permissions=IMPORT),
        )
        # The task declines to store it at all...
        assert _issue_token(job_id)["parked"] is False
        assert deps.imports_repo().get_job(TENANT, job_id).task_token is None
        # ...and the write itself refuses, so the guard does not depend on the caller.
        with pytest.raises(JobStateConflictError):
            deps.imports_repo().set_task_token(
                tenant_id=TENANT, job_id=job_id, task_token="tok-late"
            )

    def test_cancelling_a_parked_job_ends_the_park(
        self, invoke, templates_backend, claims, _no_step_functions
    ) -> None:
        # A parked job is *waiting*, not running: stopping the execution would leave the
        # callback dangling until the machine's own timeout.
        _seed()
        job_id = _park(invoke, claims)
        _issue_token(job_id, "tok-1")
        invoke(
            "POST",
            f"/templates/imports/{job_id}/cancel",
            claims=claims(tenant=TENANT, permissions=IMPORT),
        )
        assert _no_step_functions["fail"] and _no_step_functions["fail"][0]["job_id"] == job_id


class TestParkExpiry:
    def test_a_park_that_created_nothing_expires_to_failed(
        self, invoke, templates_backend, claims
    ) -> None:
        _seed()
        job_id = _park(invoke, claims)
        _issue_token(job_id)
        import templates.workers.import_task.handler as task

        result = task._park_expired(TENANT, job_id)
        assert result["state"] == JobState.FAILED.value

    def test_a_park_that_created_something_expires_to_partial_failed(
        self, invoke, templates_backend, claims
    ) -> None:
        # The difference decides whether the user is offered a rollback. Assuming
        # `failed` would deny cleanup for real debris.
        _seed()
        job_id = _park(invoke, claims)
        repo = deps.imports_repo()
        repo.set_resource_state(
            tenant_id=TENANT,
            job_id=job_id,
            resource_logical_id="app",
            create_status="created",
            runtime_resource_id="pipe-1",
        )
        _issue_token(job_id)
        import templates.workers.import_task.handler as task

        assert task._park_expired(TENANT, job_id)["state"] == JobState.PARTIAL_FAILED.value

    def test_expiry_discards_the_credential_and_releases_the_slot(
        self, invoke, templates_backend, claims
    ) -> None:
        _seed()
        job_id = _park(invoke, claims)
        _issue_token(job_id)
        assert deps.imports_repo().active_import_count(TENANT) == 1
        import templates.workers.import_task.handler as task

        task._park_expired(TENANT, job_id)
        job = deps.imports_repo().get_job(TENANT, job_id)
        assert job.task_token is None
        assert job.terminal is True
        assert deps.imports_repo().active_import_count(TENANT) == 0

    def test_expiry_is_a_no_op_when_cancel_got_there_first(
        self, invoke, templates_backend, claims
    ) -> None:
        _seed()
        job_id = _park(invoke, claims)
        invoke(
            "POST",
            f"/templates/imports/{job_id}/cancel",
            claims=claims(tenant=TENANT, permissions=IMPORT),
        )
        import templates.workers.import_task.handler as task

        result = task._park_expired(TENANT, job_id)
        assert result["already_terminal"] is True
        assert result["state"] == JobState.CANCELLED.value

    def test_a_resume_against_a_dead_park_is_a_client_error(
        self, invoke, templates_backend, claims, monkeypatch
    ) -> None:
        # AC: it fails with the park-expired code rather than a server error — and the
        # job is settled rather than left `in_progress` behind a callback nobody answers.
        import infra.sfn_callback as callback
        from domain.errors import ParkExpiredError

        _seed()
        job_id = _park(invoke, claims)
        _issue_token(job_id)
        monkeypatch.setattr(
            callback,
            "resume_waiting_task",
            lambda **_: (_ for _ in ()).throw(ParkExpiredError("the park has ended")),
        )
        resp = invoke(
            "POST",
            f"/templates/imports/{job_id}/bindings",
            claims=claims(tenant=TENANT, permissions=IMPORT),
            body={"bindings": {"node.notify::slack": "int-1"}},
        )
        assert resp["statusCode"] == 409
        assert resp["body"]["error"]["code"] == "TEMPLATE-026"
        assert deps.imports_repo().get_job(TENANT, job_id).terminal is True


class TestBindingsReachTheCreatedResource:
    def test_the_chosen_integration_lands_on_the_node_that_asked_for_it(self) -> None:
        # Without this the epic is decorative: the user resolves every binding and the
        # resource still arrives naming a ref with no account behind it.
        from domain.bindings import inject_bindings, resolve_requirements

        body = {
            "nodes": [
                {"id": "notify", "type": "slack-post", "integration_ref": "slack"},
                {"id": "other", "type": "noop"},
            ]
        }
        rows = resolve_requirements(
            [
                {
                    "logical_node_ref": "app:nodes.notify",
                    "node_type": "slack-post",
                    "ref": "slack",
                    "provider": "slack",
                    "auth_type": "oauth2",
                    "required": True,
                }
            ],
            {"app:nodes.notify::slack": "int-9"},
        )
        injected = inject_bindings(body, "app", rows)
        assert injected["nodes"][0]["integration_id"] == "int-9"
        # The declaration stays: it is what a later re-resolution matches on, and a
        # resource that dropped it could not explain itself.
        assert injected["nodes"][0]["integration_ref"] == "slack"
        assert "integration_id" not in injected["nodes"][1]

    def test_a_requirement_for_another_resource_is_not_applied(self) -> None:
        from domain.bindings import inject_bindings, resolve_requirements

        body = {"nodes": [{"id": "notify", "integration_ref": "slack"}]}
        rows = resolve_requirements(
            [
                {
                    "logical_node_ref": "other:nodes.notify",
                    "node_type": "slack-post",
                    "ref": "slack",
                    "provider": "slack",
                    "auth_type": "oauth2",
                    "required": True,
                }
            ],
            {"other:nodes.notify::slack": "int-9"},
        )
        assert "integration_id" not in inject_bindings(body, "app", rows)["nodes"][0]

    def test_an_unanswered_ref_is_left_alone(self) -> None:
        from domain.bindings import inject_bindings, resolve_requirements

        body = {"nodes": [{"id": "notify", "integration_ref": "slack"}]}
        rows = resolve_requirements(
            [
                {
                    "logical_node_ref": "app:nodes.notify",
                    "node_type": "slack-post",
                    "ref": "slack",
                    "provider": "slack",
                    "auth_type": "oauth2",
                    "required": False,
                }
            ]
        )
        # Writing an empty id would look like a resolved binding to whatever reads next.
        assert "integration_id" not in inject_bindings(body, "app", rows)["nodes"][0]

    def test_two_nodes_can_be_pointed_at_different_accounts(self) -> None:
        from domain.bindings import inject_bindings, resolve_requirements

        body = {
            "nodes": [
                {"id": "a", "integration_ref": "slack"},
                {"id": "b", "integration_ref": "slack"},
            ]
        }
        declared = [
            {
                "logical_node_ref": f"app:nodes.{node}",
                "node_type": "slack-post",
                "ref": "slack",
                "provider": "slack",
                "auth_type": "oauth2",
                "required": True,
            }
            for node in ("a", "b")
        ]
        rows = resolve_requirements(
            declared, {"app:nodes.a::slack": "int-a", "app:nodes.b::slack": "int-b"}
        )
        injected = inject_bindings(body, "app", rows)
        assert injected["nodes"][0]["integration_id"] == "int-a"
        assert injected["nodes"][1]["integration_id"] == "int-b"

    def test_a_body_without_nodes_is_returned_untouched(self) -> None:
        from domain.bindings import inject_bindings

        assert inject_bindings({"prompt": "hello"}, "app", ()) == {"prompt": "hello"}
        assert inject_bindings("a string", "app", ()) == "a string"
