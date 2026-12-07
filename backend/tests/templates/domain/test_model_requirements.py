"""Model requirements on template packages.

A package declares the self-hosted models its content needs. The import plan reports
whether each is installed and in range; it never installs one, and an unmet
requirement neither parks nor refuses the import.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from domain.import_plan import (
    EntryRef,
    PlanSource,
    build_plan,
    plan_model_requirements,
)
from domain.manifests import ModelRequirementDecl, TemplatePackageSpec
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
    ("installed", "status", "version", "message"),
    [
        ({"moss-transcribe-diarize-0-9b": ["1.0.0"]}, "met", "1.0.0", "satisfies"),
        ({}, "not_installed", None, "not installed"),
        ({"moss-transcribe-diarize-0-9b": ["2.1.0"]}, "out_of_range", "2.1.0", "outside the range"),
        (None, "unknown", None, "could not be read"),
    ],
)
def test_each_requirement_is_planned_against_the_inventory(
    installed, status, version, message
) -> None:
    (row,) = plan_model_requirements([MOSS], installed)
    assert (row.status, row.installed_version) == (status, version)
    assert message in row.message
    assert row.unmet is (status in ("not_installed", "out_of_range"))


def test_an_unmet_requirement_does_not_park_or_refuse_the_import() -> None:
    source = PlanSource(
        entry=EntryRef(plane="package", entry_id="moss-transcription-diarization", version="1.0.4"),
        model_requirements=(MOSS,),
    )
    plan = build_plan(source, installed_models={})
    assert plan.would_park is False
    body = plan.to_api_response()
    assert body["unmet_model_requirements"] == ["moss-transcribe-diarize-0-9b"]
    assert body["model_requirements"][0]["message"].startswith("requires model moss-transcribe")
    # Nothing to create: a model requirement is not a resource.
    assert body["resources"] == []


def _client(monkeypatch, status: int, payload: Any) -> DestinationClient:
    client = DestinationClient.__new__(DestinationClient)
    calls: list[tuple[str, str]] = []

    def _send(self, method, path, *, actor, body, extra_headers=None):
        calls.append((method, path))
        return status, payload, None if status < 400 else "refused"

    monkeypatch.setattr(DestinationClient, "_send", _send)
    client.calls = calls  # type: ignore[attr-defined]
    return client


def test_the_inventory_is_read_through_the_runtime_api(monkeypatch) -> None:
    payload = {
        "data": {
            "items": [
                {
                    "modelId": "moss-transcribe-diarize-0-9b",
                    "desiredVersion": "1.0.0",
                    "status": "ready",
                },
                {"modelId": "old", "desiredVersion": "1.0.0", "status": "removing"},
                {"modelId": "half", "desiredVersion": "", "status": "installing"},
            ]
        }
    }
    client = _client(monkeypatch, 200, payload)
    actor = Actor.for_user("t", "u")
    assert client.list_runtime_models(actor=actor) == {"moss-transcribe-diarize-0-9b": ["1.0.0"]}
    assert client.calls == [("GET", destinations._RUNTIME_MODELS_PATH)]  # type: ignore[attr-defined]


@pytest.mark.parametrize(("status", "payload"), [(403, {"error": {}}), (200, {"data": "?"})])
def test_a_failed_inventory_read_is_unknown_not_empty(monkeypatch, status, payload) -> None:
    client = _client(monkeypatch, status, payload)
    assert client.list_runtime_models(actor=Actor.for_user("t", "u")) is None


def test_the_planner_reads_the_inventory_only_when_models_are_required() -> None:
    reads: list[str] = []
    planner = InstallationPlanner(
        catalog=None,
        imports=None,
        installations=None,
        artifacts=None,
        destinations=SimpleNamespace(
            list_runtime_models=lambda actor: reads.append("read") or {"m": ["1.0.0"]}
        ),
    )
    actor = Actor.for_user("t", "u")
    none = SimpleNamespace(source=SimpleNamespace(model_requirements=()))
    assert planner._installed_models(none, actor) == {}
    assert reads == []
    some = SimpleNamespace(source=SimpleNamespace(model_requirements=(MOSS,)))
    assert planner._installed_models(some, actor) == {"m": ["1.0.0"]}
    assert reads == ["read"]
