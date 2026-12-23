# ruff: noqa: F811 — `task_env` is a fixture imported from the import-task suite
"""An import asks for the models it needs first, and turns a pipeline on once they are ready.

The job asks the Models Service for every model in the frozen plan before it creates
anything (``ensure_models``). Resources that need no model behave as before. A resource
that needs a model still being installed is created and held off; the job checks every
30 seconds (``check_models``) and, once nothing is waiting, a second pass activates what
it held back. A model that fails, or is not ready within the limit, fails the import and
leaves the resources that need it off (``TEMPLATE-037``).
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from tests.templates.workers.test_import_task import (
    TENANT,  # noqa: F401
    _invoke,
    task_env,  # noqa: F401 — fixture
)
from tests.templates.workers.test_shared_installations import _job, _shared_plan

SAT = "sat-3l-sm-onnx"
WESPEAKER = "wespeaker-voxceleb-resnet34-lm-onnx"
RANGE = ">=1.0.0 <2.0.0"


class _ModelsService:
    """The Models Service side of ``POST /models/runtime/requirements``.

    ``request`` is what a real request answers per model; ``checks`` is a queue of what
    successive dry runs answer (the last one repeats). ``down`` makes every call fail.
    """

    def __init__(self, request=None, checks=None, *, down=False) -> None:
        self.request = dict(request or {})
        self.checks = {m: list(v) for m, v in (checks or {}).items()}
        self.down = down
        self.calls: list[tuple[str, tuple[tuple[str, str], ...], bool]] = []

    def __call__(self, *, actor, requirements, dry_run=False):
        self.calls.append((actor.user_id, tuple(requirements), dry_run))
        if self.down:
            return None
        out = {}
        for model_id, _range in requirements:
            if dry_run:
                queue = self.checks.get(model_id) or ["met"]
                action = queue.pop(0) if len(queue) > 1 else queue[0]
            else:
                action = self.request.get(model_id, "install")
            out[model_id] = {"action": action, "version": "1.0.0", "installation_id": "i-1"}
        return out


def _plan(models_by_row=None, *, rows=(("app", "pipelines", "res-app", "create"),)):
    """A plan doc whose rows say which models each resource needs, merged per model."""
    doc = _shared_plan(*rows)
    models_by_row = models_by_row if models_by_row is not None else {"app": [SAT]}
    for row in doc["resources"]:
        row["models"] = list(models_by_row.get(row["resource_logical_id"], []))
    needed: dict[str, list[str]] = {}
    for lid, models in models_by_row.items():
        for model in models:
            needed.setdefault(model, []).append(lid)
    doc["model_requirements"] = [
        {"model_id": m, "version_range": RANGE, "status": "install", "required_by": sorted(by)}
        for m, by in sorted(needed.items())
    ]
    return doc


def _get(env, job):
    return env["repo"].get_job(TENANT, job.job_id)


def _drive(env, job, *, checks=10, leases=True):
    """Run the machine's path: plan, models, create, activate, wait, second pass, finalize."""
    from templates.infra.installation_effects import take_leases

    if leases:
        take_leases(
            env["installations"],
            tenant_id=TENANT,
            job_id=job.job_id,
            plan_doc=job.run_parameters.plan,
        )
    _invoke(env, "plan", job)
    models = _invoke(env, "ensure_models", _get(env, job))
    rows = [r["resource_logical_id"] for r in job.run_parameters.plan["resources"]]
    for lid in rows:
        _invoke(env, "create", _get(env, job), resource_logical_id=lid)
    for lid in rows:
        _invoke(env, "activate", _get(env, job), resource_logical_id=lid, mode="import")
    if models["has_models"]:
        for _ in range(checks):
            models = _invoke(env, "check_models", _get(env, job))
            if not models["waiting"]:
                break
        for lid in rows:
            _invoke(env, "create", _get(env, job), resource_logical_id=lid, mode="models")
        for lid in rows:
            _invoke(env, "activate", _get(env, job), resource_logical_id=lid, mode="models")
    _invoke(env, "finalize", _get(env, job))
    return _get(env, job)


def _activated(env):
    return [a["resource_logical_id"] for a in env["destinations"].activates]


def test_a_ready_model_lets_the_pipeline_turn_on_at_once(task_env) -> None:
    models = _ModelsService(request={SAT: "met"})
    task_env["destinations"].ensure_runtime_models = models

    done = _drive(task_env, _job(task_env, _plan()))

    assert done.state == "completed"
    assert done.resource_states["app"]["activated"] is True
    assert done.model_states[SAT]["state"] == "ready"
    # One request, as the importing user, and no check once nothing waits.
    assert models.calls == [("u-1", ((SAT, RANGE),), False)]
    installation = task_env["installations"].get_installation(TENANT, "package", "pkg-a")
    assert [(m["model_id"], m["state"]) for m in installation.models] == [(SAT, "ready")]


