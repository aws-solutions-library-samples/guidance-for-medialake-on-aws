"""Request-contract bounds."""

from __future__ import annotations

import pytest
from domain.models import (
    BODY_MAX_LENGTH,
    INSTRUCTIONS_MAX_LENGTH,
    MAX_MENTIONS_PER_COMMENT,
    NOTES_MAX_LENGTH,
)
from pydantic import ValidationError

from models import (
    CreateCommentRequest,
    CreateReviewRequest,
    DecisionRequest,
    ReviewTypeRequest,
    UpdateChecklistRequest,
)


@pytest.mark.parametrize(
    ("model", "field", "limit", "extra"),
    [
        (DecisionRequest, "notes", NOTES_MAX_LENGTH, {"decision": "approve"}),
        (CreateCommentRequest, "body", BODY_MAX_LENGTH, {}),
        (
            CreateReviewRequest,
            "instructions",
            INSTRUCTIONS_MAX_LENGTH,
            {"title": "t", "typeId": "x"},
        ),
    ],
)
def test_free_text_is_bounded(model, field, limit, extra):
    model.model_validate({**extra, field: "x" * limit})
    with pytest.raises(ValidationError):
        model.model_validate({**extra, field: "x" * (limit + 1)})


def test_mentions_are_deduplicated_and_capped():
    req = CreateCommentRequest.model_validate({"body": "hi", "mentions": ["u1", "u1", " u2 ", ""]})
    assert req.mentions == ["u1", "u2"]
    with pytest.raises(ValidationError):
        CreateCommentRequest.model_validate(
            {"body": "hi", "mentions": [f"u{i}" for i in range(MAX_MENTIONS_PER_COMMENT + 1)]}
        )


def test_assignees_are_deduplicated():
    req = CreateReviewRequest.model_validate(
        {"title": "t", "typeId": "x", "assignees": ["u1", "u1", "u2"]}
    )
    assert req.assignees == ["u1", "u2"]


def test_the_checklist_is_bounded():
    with pytest.raises(ValidationError):
        UpdateChecklistRequest.model_validate(
            {"checklist": [{"itemId": str(i), "checked": True} for i in range(51)]}
        )


@pytest.mark.parametrize(
    "bad",
    [
        {"defaultSlaHours": 0},
        {"defaultSlaHours": -5},
        {"maxRevisionCycles": 0},
        {"allowedDecisions": []},
    ],
)
def test_review_type_configuration_is_bounded(bad):
    with pytest.raises(ValidationError):
        ReviewTypeRequest.model_validate({"name": "n", **bad})


# --- RV-013: canonical UTC instants ----------------------------------------------------


def test_an_offset_due_date_is_stored_in_utc():
    req = CreateReviewRequest.model_validate(
        {"title": "t", "typeId": "x", "dueAt": "2026-12-01T09:00:00-08:00"}
    )
    assert req.due_at == "2026-12-01T17:00:00Z"


@pytest.mark.parametrize("bad", ["2026-12-01", "2026-12-01T09:00:00", "9", "soon"])
def test_a_due_date_without_a_timezone_is_refused(bad):
    with pytest.raises(ValidationError):
        CreateReviewRequest.model_validate({"title": "t", "typeId": "x", "dueAt": bad})


def test_schedule_expressions_are_built_in_utc():
    from infra.scheduler import _at_expression

    assert _at_expression("2026-12-01T09:00:00-08:00") == "at(2026-12-01T17:00:00)"
    assert _at_expression("2026-12-01T10:00:00+05:00") == "at(2026-12-01T05:00:00)"
    with pytest.raises(ValueError):
        _at_expression("2026-12-01T09:00:00")


# --- RV-025 / RV-055: cursors and sort ------------------------------------------------


@pytest.mark.parametrize(
    "cursor",
    [
        "not base64 !!",
        __import__("base64").urlsafe_b64encode(b"not json").decode(),
        __import__("base64").urlsafe_b64encode(b'{"a": 1}').decode(),
        __import__("base64").urlsafe_b64encode(b"[1, 2]").decode(),
    ],
)
def test_a_bad_search_cursor_is_a_400(cursor):
    from domain.errors import InvalidCursorError
    from infra.search_gateway import _decode_after

    with pytest.raises(InvalidCursorError) as exc:
        _decode_after(cursor)
    assert exc.value.status_code == 400


@pytest.mark.parametrize(
    "payload",
    [
        {"offset": 3},
        {"after": []},
        {"after": {"TENANT#t#ASSIGNEE#USER#u": {"PK": "x"}}},
        {"after": {"pk-a": {"PK": "p", "SK": "s", "GSI2PK": "pk-b", "GSI2SK": "g"}}},
    ],
)
def test_a_bad_queue_cursor_is_a_400(payload):
    import base64
    import json

    from domain.errors import InvalidCursorError
    from infra.repositories import ReviewRepository

    cursor = base64.urlsafe_b64encode(json.dumps(payload).encode()).decode()
    with pytest.raises(InvalidCursorError):
        ReviewRepository._decode_actor_cursor(cursor)


