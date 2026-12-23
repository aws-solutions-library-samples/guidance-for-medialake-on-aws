"""Entity state and entity relationship delete client."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from medialake_node_core import entity_state, service_urls
from medialake_node_core.entity_state import (
    archive_entity,
    delete_entity_relationship,
    list_entity_relationships,
    restore_entity,
    trash_entity,
)
from medialake_node_core.errors import NodePermanentError
from medialake_node_core.service_errors import (
    ServiceDeniedError,
    ServiceFailedError,
    ServiceRefusedError,
)

BASE = "https://api.example.com/v1"


@pytest.fixture(autouse=True)
def _base_url(monkeypatch):
    monkeypatch.setenv("PLATFORM_API_BASE_URL", BASE)
    service_urls.reset_cache()
    yield
    service_urls.reset_cache()


def _resp(status: int, body=None) -> MagicMock:
    return MagicMock(status_code=status, json=MagicMock(return_value=body))


def _err(status: int, code: str) -> MagicMock:
    return _resp(status, {"error": {"code": code, "message": f"{code} said"}})


def test_the_error_codes_a_node_maps_are_named():
    assert entity_state.UNATTENDED_IDENTITIES_OFF == "UNATTENDED_IDENTITIES_OFF"
    assert entity_state.NOT_AN_IDENTITY == "ENT_NOT_AN_IDENTITY"
    assert entity_state.NOT_IN_TRASH == "NOT_IN_TRASH"
    assert entity_state.ENTITY_TYPE_UNAVAILABLE == "ENTITY_TYPE_UNAVAILABLE"


# ---- archive ---------------------------------------------------------------


def test_archive_sends_the_run_as_evidence_and_the_reason():
    http = MagicMock()
    http.post.return_value = _resp(200, {"data": {"entityId": "e-1", "lifecycleState": "archived"}})
    out = archive_entity(http, "e-1", policy_ref="pipeline:p-1", run_id="run-1", reason="retracted")
    assert out["lifecycleState"] == "archived"
    http.post.assert_called_once_with(
        f"{BASE}/entities/e-1/archive",
        json={
            "authorization": {"policyRef": "pipeline:p-1", "runId": "run-1"},
            "reason": "retracted",
        },
    )


def test_archive_without_a_reason_sends_none():
    http = MagicMock()
    http.post.return_value = _resp(200, {"data": {}})
    archive_entity(http, "e-1", policy_ref="p", run_id="r")
    assert "reason" not in http.post.call_args.kwargs["json"]


@pytest.mark.parametrize("policy_ref,run_id", [("", "r"), ("p", ""), (None, "r")])
def test_archive_needs_both_halves_of_the_evidence(policy_ref, run_id):
    http = MagicMock()
    with pytest.raises(NodePermanentError):
        archive_entity(http, "e-1", policy_ref=policy_ref, run_id=run_id)  # type: ignore[arg-type]
    http.post.assert_not_called()


def test_the_unattended_gate_is_a_denial_with_its_own_code():
    http = MagicMock()
    http.post.return_value = _err(403, "UNATTENDED_IDENTITIES_OFF")
    with pytest.raises(ServiceDeniedError) as excinfo:
        archive_entity(http, "e-1", policy_ref="p", run_id="r")
    assert excinfo.value.code == entity_state.UNATTENDED_IDENTITIES_OFF


# ---- trash -----------------------------------------------------------------


def test_trash_is_a_delete_answering_204():
    http = MagicMock()
    http.delete.return_value = _resp(204, None)
    assert trash_entity(http, "e-1") is None
    http.delete.assert_called_once_with(f"{BASE}/entities/e-1")


def test_trash_of_a_missing_entity_is_a_404_refusal():
    http = MagicMock()
    http.delete.return_value = _err(404, "NOT_FOUND")
    with pytest.raises(ServiceRefusedError) as excinfo:
        trash_entity(http, "e-1")
    assert excinfo.value.status_code == 404


# ---- restore ---------------------------------------------------------------


def test_restore_posts_and_returns_the_entity():
    http = MagicMock()
    http.post.return_value = _resp(200, {"data": {"entityId": "e-1"}})
    assert restore_entity(http, "e-1") == {"entityId": "e-1"}
    http.post.assert_called_once_with(f"{BASE}/entities/e-1/restore", json={})


@pytest.mark.parametrize("code", ["NOT_IN_TRASH", "ENTITY_TYPE_UNAVAILABLE"])
def test_restore_conflicts_carry_their_code(code):
    http = MagicMock()
    http.post.return_value = _err(409, code)
    with pytest.raises(ServiceRefusedError) as excinfo:
        restore_entity(http, "e-1")
    assert (excinfo.value.status_code, excinfo.value.code) == (409, code)


# ---- relationships ---------------------------------------------------------


def test_delete_relationship_answers_true_on_204():
    http = MagicMock()
    http.delete.return_value = _resp(204, None)
    assert delete_entity_relationship(http, "e-1", "r-1") is True
    http.delete.assert_called_once_with(f"{BASE}/entities/e-1/relationships/r-1")


def test_delete_relationship_answers_false_when_the_edge_is_gone():
    http = MagicMock()
    http.delete.return_value = _err(404, "NOT_FOUND")
    assert delete_entity_relationship(http, "e-1", "r-1") is False


def test_delete_relationship_refusals_raise():
    http = MagicMock()
    http.delete.return_value = _err(403, "FORBIDDEN")
    with pytest.raises(ServiceDeniedError):
        delete_entity_relationship(http, "e-1", "r-1")


def test_ids_are_quoted():
    http = MagicMock()
    http.delete.return_value = _resp(204, None)
    delete_entity_relationship(http, "a/b", "c d")
    assert http.delete.call_args.args[0] == f"{BASE}/entities/a%2Fb/relationships/c%20d"


def _rel_page(ids: list[str], cursor: str | None) -> MagicMock:
    return _resp(
        200,
        {
            "data": {
                "items": [{"relationshipId": i, "relationshipType": "knows"} for i in ids],
                "pagination": {"nextCursor": cursor},
            }
        },
    )


def test_list_relationships_filters_and_follows_the_cursor():
    http = MagicMock()
    http.get.side_effect = [_rel_page(["r-1"], "c1"), _rel_page(["r-2"], None)]
    rels = list_entity_relationships(
        http, "e-1", relationship_type="knows", counterpart_id="e-2", direction="outgoing"
    )
    assert [r["relationshipId"] for r in rels] == ["r-1", "r-2"]
    first, second = http.get.call_args_list
    assert first.args[0] == f"{BASE}/entities/e-1/relationships"
    assert first.kwargs["params"] == {
        "pageSize": 500,
        "relationshipType": "knows",
        "counterpartId": "e-2",
        "direction": "outgoing",
    }
    assert second.kwargs["params"]["cursor"] == "c1"


def test_list_relationships_stops_at_the_limit():
    http = MagicMock()
    http.get.side_effect = [_rel_page(["r-1", "r-2"], "c1"), _rel_page(["r-3"], None)]
    with pytest.raises(NodePermanentError):
        list_entity_relationships(http, "e-1", limit=2)


def test_list_relationships_failure_raises():
    http = MagicMock()
    http.get.return_value = _resp(500, {})
    with pytest.raises(ServiceFailedError):
        list_entity_relationships(http, "e-1")
