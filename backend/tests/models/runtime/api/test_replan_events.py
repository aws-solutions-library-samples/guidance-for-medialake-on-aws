"""The re-plan rule's location events reach ``replan_following``."""

from __future__ import annotations

from typing import Any

import pytest

from models.runtime.api import handler as api_handler
from models.runtime.api import service


def _event(detail_type: str, source: str = "media-lake.models") -> dict[str, Any]:
    return {
        "source": source,
        "detail-type": detail_type,
        "detail": {"location_id": "loc-b"},
    }


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    seen: list[str] = []
    monkeypatch.setattr(service, "runtime", lambda: object())
    monkeypatch.setattr(
        service, "replan_following", lambda rt, *, reason, actor: seen.append(reason) or ["p-1"]
    )
    return seen


def test_a_location_event_re_plans(calls: list[str]) -> None:
    out = api_handler.handler(_event("ModelLocationEnabled"), None)
    assert out == {"plans": ["p-1"]}
    assert calls == ["ModelLocationEnabled (loc-b)"]


@pytest.mark.parametrize(
    "event",
    [_event("ModelInstallRequested"), _event("ModelLocationEnabled", source="aws.sagemaker")],
)
def test_other_events_are_ignored(calls: list[str], event: dict[str, Any]) -> None:
    assert api_handler.handler(event, None) == {"plans": []}
    assert calls == []


def test_the_triggers_match_the_infra_rule() -> None:
    from pathlib import Path  # noqa: PLC0415

    constants = Path(__file__).parents[5] / "infra" / "constants" / "_services" / "model_runtime.py"
    text = constants.read_text(encoding="utf-8")
    for detail_type in service.REPLAN_TRIGGERS:
        assert f'"{detail_type}"' in text, detail_type