def test_a_cursor_the_gateway_issued_round_trips():
    from infra.search_gateway import _decode_after, _encode_after, _sort_clause

    values = [False, "P2", "2026-12-01T00:00:00Z", "2026-11-01T00:00:00Z", "rev_1"]
    assert len(values) == len(_sort_clause())
    assert _decode_after(_encode_after(values)) == values


def test_the_search_sort_ends_with_a_unique_tiebreaker():
    from infra.search_gateway import _sort_clause

    assert list(_sort_clause()[-1]) == ["id"]


# --- RV-050: schedule names fit the Scheduler limit ----------------------------------


def test_a_schedule_name_never_exceeds_64_characters(monkeypatch):
    from infra.scheduler import SCHEDULE_NAME_MAX, _schedule_name

    monkeypatch.setenv("RESOURCE_PREFIX", "p" * 10)
    monkeypatch.setenv("ENVIRONMENT", "e" * 20)
    agent_id = "3f2c9a1e-7b4d-4c1a-9e8f-0123456789ab"
    timeout = _schedule_name(agent_id, "timeout")
    sla = _schedule_name(agent_id, "sla")
    assert len(timeout) <= SCHEDULE_NAME_MAX and len(sla) <= SCHEDULE_NAME_MAX
    assert timeout.startswith("pppppppppp-eeeeeeeeeeeeeeeeeeee-reviews-")
    assert timeout != sla
    assert _schedule_name(agent_id, "timeout") == timeout  # deterministic


def test_a_short_schedule_name_stays_readable(monkeypatch):
    from infra.scheduler import _schedule_name

    monkeypatch.setenv("RESOURCE_PREFIX", "ml")
    monkeypatch.setenv("ENVIRONMENT", "dev")
    assert _schedule_name("rev_0123456789abcdef", "timeout") == (
        "ml-dev-reviews-timeout-rev_0123456789abcdef"
    )


# --- RV-058: the failure cause stays valid JSON ---------------------------------------


def test_a_long_failure_cause_is_valid_bounded_json():
    import json

    from infra.sfn_callback import CAUSE_MAX, bounded_cause

    decisions = [
        {"subjectKey": f"s{i}", "decision": "approved", "pad": "x" * 200} for i in range(500)
    ]
    text = bounded_cause("cancelled by requester", decisions)
    assert len(text) <= CAUSE_MAX
    parsed = json.loads(text)
    assert parsed["truncated"] is True
    assert parsed["subjectDecisionCount"] == 500
    assert 0 < len(parsed["subjectDecisions"]) < 500


def test_a_small_failure_cause_is_unchanged():
    import json

    from infra.sfn_callback import bounded_cause

    parsed = json.loads(bounded_cause("timed out", [{"subjectKey": "s1", "decision": "approved"}]))
    assert parsed == {
        "cause": "timed out",
        "subjectDecisions": [{"subjectKey": "s1", "decision": "approved"}],
    }


# --- RV-047: lifecycle and audit state reach the wire --------------------------------


def test_lifecycle_and_audit_state_is_serialized():
    from domain.models import Review, ReviewAsset
    from service import review_to_response

    review = Review(
        review_id="r1",
        tenant_id="t1",
        title="t",
        type_id="general",
        queue_id="general",
        assets=[ReviewAsset(asset_id="a1")],
        sla_breached_at="2026-11-01T00:00:00Z",
        cancel_reason="asset_deleted",
        timed_out=True,
        timeout_result="fail",
        identity_deferred_until="2026-12-01T00:00:00Z",
        identity_deferred_reason="need more frames",
        identity_deferred_by="reviewer-1",
        identity_redactions=[
            {"erasure_id": "er-1", "entity_id": "ent-secret", "redacted_at": "2026-11-02T00:00:00Z"}
        ],
    )
    wire = review_to_response(review).model_dump(mode="json", by_alias=True)
    assert wire["slaBreachedAt"] == "2026-11-01T00:00:00Z"
    assert wire["cancelReason"] == "asset_deleted"
    assert wire["timedOut"] is True and wire["timeoutResult"] == "fail"
    assert wire["identityDeferredUntil"] == "2026-12-01T00:00:00Z"
    assert wire["identityDeferredReason"] == "need more frames"
    # The redaction trail is not exposed until the owner decides.
    assert "identityRedactions" not in wire
    assert "ent-secret" not in str(wire)


def test_default_deadlines_use_the_canonical_form():
    """RV-013: default and explicit deadlines must sort correctly as strings."""
    import re

    import deps

    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", deps.clock().plus_hours_iso(24))


@pytest.mark.parametrize(
    ("cause", "decisions"),
    [
        ("😀" * 3000, []),  # escapes to ~36,000 characters with no decisions to drop
        ("😀" * 3000, [{"subjectKey": f"s{i}", "decision": "approved"} for i in range(50)]),
        ("x" * 40_000, []),
    ],
)
def test_an_escaped_reason_still_fits_the_cause_limit(cause, decisions):
    """A reason that escapes to far more than its length still fits the cause limit as valid JSON."""
    import json

    from infra.sfn_callback import CAUSE_MAX, bounded_cause

    text = bounded_cause(cause, decisions)
    assert len(text) <= CAUSE_MAX
    parsed = json.loads(text)
    assert parsed["truncated"] is True
    assert parsed["cause"] and cause.startswith(parsed["cause"])