def test_a_model_still_installing_holds_the_pipeline_until_it_is_ready(task_env) -> None:
    models = _ModelsService(request={SAT: "install"}, checks={SAT: ["pending", "met"]})
    task_env["destinations"].ensure_runtime_models = models
    job = _job(task_env, _plan())

    from templates.infra.installation_effects import take_leases

    take_leases(
        task_env["installations"],
        tenant_id=TENANT,
        job_id=job.job_id,
        plan_doc=job.run_parameters.plan,
    )
    _invoke(task_env, "plan", job)
    assert _invoke(task_env, "ensure_models", _get(task_env, job))["waiting"] is True
    _invoke(task_env, "create", _get(task_env, job), resource_logical_id="app")
    _invoke(task_env, "activate", _get(task_env, job), resource_logical_id="app", mode="import")
    held = _get(task_env, job).resource_states["app"]
    assert held["create_status"] == "created_inactive"
    assert held["waiting_for_models"] == [SAT]
    assert _activated(task_env) == []

    assert _invoke(task_env, "check_models", _get(task_env, job))["waiting"] is True
    assert _get(task_env, job).models_wait_started_at
    assert _invoke(task_env, "check_models", _get(task_env, job))["waiting"] is False
    _invoke(task_env, "activate", _get(task_env, job), resource_logical_id="app", mode="models")
    _invoke(task_env, "finalize", _get(task_env, job))

    done = _get(task_env, job)
    assert done.state == "completed"
    row = done.resource_states["app"]
    assert (row["create_status"], row["activated"]) == ("created", True)
    assert "waiting_for_models" not in row
    assert [dry for _, _, dry in models.calls] == [False, True, True]


def test_a_resource_that_needs_no_model_turns_on_while_another_waits(task_env) -> None:
    task_env["destinations"].ensure_runtime_models = _ModelsService(
        request={SAT: "install"}, checks={SAT: ["met"]}
    )
    plan = _plan(
        {"app": [SAT]},
        rows=(("app", "pipelines", "res-app", "create"), ("p", "prompts", "res-p", "create")),
    )
    job = _job(task_env, plan)
    from templates.infra.installation_effects import take_leases

    take_leases(task_env["installations"], tenant_id=TENANT, job_id=job.job_id, plan_doc=plan)
    _invoke(task_env, "plan", job)
    _invoke(task_env, "ensure_models", _get(task_env, job))
    for lid in ("app", "p"):
        _invoke(task_env, "create", _get(task_env, job), resource_logical_id=lid)
        _invoke(task_env, "activate", _get(task_env, job), resource_logical_id=lid, mode="import")
    assert _activated(task_env) == ["p"]


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        ("admin_required", "admin_required"),
        ("unavailable", "unavailable"),
        ("waiting", "needs_repair"),
        ("refused", "refused"),
    ],
)
def test_a_model_that_cannot_be_installed_fails_the_import_and_keeps_it_off(
    task_env, answer, reason
) -> None:
    models = _ModelsService(request={SAT: answer})
    task_env["destinations"].ensure_runtime_models = models

    done = _drive(task_env, _job(task_env, _plan()))

    assert done.state == "partial_failed"
    row = done.resource_states["app"]
    assert (row["create_status"], row["error_code"]) == ("created_inactive", "TEMPLATE-037")
    assert SAT in row["error_message"]
    assert done.model_states[SAT]["reason"] == reason
    assert _activated(task_env) == []
    # No wait for an answer waiting cannot change.
    assert [dry for _, _, dry in models.calls] == [False]

    from templates.domain.import_state import available_actions

    offered = available_actions(
        state=done.state,
        resource_states=done.resource_states,
        active_action=done.active_action,
        in_flight_tasks=done.in_flight_tasks,
        kind=done.kind,
    )
    assert {"retry", "rollback"} <= set(offered)


def test_a_model_not_ready_in_time_fails_the_import(task_env) -> None:
    task_env["destinations"].ensure_runtime_models = _ModelsService(
        request={SAT: "install"}, checks={SAT: ["pending"]}
    )
    job = _job(task_env, _plan())
    from templates.infra.installation_effects import take_leases

    take_leases(
        task_env["installations"],
        tenant_id=TENANT,
        job_id=job.job_id,
        plan_doc=job.run_parameters.plan,
    )
    _invoke(task_env, "plan", job)
    _invoke(task_env, "ensure_models", _get(task_env, job))
    current = _get(task_env, job)
    task_env["repo"].set_model_states(
        tenant_id=TENANT,
        job_id=job.job_id,
        model_states=current.model_states,
        wait_started_at="2026-01-01T00:00:00Z",
    )
    result = _invoke(task_env, "check_models", _get(task_env, job))
    assert result["waiting"] is False
    assert _get(task_env, job).model_states[SAT]["reason"] == "timed_out"


