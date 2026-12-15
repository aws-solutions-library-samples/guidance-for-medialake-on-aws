"""Focused tests for single and bulk entity soft deletion."""

from __future__ import annotations

import json
from unittest.mock import ANY, MagicMock, call, patch

import pytest

from tests._support.activity import committing, ctx_for
from tests._support.document_events import as_published

_ROUTE = "routes.delete_entity"


def _event(method: str, path: str, *, body: dict | None = None) -> dict:
    return {
        "httpMethod": method,
        "path": path,
        "headers": {"Content-Type": "application/json"},
        "pathParameters": None,
        "queryStringParameters": {},
        "requestContext": {
            "authorizer": {"claims": {"custom:tenant_id": "tenant-1", "sub": "user-1"}},
            "requestId": "test-req-id",
        },
        "body": json.dumps(body) if body is not None else None,
        "isBase64Encoded": False,
    }


def _invoke(method: str, path: str, lambda_context, *, body: dict | None = None) -> dict:
    from api.handler import handler

    return handler(_event(method, path, body=body), lambda_context)


def _body(response: dict) -> dict:
    return json.loads(response["body"])


def _data(response: dict) -> dict:
    return _body(response)["data"]


@pytest.fixture
def delete_harness():
    with (
        patch(f"{_ROUTE}._repository") as repository,
        patch(f"{_ROUTE}.release_key_art") as release_art,
        patch(f"{_ROUTE}.get_current_context") as current_context,
    ):
        # ``publish`` observes the events each delete commits for the relay.
        publish = MagicMock(name="committed_event")
        current_context.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")
        repository.soft_delete.side_effect = committing(
            publish,
            lambda tenant, entity_id, **kwargs: (
                None
                if entity_id == "missing"
                else {
                    "entity_id": entity_id,
                    "tenant_id": tenant,
                    "updated_by": kwargs["ctx"].actor_id,
                }
            ),
        )
        yield repository, release_art, publish, current_context


