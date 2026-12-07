"""``medialake_node_core.reviews``: the one POST /reviews body and error mapping (F-M6)."""

from __future__ import annotations

from typing import Any

import pytest
from medialake_node_core import service_urls
from medialake_node_core.errors import (
    NodeContractError,
    NodeCredentialError,
    NodePermanentError,
    NodeThrottledError,
    NodeTransientError,
)
from medialake_node_core.reviews import create_review, review_request, reviews_endpoint


class _Response:
    def __init__(self, status: int, payload: Any = None, text: str = ""):
        self.status_code = status
        self._payload = payload
        self.text = text

    def json(self):
        if self._payload is None:
            raise ValueError("not json")
        return self._payload


class _Http:
    def __init__(self, response: _Response):
        self.response = response
        self.calls: list[tuple[str, dict]] = []

    def post(self, url, json):
        self.calls.append((url, json))
        return self.response


_URL = "https://api.example.test/v1/reviews"


def _create(response: _Response, body: dict | None = None, **kw):
    http = _Http(response)
    return create_review(http, body or {"typeId": "t"}, endpoint=_URL, **kw), http


def _duplicate(ids=("rev_1",), tokens=("tok",)):
    return _Response(
        409,
        {
            "error": {
                "code": "DUPLICATE_REVIEW",
                "message": "already open",
                "details": {"reviewIds": list(ids), "stepTokens": list(tokens)},
            }
        },
    )


# --- the body -------------------------------------------------------------------------


def test_the_body_names_a_queue_and_people_and_drops_empty_values():
    body = review_request(
        type_id="identity_merge",
        title="x" * 300,
        assets=[{"assetId": "a1"}],
        queue_id="identity",
        assignees=[" u1 ", "", "u2"],
        workflow_execution_id="exec-1",
        pipeline_id=None,
        priority="high",
        dueAt=None,
        identityMerge={"leftEntityId": "e1", "rightEntityId": "e2"},
    )
    assert body == {
        "title": "x" * 255,
        "typeId": "identity_merge",
        "assets": [{"assetId": "a1"}],
        "queueId": "identity",
        "assignees": ["u1", "u2"],
        "workflowExecutionId": "exec-1",
        "priority": "high",
        "identityMerge": {"leftEntityId": "e1", "rightEntityId": "e2"},
    }


def test_with_no_queue_and_nobody_named_the_body_leaves_both_to_the_service():
    body = review_request(type_id="identity", title="t", assets=[], assignees=[])
    assert "queueId" not in body and "assignees" not in body


def test_a_single_assignee_string_is_one_assignee():
    assert review_request(type_id="t", title="t", assets=[], assignees="u1")["assignees"] == ["u1"]


@pytest.mark.parametrize("removed", ["assignmentType", "teamId", "team"])
def test_the_removed_team_assignment_is_refused_with_the_reason(removed):
    with pytest.raises(ValueError, match="queue"):
        review_request(type_id="t", title="t", assets=[], **{removed: "x"})


def test_a_type_id_is_required():
    with pytest.raises(ValueError):
        review_request(type_id=" ", title="t", assets=[])


def test_the_endpoint_carries_the_v1_stage(monkeypatch):
    monkeypatch.delenv("REVIEW_SERVICE_URL", raising=False)
    monkeypatch.setenv("PLATFORM_API_BASE_URL", "https://gw.example.test/")
    service_urls.reset_cache()
    try:
        assert reviews_endpoint() == "https://gw.example.test/v1/reviews"
        monkeypatch.setenv("REVIEW_SERVICE_URL", "https://reviews.example.test/")
        assert reviews_endpoint() == "https://reviews.example.test/v1/reviews"
    finally:
        service_urls.reset_cache()


@pytest.mark.parametrize(
    "base",
    [
        "https://gw.example.test/v1",
        "https://gw.example.test/v1/",
    ],
)
def test_a_base_that_already_carries_the_stage_is_not_given_it_twice(monkeypatch, base):
    # The deploy worker injects PLATFORM_API_BASE_URL with the stage on it; adding it
    # again produced /v1/v1/reviews, which API Gateway answers with a 404.
    monkeypatch.delenv("REVIEW_SERVICE_URL", raising=False)
    monkeypatch.setenv("PLATFORM_API_BASE_URL", base)
    service_urls.reset_cache()
    try:
        assert reviews_endpoint() == "https://gw.example.test/v1/reviews"
        monkeypatch.setenv("REVIEW_SERVICE_URL", base.replace("gw.", "reviews."))
        assert reviews_endpoint() == "https://reviews.example.test/v1/reviews"
    finally:
        service_urls.reset_cache()


def test_a_v1_segment_deeper_in_the_path_still_gets_the_stage(monkeypatch):
    monkeypatch.delenv("PLATFORM_API_BASE_URL", raising=False)
    monkeypatch.setenv("REVIEW_SERVICE_URL", "https://reviews.example.test/proxy/v1x")
    assert reviews_endpoint() == "https://reviews.example.test/proxy/v1x/v1/reviews"


# --- the answer -----------------------------------------------------------------------


def test_a_created_review_reports_its_id():
    created, http = _create(_Response(201, {"data": {"reviewId": "rev_9"}}))
    assert (created.outcome, created.review_id, created.status) == ("created", "rev_9", 201)
    assert http.calls[0][0] == _URL


def test_a_success_without_an_id_breaks_the_contract():
    with pytest.raises(NodeContractError):
        _create(_Response(201, {"data": {}}))


def test_a_redriven_task_resumes_its_own_review():
    created, _ = _create(_duplicate(), {"typeId": "t", "stepToken": "tok"})
    assert (created.outcome, created.review_id) == ("resumed", "rev_1")


def test_a_duplicate_with_another_token_is_permanent():
    with pytest.raises(NodePermanentError, match="genuine duplicate"):
        _create(_duplicate(tokens=("other",)), {"typeId": "t", "stepToken": "tok"})


def test_without_a_token_a_duplicate_is_already_open():
    created, _ = _create(_duplicate(ids=("rev_1", "rev_2")))
    assert (created.outcome, created.existing_ids) == ("already_open", ["rev_1", "rev_2"])


@pytest.mark.parametrize(
    ("status", "error_class"),
    [(429, NodeThrottledError), (500, NodeTransientError), (503, NodeTransientError)],
)
def test_throttling_and_outages_are_retried_even_when_refusals_are_tolerated(status, error_class):
    with pytest.raises(error_class):
        _create(_Response(status, None, text="down"), tolerate_refusal=True)


@pytest.mark.parametrize(
    ("status", "error_class"),
    [(400, NodePermanentError), (422, NodePermanentError), (403, NodeCredentialError)],
)
def test_a_refusal_raises_its_contract_class(status, error_class):
    with pytest.raises(error_class):
        _create(_Response(status, {"error": {"code": "BAD_REQUEST", "message": "no"}}))


@pytest.mark.parametrize("code", ["QUEUE_NOT_FOUND", "REVIEW_TYPE_NOT_FOUND"])
def test_unknown_configuration_is_permanent_not_retried(code):
    with pytest.raises(NodePermanentError):
        _create(_Response(404, {"error": {"code": code, "message": f"{code}: nope"}}))


def test_a_tolerated_refusal_is_reported_with_the_reason():
    created, _ = _create(
        _Response(404, {"error": {"code": "QUEUE_NOT_FOUND", "message": "Queue legal not found"}}),
        tolerate_refusal=True,
    )
    assert (created.outcome, created.status, created.message) == (
        "refused",
        404,
        "Queue legal not found",
    )