def test_a_failed_check_keeps_the_model_waiting(task_env) -> None:
    models = _ModelsService(request={SAT: "install"})
    task_env["destinations"].ensure_runtime_models = models
    job = _job(task_env, _plan())
    _invoke(task_env, "plan", job)
    _invoke(task_env, "ensure_models", _get(task_env, job))
    models.down = True
    assert _invoke(task_env, "check_models", _get(task_env, job))["waiting"] is True
    assert _get(task_env, job).model_states[SAT]["state"] == "waiting"


def test_an_unreachable_models_service_is_retried_then_every_model_fails(task_env) -> None:
    from templates.workers.import_task.handler import TransientDestinationError

    task_env["destinations"].ensure_runtime_models = _ModelsService(down=True)
    job = _job(task_env, _plan())
    _invoke(task_env, "plan", job)
    with pytest.raises(TransientDestinationError):
        _invoke(task_env, "ensure_models", _get(task_env, job))
    result = _invoke(task_env, "ensure_models_failed", _get(task_env, job))
    assert (result["has_models"], result["waiting"], result["failed"]) == (True, False, [SAT])
    assert _get(task_env, job).model_states[SAT]["reason"] == "unreachable"


def test_a_plan_with_no_models_asks_nothing(task_env) -> None:
    models = _ModelsService()
    task_env["destinations"].ensure_runtime_models = models
    done = _drive(task_env, _job(task_env, _plan({})))
    assert done.state == "completed"
    assert models.calls == []
    assert done.model_states == {}


def test_retry_asks_again_and_turns_the_pipeline_on(task_env) -> None:
    models = _ModelsService(request={SAT: "unavailable"})
    task_env["destinations"].ensure_runtime_models = models
    done = _drive(task_env, _job(task_env, _plan()))
    assert done.state == "partial_failed"

    from templates.domain.import_state import retry_candidates

    assert retry_candidates(done.resource_states) == ("app",)
    # The model is repaired; a retry is a new execution over the same record.
    models.request[SAT] = "met"
    task_env["repo"].transition(
        tenant_id=TENANT,
        job_id=done.job_id,
        from_state="partial_failed",
        to_state="in_progress",
        expected_version=done.version,
    )
    # The held-back resource exists, so the retry takes no lease for it.
    again = _drive(task_env, done, leases=False)
    assert again.state == "completed"
    assert again.resource_states["app"]["activated"] is True
    assert "error_code" not in again.resource_states["app"]


def test_a_retry_that_waits_again_drops_the_old_model_failure(task_env) -> None:
    """Held again for a model being reinstalled, the row is waiting, not failed."""
    models = _ModelsService(request={SAT: "unavailable"})
    task_env["destinations"].ensure_runtime_models = models
    done = _drive(task_env, _job(task_env, _plan()))
    assert done.resource_states["app"]["error_code"] == "TEMPLATE-037"

    models.request[SAT] = "install"
    models.checks[SAT] = ["pending", "met"]
    task_env["repo"].transition(
        tenant_id=TENANT,
        job_id=done.job_id,
        from_state="partial_failed",
        to_state="in_progress",
        expected_version=done.version,
    )
    _invoke(task_env, "plan", _get(task_env, done))
    assert _invoke(task_env, "ensure_models", _get(task_env, done))["waiting"] is True
    _invoke(task_env, "create", _get(task_env, done), resource_logical_id="app")
    _invoke(task_env, "activate", _get(task_env, done), resource_logical_id="app", mode="import")

    held = _get(task_env, done).resource_states["app"]
    assert held["waiting_for_models"] == [SAT]
    assert "error_code" not in held
    assert "error_message" not in held


def test_an_upgrade_held_again_drops_the_old_model_failure() -> None:
    from templates.workers.import_task import handler as task

    repo = _RecordingRepo()
    job = _update_job({SAT: {"state": "waiting"}})
    job.resource_states["app"].update(error_code="TEMPLATE-037", error_message="old")
    task._defer_for_models(repo, job, "app")
    (write,) = repo.writes
    assert write.get("clear_error") is True


def test_a_hold_keeps_an_error_that_is_not_a_model_failure() -> None:
    from templates.workers.import_task import handler as task

    repo = _RecordingRepo()
    job = _update_job({SAT: {"state": "waiting"}})
    job.resource_states["app"].update(error_code="TEMPLATE-020", error_message="other")
    task._defer_for_models(repo, job, "app")
    (write,) = repo.writes
    assert not write.get("clear_error")


def _cancel(env, job):
    current = _get(env, job)
    env["repo"].transition(
        tenant_id=TENANT,
        job_id=job.job_id,
        from_state=current.state,
        to_state="cancelled",
        expected_version=current.version,
    )


