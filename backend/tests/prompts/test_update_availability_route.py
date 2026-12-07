"""Tests for POST /prompts/update-availability — the shared-shape prompt route."""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import MagicMock, patch


def _call(prompts: dict[str, int | None], refs: list[dict]):
    import routes.update_availability as route_mod

    service = MagicMock()
    service.get_prompt = MagicMock(
        side_effect=lambda pid: (
            SimpleNamespace(latest_published_version=prompts[pid])
            if pid in prompts
            else (_ for _ in ()).throw(KeyError(pid))
        )
    )

    body = SimpleNamespace(refs=[SimpleNamespace(**r) for r in refs])

    with (
        patch.object(route_mod, "create_service", return_value=service),
        patch.object(route_mod, "require_permission"),
        patch.object(route_mod, "get_current_context", return_value=SimpleNamespace(tenant_id="t")),
        patch.object(route_mod, "parse_request_body", return_value=body),
    ):
        resp = route_mod.prompt_update_availability()

    return {item["ref"]: item for item in json.loads(resp.body)["data"]["items"]}


def test_pinned_behind_latest_is_update_available() -> None:
    rows = _call({"p1": 3}, [{"prompt_id": "p1", "version": 1}])
    assert rows["p1@1"]["state"] == "update_available"
    assert rows["p1@1"]["latestVersion"] == "3"
    assert rows["p1@1"]["remedy"]["kind"] == "new_version"
    assert rows["p1@1"]["promptId"] == "p1"


def test_at_latest_is_current() -> None:
    rows = _call({"p1": 3}, [{"prompt_id": "p1", "version": 3}])
    assert rows["p1@3"]["state"] == "current"


def test_unresolvable_prompt_is_no_lineage() -> None:
    rows = _call({}, [{"prompt_id": "ghost", "version": 1}])
    assert rows["ghost@1"]["state"] == "no_lineage"
