"""What a preview says about each model, and the Models Service call behind it.

A preview asks the Models Service, as the importing user, what the import would do about
each model it needs (a dry run). Answers that waiting cannot change are plan blockers, so
the submit is refused before a job exists; a failed call is ``unknown`` and blocks nothing,
because the job asks again.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from domain.import_plan import EntryRef, PlanSource, build_plan, plan_model_requirements
from domain.manifests import ModelRequirementDecl, TemplatePackageSpec
from domain.model_wait import (
    checked_states,
    gate_for,
    model_failure_message,
    requested_states,
    wanted_models,
)
from infra import destinations
from infra.destinations import Actor, DestinationClient
from infra.installation_planner import InstallationPlanner
from pydantic import ValidationError

MOSS = ModelRequirementDecl(model_id="moss-transcribe-diarize-0-9b", version_range=">=1.0.0 <2.0.0")


def test_a_requirement_needs_a_model_id_and_a_valid_range() -> None:
    with pytest.raises(ValidationError):
        ModelRequirementDecl(model_id="Not An Id", version_range=">=1.0.0")
    with pytest.raises(ValidationError):
        ModelRequirementDecl(model_id="moss", version_range="around one")


def test_a_package_names_each_model_once() -> None:
    with pytest.raises(ValidationError, match="more than once"):
        TemplatePackageSpec(model_requirements=[MOSS, MOSS])
    assert TemplatePackageSpec().model_requirements == []


@pytest.mark.parametrize(
    ("answer", "blocking", "message"),
    [
        ({"action": "met", "version": "1.0.0"}, False, "satisfies"),
        ({"action": "install", "version": "1.0.0"}, False, "is installed with this import"),
        ({"action": "upgrade", "version": "1.2.0"}, False, "upgraded to 1.2.0"),
        ({"action": "pending"}, False, "already on its way"),
        ({"action": "admin_required"}, True, "platform administrator"),
        ({"action": "unavailable"}, True, "no shipped release"),
        ({"action": "waiting"}, True, "needs repair"),
        ({"action": "refused"}, True, "refused"),
        (None, False, "could not be asked"),
    ],
)
def test_each_requirement_is_planned_against_a_dry_run(answer, blocking, message) -> None:
    answers = {MOSS.model_id: answer} if answer is not None else None
    (row,) = plan_model_requirements([MOSS], answers)
    assert row.status == (answer["action"] if answer else "unknown")
    assert row.blocking is blocking
    assert message in row.message


def test_a_blocking_answer_is_a_plan_blocker_and_does_not_park() -> None:
    source = PlanSource(
        entry=EntryRef(plane="package", entry_id="moss-transcription-diarization", version="1.0.1"),
        model_requirements=(MOSS,),
    )
    plan = build_plan(source, model_answers={MOSS.model_id: {"action": "admin_required"}})
    assert plan.would_park is False
    (blocker,) = plan.model_blockers
    assert (blocker["model_id"], blocker["reason"]) == (MOSS.model_id, "admin_required")
    # Nothing to create: a model requirement is not a resource.
    assert plan.to_api_response()["resources"] == []


def test_an_unknown_answer_blocks_nothing() -> None:
    source = PlanSource(
        entry=EntryRef(plane="package", entry_id="p", version="1.0.0"),
        model_requirements=(MOSS,),
    )
    assert build_plan(source).model_blockers == ()


def _client(monkeypatch, status: int, payload: Any) -> DestinationClient:
    client = DestinationClient.__new__(DestinationClient)
    calls: list[tuple[str, str, Any]] = []

    def _send(self, method, path, *, actor, body, extra_headers=None):
        calls.append((method, path, body))
        return status, payload, None if status < 400 else "refused"

    monkeypatch.setattr(DestinationClient, "_send", _send)
    client.calls = calls  # type: ignore[attr-defined]
    return client


def test_one_call_asks_about_every_model(monkeypatch) -> None:
    payload = {
        "data": {
            "items": [
                {"modelId": "a", "action": "install", "version": "1.0.0", "installationId": "i"},
                {"modelId": "b", "action": "met", "version": "2.0.0"},
            ]
        }
    }
    client = _client(monkeypatch, 200, payload)
    out = client.ensure_runtime_models(
        actor=Actor.for_user("t", "u"),
        requirements=[("a", "^1.0.0"), ("b", "^2.0.0")],
        dry_run=True,
    )
    assert out["a"]["action"] == "install" and out["a"]["installation_id"] == "i"
    assert out["b"]["version"] == "2.0.0"
    ((method, path, body),) = client.calls  # type: ignore[attr-defined]
    assert (method, path) == ("POST", destinations._RUNTIME_REQUIREMENTS_PATH)
    assert body == {
        "requirements": [
            {"modelId": "a", "versionRange": "^1.0.0"},
            {"modelId": "b", "versionRange": "^2.0.0"},
        ],
        "dryRun": True,
    }


@pytest.mark.parametrize(
    ("status", "payload"), [(403, {"error": {}}), (500, {}), (200, {"data": "?"})]
)
def test_a_failed_call_is_none_not_empty(monkeypatch, status, payload) -> None:
    client = _client(monkeypatch, status, payload)
    assert (
        client.ensure_runtime_models(actor=Actor.for_user("t", "u"), requirements=[("a", "^1.0.0")])
        is None
    )


def test_no_requirement_makes_no_call(monkeypatch) -> None:
    client = _client(monkeypatch, 200, {})
    assert client.ensure_runtime_models(actor=Actor.for_user("t", "u"), requirements=[]) == {}
    assert client.calls == []  # type: ignore[attr-defined]


def _loaded(*models):
    return SimpleNamespace(
        source=PlanSource(
            entry=EntryRef(plane="package", entry_id="p", version="1.0.0"),
            model_requirements=tuple(models),
        )
    )


def test_the_planner_asks_only_when_the_plan_needs_a_model_and_as_the_importer() -> None:
    asked: list[tuple[str, tuple, bool]] = []

    def ensure(*, actor, requirements, dry_run=False):
        asked.append((actor.user_id, tuple(requirements), dry_run))
        return {m: {"action": "install", "version": "1.0.0"} for m, _ in requirements}

    planner = InstallationPlanner(
        catalog=None,
        imports=None,
        installations=None,
        artifacts=None,
        destinations=SimpleNamespace(ensure_runtime_models=ensure),
    )
    actor = Actor.for_user("t", "u-9")
    assert planner._build_plan(_loaded(), {}, actor).model_requirements == ()
    assert asked == []
    (row,) = planner._build_plan(_loaded(MOSS), {}, actor).model_requirements
    assert (row.status, row.installed_version) == ("install", "1.0.0")
    assert asked == [("u-9", ((MOSS.model_id, MOSS.version_range),), True)]


# -- the job's model states ------------------------------------------------------------


def test_the_wanted_models_skip_a_conflict() -> None:
    plan = {
        "model_requirements": [
            {"model_id": "a", "version_range": "^1.0.0", "required_by": ["x"]},
            {"model_id": "b", "version_range": "^1; ^2", "status": "conflict"},
        ]
    }
    assert wanted_models(plan) == [("a", "^1.0.0", ("x",))]


def test_a_request_maps_each_answer_to_a_state() -> None:
    wanted = [("a", "^1", ("x",)), ("b", "^1", ("x",)), ("c", "^1", ("y",)), ("d", "^1", ())]
    outcomes = {
        "a": {"action": "met"},
        "b": {"action": "install"},
        "c": {"action": "admin_required", "detail": "needs platform.models:manage"},
    }
    states = requested_states(wanted, outcomes, now="t0")
    assert {m: (s["state"], s["reason"]) for m, s in states.items()} == {
        "a": ("ready", None),
        "b": ("waiting", None),
        "c": ("failed", "admin_required"),
        "d": ("failed", "unreachable"),
    }
    assert states["c"]["detail"] == "needs platform.models:manage"
    assert states["c"]["required_by"] == ["y"]


def test_a_check_moves_only_the_waiting_models() -> None:
    states = {
        "a": {"state": "waiting", "version_range": "^1"},
        "b": {"state": "waiting", "version_range": "^1"},
        "c": {"state": "waiting", "version_range": "^1"},
        "d": {"state": "ready", "version_range": "^1"},
    }
    outcomes = {"a": {"action": "met"}, "b": {"action": "install"}, "c": {"action": "pending"}}
    checked = checked_states(states, outcomes, now="t1", waited_seconds=10)
    assert {m: (s["state"], s.get("reason")) for m, s in checked.items()} == {
        "a": ("ready", None),
        "b": ("failed", "removed"),
        "c": ("waiting", None),
        "d": ("ready", None),
    }
    late = checked_states(states, None, now="t2", waited_seconds=3600)
    assert {s["state"] for m, s in late.items() if m != "d"} == {"failed"}
    assert {late[m]["reason"] for m in "abc"} == {"timed_out"}


def test_the_gate_opens_only_when_every_model_is_ready() -> None:
    states = {"a": {"state": "ready"}, "b": {"state": "waiting"}, "c": {"state": "failed"}}
    assert gate_for(["a"], states).open
    assert gate_for(["a", "b"], states).waiting == ("b",)
    gate = gate_for(["a", "b", "c"], states)
    assert (gate.waiting, gate.failed) == (("b",), ("c",))
    # A model the job holds no state for counts as ready (a plan from before states).
    assert gate_for(["zzz"], states).open
    assert "c: " in model_failure_message(["c"], {"c": {"reason": "timed_out"}})