def _held_job(env, models):
    """A job created, held off for SAT, and waiting: the state a cancel arrives in."""
    from templates.infra.installation_effects import take_leases

    env["destinations"].ensure_runtime_models = models
    job = _job(env, _plan())
    take_leases(
        env["installations"], tenant_id=TENANT, job_id=job.job_id, plan_doc=job.run_parameters.plan
    )
    _invoke(env, "plan", job)
    assert _invoke(env, "ensure_models", _get(env, job))["waiting"] is True
    _invoke(env, "create", _get(env, job), resource_logical_id="app")
    _invoke(env, "activate", _get(env, job), resource_logical_id="app", mode="import")
    return job


def test_a_cancel_stops_the_model_wait_and_keeps_the_pipeline_off(task_env) -> None:
    """Found live: after a cancel the wait went on, turned the pipeline on, and the run
    ended in a failed execution because finalize could not move a cancelled job."""
    models = _ModelsService(request={SAT: "install"}, checks={SAT: ["met"]})
    job = _held_job(task_env, models)
    _cancel(task_env, job)
    asked = len(models.calls)

    assert _invoke(task_env, "check_models", _get(task_env, job))["waiting"] is False
    assert len(models.calls) == asked  # stopped waiting: no more checks
    _invoke(task_env, "create", _get(task_env, job), resource_logical_id="app", mode="models")
    _invoke(task_env, "activate", _get(task_env, job), resource_logical_id="app", mode="models")
    assert _activated(task_env) == []

    result = _invoke(task_env, "finalize", _get(task_env, job))
    done = _get(task_env, job)
    assert (result["state"], done.state) == ("cancelled", "cancelled")
    row = done.resource_states["app"]
    assert row["create_status"] == "created_inactive"
    assert not row.get("activated")
    # The model keeps installing, so Retry is how the pipeline turns on later.
    from templates.domain.import_state import retry_candidates

    assert retry_candidates(done.resource_states) == ("app",)


def test_a_cancelled_import_creates_nothing_more(task_env) -> None:
    job = _job(task_env, _plan({}))
    _invoke(task_env, "plan", job)
    _cancel(task_env, job)
    result = _invoke(task_env, "create", _get(task_env, job), resource_logical_id="app")
    assert result["skipped_because"] == "cancelled"
    assert task_env["destinations"].creates == []


def test_finalize_of_a_cancelled_import_gives_its_leases_back(task_env) -> None:
    models = _ModelsService(request={SAT: "install"})
    job = _held_job(task_env, models)
    _cancel(task_env, job)
    _invoke(task_env, "finalize", _get(task_env, job))
    record = task_env["installations"].get_resource(TENANT, "pipeline:res-app")
    assert record is None or record.lease_job_id != job.job_id


def test_an_uninstall_asks_for_no_model(task_env) -> None:
    from templates.workers.import_task import handler as task

    job = SimpleNamespace(kind="uninstall", run_parameters=SimpleNamespace(plan=_plan()))
    assert task._wanted(job) == []


class _RecordingRepo:
    def __init__(self) -> None:
        self.writes: list[dict] = []

    def set_resource_state(self, **kwargs):
        self.writes.append(kwargs)


def _update_job(states, disposition="update"):
    from templates.domain.import_job import ImportJob, RunParameters, UpdateParameters

    plan = _plan()
    return ImportJob(
        job_id="j-1",
        tenant_id=TENANT,
        kind="update",
        state="in_progress",
        run_parameters=RunParameters(
            plan=plan,
            update=UpdateParameters(
                plan={"resources": [{"resource_logical_id": "app", "disposition": disposition}]}
            ),
        ),
        resource_states={"app": {"update_status": "pending"}},
        model_states=states,
    )


@pytest.mark.parametrize(
    ("state", "expect"),
    [("waiting", ("pending", None)), ("failed", ("failed", "TEMPLATE-037")), ("ready", None)],
)
def test_an_upgrade_waits_for_its_models_and_keeps_the_old_version(state, expect) -> None:
    from templates.workers.import_task import handler as task

    repo = _RecordingRepo()
    job = _update_job({SAT: {"state": state, "reason": "unavailable"}})
    result = task._defer_for_models(repo, job, "app")
    if expect is None:
        assert result is None
        assert repo.writes == []
        return
    (write,) = repo.writes
    assert (write["update_status"], write.get("error_code")) == expect
    assert result["skipped_because"] in {"waiting_for_models", "model_failed"}


def test_an_added_resource_is_not_deferred_it_is_held_at_activation() -> None:
    from templates.workers.import_task import handler as task

    repo = _RecordingRepo()
    job = _update_job({SAT: {"state": "waiting"}}, disposition="add")
    assert task._defer_for_models(repo, job, "app") is None
