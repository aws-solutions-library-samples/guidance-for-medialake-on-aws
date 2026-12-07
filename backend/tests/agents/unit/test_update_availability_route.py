"""Tests for POST /agents/skills/update-availability — the shared-shape route."""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import MagicMock, patch


def _call(skills: dict[str, str | None], refs: list[dict]):
    import routes.update_availability as route_mod
    from domain.models import OwnerScope

    repo = MagicMock()
    # The route compares with the skill's default version (ISPEC "Skill bodies").
    repo.get_skill = MagicMock(
        side_effect=lambda sid: (
            # A tenant skill: everyone in the tenant sees it.
            SimpleNamespace(default_version=skills[sid], owner_scope=OwnerScope.TENANT)
            if sid in skills
            else None
        )
    )

    body = SimpleNamespace(
        refs=[SimpleNamespace(**{"selector": "pinned", "version": None, **r}) for r in refs]
    )

    with (
        patch.object(route_mod, "_repo", return_value=repo),
        patch.object(
            route_mod,
            "get_current_context",
            return_value=SimpleNamespace(tenant_id="t", user_id="u", permissions=[], teams=[]),
        ),
        patch.object(route_mod, "parse_request_body", return_value=body),
    ):
        resp = route_mod.skill_update_availability()

    return {item["ref"]: item for item in json.loads(resp.body)["data"]["items"]}


def test_pinned_behind_current_is_update_available() -> None:
    rows = _call({"sk1": "1.3.0"}, [{"skill_id": "sk1", "version": "1.0.0"}])
    assert rows["sk1@1.0.0"]["state"] == "update_available"
    assert rows["sk1@1.0.0"]["latestVersion"] == "1.3.0"
    assert rows["sk1@1.0.0"]["remedy"]["kind"] == "new_version"
    assert rows["sk1@1.0.0"]["skillId"] == "sk1"


def test_track_latest_is_current() -> None:
    rows = _call(
        {"sk1": "3.0.0"},
        [{"skill_id": "sk1", "selector": "track_latest", "version": "1.0.0"}],
    )
    assert rows["sk1@1.0.0"]["state"] == "current"


def test_unknown_skill_is_no_lineage() -> None:
    rows = _call({}, [{"skill_id": "ghost", "version": "1.0.0"}])
    assert rows["ghost@1.0.0"]["state"] == "no_lineage"
