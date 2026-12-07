# ruff: noqa: F811 — `task_env` is a fixture imported from the import-task suite
"""Installing a package installs the self-hosted models it requires (runtime-models).

On a fresh deployment every voice and diarization step of the news and live-source
packages failed ``MODEL_REMOVED`` until an operator installed six models by hand,
because a package's ``model_requirements`` were only reported. Finalize now asks the
Models Service for each requirement in the frozen plan and records the outcome in the
installation.
"""

from __future__ import annotations

from tests.templates.workers.test_import_task import (
    TENANT,  # noqa: F401
    task_env,  # noqa: F401 — fixture
)
from tests.templates.workers.test_shared_installations import _job, _run, _shared_plan

_REQUIREMENTS = [
    {"model_id": "wespeaker-voxceleb-resnet34-lm-onnx", "version_range": ">=1.0.0 <2.0.0"},
    {"model_id": "sat-3l-sm-onnx", "version_range": ">=1.0.0 <2.0.0"},
]


class _ModelsService:
    """The Models Service side of ``POST /models/runtime/requirements``: installs once."""

    def __init__(self, *, fail: set[str] | None = None) -> None:
        self.installed: dict[str, str] = {}
        self.calls: list[tuple[str, str, str]] = []
        self.fail = fail or set()

    def __call__(self, *, actor, model_id, version_range, dry_run=False):
        self.calls.append((actor.user_id, model_id, version_range))
        if model_id in self.fail:
            return {"action": "failed", "status_code": 403, "error": "FORBIDDEN"}
        if model_id in self.installed:
            return {"action": "pending", "version": "1.0.1", "installation_id": "i-1"}
        self.installed[model_id] = "1.0.1"
        return {
            "action": "install",
            "version": "1.0.1",
            "installation_id": "i-1",
            "status": "installing",
        }


def _plan(
    *, requirements=_REQUIREMENTS, entry_id="pkg-a", row=("app", "pipelines", "res-app", "create")
):
    doc = _shared_plan(row, entry_id=entry_id)
    doc["model_requirements"] = [
        {**r, "status": "not_installed", "installed_version": None} for r in requirements
    ]
    return doc


def test_a_fresh_install_installs_every_required_model_and_records_it(task_env) -> None:
    models = _ModelsService()
    task_env["destinations"].ensure_runtime_model = models

    _run(task_env, _job(task_env, _plan()))

    assert sorted(m for _, m, _ in models.calls) == [
        "sat-3l-sm-onnx",
        "wespeaker-voxceleb-resnet34-lm-onnx",
    ]
    # As the user who installed the package: the Models Service decides their authority.
    assert {user for user, _, _ in models.calls} == {"u-1"}
    installation = task_env["installations"].get_installation(TENANT, "package", "pkg-a")
    assert [(m["model_id"], m["action"]) for m in installation.models] == [
        ("sat-3l-sm-onnx", "install"),
        ("wespeaker-voxceleb-resnet34-lm-onnx", "install"),
    ]
    assert installation.to_api_response()["models"][0]["version"] == "1.0.1"


def test_a_second_package_needing_the_same_model_installs_nothing_more(task_env) -> None:
    models = _ModelsService()
    task_env["destinations"].ensure_runtime_model = models
    first = _run(task_env, _job(task_env, _plan()))
    runtime_id = first.resource_states["app"]["runtime_resource_id"]

    # The second package shares the pipeline (adopts it) and needs the same models.
    plan_b = _plan(entry_id="pkg-b", row=("app", "pipelines", "res-app", "adopt", runtime_id))
    _run(task_env, _job(task_env, plan_b, entry_id="pkg-b"))

    assert len(models.installed) == 2
    second = task_env["installations"].get_installation(TENANT, "package", "pkg-b")
    assert {m["action"] for m in second.models} == {"pending"}


def test_a_refused_model_is_recorded_and_the_package_still_installs(task_env) -> None:
    task_env["destinations"].ensure_runtime_model = _ModelsService(fail={"sat-3l-sm-onnx"})

    done = _run(task_env, _job(task_env, _plan()))

    assert done.state == "completed"
    installation = task_env["installations"].get_installation(TENANT, "package", "pkg-a")
    assert installation.state == "installed"
    failed = [m for m in installation.models if m["action"] == "failed"]
    assert [(m["model_id"], m["status_code"]) for m in failed] == [("sat-3l-sm-onnx", 403)]


def test_a_release_with_no_requirements_calls_nothing(task_env) -> None:
    models = _ModelsService()
    task_env["destinations"].ensure_runtime_model = models

    _run(task_env, _job(task_env, _plan(requirements=[])))

    assert models.calls == []
    installation = task_env["installations"].get_installation(TENANT, "package", "pkg-a")
    assert installation.models == []