class TestSingleDelete:
    def test_uses_shared_ordered_operation_and_emits_one_ordinary_event(
        self, delete_harness, lambda_context
    ):
        repository, release_art, publish, _current_context = delete_harness
        operations = MagicMock()
        operations.attach_mock(repository.soft_delete, "soft_delete")
        operations.attach_mock(release_art, "release_key_art")

        response = _invoke("DELETE", "/entities/e-1", lambda_context)

        assert response["statusCode"] == 204
        assert operations.mock_calls[0] == call.soft_delete(
            "tenant-1", "e-1", ctx=ctx_for("user-1"), event_for=ANY
        )
        assert operations.mock_calls[1] == call.release_key_art(
            tenant_id="tenant-1", entity_id="e-1"
        )
        # The events are committed with the delete (published later by the relay):
        # EntityDeleted removes the projections, EntityTrashed is the audit record.
        events = [c.args[0] for c in publish.call_args_list]
        assert [e.detail_type for e in events] == ["EntityDeleted", "EntityTrashed"]
        for event in events:
            assert (event.entity_id, event.tenant_id, event.performed_by) == (
                "e-1",
                "tenant-1",
                "user-1",
            )

    def test_the_committed_entity_deleted_matches_its_contract(
        self, delete_harness, lambda_context
    ):
        _repository, _release_art, publish, _current_context = delete_harness

        _invoke("DELETE", "/entities/e-1", lambda_context)

        [deleted] = [
            c.args[0] for c in publish.call_args_list if c.args[0].detail_type == "EntityDeleted"
        ]
        envelope = as_published(deleted, tenant_id="tenant-1")
        assert envelope["source"] == "media-lake.entities"
        assert envelope["detail"]["entity_id"] == "e-1"
        assert envelope["detail"]["performed_by"] == "user-1"

    def test_not_found_does_not_release_art_or_publish(self, delete_harness, lambda_context):
        _repository, release_art, publish, _current_context = delete_harness

        response = _invoke("DELETE", "/entities/missing", lambda_context)

        assert response["statusCode"] == 404
        release_art.assert_not_called()
        publish.assert_not_called()

    def test_art_release_failure_is_logged_but_event_still_completes_delete(
        self, delete_harness, lambda_context
    ):
        _repository, release_art, publish, _current_context = delete_harness
        release_art.side_effect = RuntimeError("display-art dependency failed")

        with patch(f"{_ROUTE}.logger.exception") as log_exception:
            response = _invoke("DELETE", "/entities/e-1", lambda_context)

        assert response["statusCode"] == 204
        assert publish.call_count == 2  # EntityDeleted + EntityTrashed
        log_exception.assert_called_once_with(
            "entity delete: key-art release failed", extra={"entity_id": "e-1"}
        )

    def test_preserves_first_seen_order_and_runs_each_delete_serially(
        self, delete_harness, lambda_context
    ):
        repository, release_art, publish, _current_context = delete_harness
        operations = MagicMock()
        operations.attach_mock(repository.soft_delete, "soft_delete")
        operations.attach_mock(release_art, "release_key_art")

        response = _invoke(
            "POST",
            "/entities/bulk/delete",
            lambda_context,
            body={"entityIds": [" slow ", "fast", "slow"]},
        )

        assert response["statusCode"] == 200
        assert _data(response) == {
            "deleted": 2,
            "failed": 0,
            "notAttempted": 0,
            "results": [
                {"entityId": "slow", "result": "deleted"},
                {"entityId": "fast", "result": "deleted"},
            ],
        }
        assert repository.soft_delete.call_args_list == [
            call("tenant-1", "slow", ctx=ctx_for("user-1"), event_for=ANY),
            call("tenant-1", "fast", ctx=ctx_for("user-1"), event_for=ANY),
        ]
        assert [item[0] for item in operations.mock_calls] == [
            "soft_delete",
            "release_key_art",
            "soft_delete",
            "release_key_art",
        ]
        published = [item.args[0] for item in publish.call_args_list]
        assert [(e.entity_id, e.detail_type) for e in published] == [
            ("slow", "EntityDeleted"),
            ("slow", "EntityTrashed"),
            ("fast", "EntityDeleted"),
            ("fast", "EntityTrashed"),
        ]

    def test_uses_authenticated_tenant_for_repository_art_and_events(
        self, delete_harness, lambda_context
    ):
        repository, release_art, publish, current_context = delete_harness
        current_context.return_value = MagicMock(tenant_id="tenant-2", user_id="user-2")

        _invoke(
            "POST",
            "/entities/bulk/delete",
            lambda_context,
            body={"entityIds": ["e-1", "e-2"]},
        )

        assert repository.soft_delete.call_args_list == [
            call("tenant-2", "e-1", ctx=ctx_for("user-2"), event_for=ANY),
            call("tenant-2", "e-2", ctx=ctx_for("user-2"), event_for=ANY),
        ]
        assert release_art.call_args_list == [
            call(tenant_id="tenant-2", entity_id="e-1"),
            call(tenant_id="tenant-2", entity_id="e-2"),
        ]
        assert [event.args[0].tenant_id for event in publish.call_args_list] == ["tenant-2"] * 4

    def test_reports_not_found_without_art_or_event(self, delete_harness, lambda_context):
        _repository, release_art, publish, _current_context = delete_harness

        data = _data(
            _invoke(
                "POST",
                "/entities/bulk/delete",
                lambda_context,
                body={"entityIds": ["missing"]},
            )
        )

        assert data["results"] == [
            {
                "entityId": "missing",
                "result": "notFound",
                "code": "NOT_FOUND",
                "message": "entity not found",
            }
        ]
        assert data["deleted"] == 0 and data["failed"] == 1
        release_art.assert_not_called()
        publish.assert_not_called()

    def test_art_release_failure_still_publishes_and_reports_deleted(
        self, delete_harness, lambda_context
    ):
        _repository, release_art, publish, _current_context = delete_harness
        release_art.side_effect = RuntimeError("display-art dependency failed")

        with patch(f"{_ROUTE}.logger.exception") as log_exception:
            data = _data(
                _invoke(
                    "POST",
                    "/entities/bulk/delete",
                    lambda_context,
                    body={"entityIds": ["e-1"]},
                )
            )

        assert data["results"] == [{"entityId": "e-1", "result": "deleted"}]
        assert data["deleted"] == 1 and data["failed"] == 0
        assert publish.call_count == 2  # EntityDeleted + EntityTrashed
        log_exception.assert_called_once_with(
            "entity delete: key-art release failed", extra={"entity_id": "e-1"}
        )

    def test_infrastructure_failure_is_generic_and_does_not_stop_other_items(
        self, delete_harness, lambda_context
    ):
        repository, _release_art, publish, _current_context = delete_harness

        def flaky(tenant, entity_id, **kwargs):
            if entity_id == "broken":
                raise RuntimeError("sensitive dependency details")
            return {"entity_id": entity_id}

        repository.soft_delete.side_effect = committing(publish, flaky)
        data = _data(
            _invoke(
                "POST",
                "/entities/bulk/delete",
                lambda_context,
                body={"entityIds": ["broken", "ok"]},
            )
        )

        assert data["results"] == [
            {
                "entityId": "broken",
                "result": "rejected",
                "code": "INTERNAL_ERROR",
                "message": "internal error",
            },
            {"entityId": "ok", "result": "deleted"},
        ]
        assert "sensitive dependency details" not in json.dumps(data)
        assert data["deleted"] == 1 and data["failed"] == 1
        assert publish.call_count == 2  # the one delete's EntityDeleted + EntityTrashed

    @pytest.mark.parametrize(
        "body",
        [
            {},
            {"entityIds": []},
            {"entityIds": "e-1"},
            {"entityIds": [""]},
            {"entityIds": ["x" * 129]},
            {"entityIds": [f"e-{index}" for index in range(101)]},
            {"entityIds": ["e-1"], "tenantId": "tenant-2"},
        ],
    )
    def test_invalid_requests_are_rejected_before_delete(
        self, delete_harness, lambda_context, body
    ):
        repository, _release_art, _publish, _current_context = delete_harness

        response = _invoke("POST", "/entities/bulk/delete", lambda_context, body=body)

        assert response["statusCode"] in (400, 422)
        repository.soft_delete.assert_not_called()

    def test_serial_deadline_stops_starting_and_marks_remainder_not_attempted(
        self, delete_harness, lambda_context
    ):
        repository, _release_art, _publish, _current_context = delete_harness

        with patch(f"{_ROUTE}.time.monotonic", side_effect=[100.0, 100.0, 120.0, 121.0]):
            data = _data(
                _invoke(
                    "POST",
                    "/entities/bulk/delete",
                    lambda_context,
                    body={"entityIds": ["e-1", "e-2", "e-3"]},
                )
            )

        assert data == {
            "deleted": 1,
            "failed": 0,
            "notAttempted": 2,
            "results": [
                {"entityId": "e-1", "result": "deleted"},
                {
                    "entityId": "e-2",
                    "result": "notAttempted",
                    "code": "NOT_ATTEMPTED",
                    "message": "time budget exhausted before this entity was attempted; resubmit it",
                },
                {
                    "entityId": "e-3",
                    "result": "notAttempted",
                    "code": "NOT_ATTEMPTED",
                    "message": "time budget exhausted before this entity was attempted; resubmit it",
                },
            ],
        }
        repository.soft_delete.assert_called_once_with(
            "tenant-1", "e-1", ctx=ctx_for("user-1"), event_for=ANY
        )

    def test_contract_keeps_twenty_second_start_budget(self):
        from routes import delete_entity

        assert delete_entity.MAX_BULK_DELETE == 100
        assert delete_entity._BULK_TIME_BUDGET_SECONDS == 20.0
