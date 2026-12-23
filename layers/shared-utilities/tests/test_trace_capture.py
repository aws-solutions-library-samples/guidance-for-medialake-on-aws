"""X-Ray metadata summaries (shared_utilities.trace_capture).

What these pin: a response that carries presigned media URLs reaches the trace with
every URL and signature masked, and a body far too large for an X-Ray segment is
reduced to its shape (counts and keys) under the metadata cap.
"""

from __future__ import annotations

import json

import pytest
from shared_utilities.log_redaction import REDACTED
from shared_utilities.trace_capture import (
    BODY_NOT_TRACED,
    TRACE_METADATA_MAX_BYTES,
    omit_response_body,
    request_summary,
    reset_omit_response_body,
    response_summary,
)

SIG_V2_URL = (
    "https://bucket.s3.amazonaws.com/media/seg-0001.ts"
    "?AWSAccessKeyId=ASIAABCDEFGHIJKLMNOP&Signature=c2lnbmF0dXJlLXNlbnRpbmVs"
    "&x-amz-security-token=IQoJb3JpZ2luX2VjEXAMPLETOKENsentinel&Expires=1767225600"
)
SIG_V4_URL = (
    "https://bucket.s3.us-east-1.amazonaws.com/media/seg-0002.ts"
    "?X-Amz-Algorithm=AWS4-HMAC-SHA256&X-Amz-Credential=ASIAABCDEFGHIJKLMNOP%2F20260101"
    "&X-Amz-Date=20260101T000000Z&X-Amz-Expires=3600&X-Amz-SignedHeaders=host"
    "&X-Amz-Security-Token=IQoJsentinelTOKEN&X-Amz-Signature=abcdef0123456789sentinel"
)

LEAKS = (
    "c2lnbmF0dXJlLXNlbnRpbmVs",
    "ASIAABCDEFGHIJKLMNOP",
    "IQoJb3JpZ2luX2VjEXAMPLETOKENsentinel",
    "IQoJsentinelTOKEN",
    "abcdef0123456789sentinel",
    "AWSAccessKeyId",
    "X-Amz-Signature",
)


def _segment(index: int, url: str = SIG_V2_URL) -> dict:
    return {
        "object_id": f"obj-{index:04d}",
        "timerange": f"[{index * 6}:0_{index * 6 + 6}:0)",
        "get_urls": [{"url": url, "label": "s3"}],
    }


def _proxy(body, headers=None) -> dict:
    return {
        "statusCode": 200,
        "headers": headers or {"Content-Type": "application/json"},
        "body": json.dumps(body),
    }


def _assert_no_leak(summary) -> str:
    text = json.dumps(summary)
    for leak in LEAKS:
        assert leak not in text, leak
    return text


def test_segments_response_is_captured_with_presigned_urls_redacted():
    response = _proxy([_segment(1, SIG_V2_URL), _segment(2, SIG_V4_URL)])
    summary = response_summary(response)

    text = _assert_no_leak(summary)
    assert "seg-0001.ts" not in text  # get_urls goes whole, path included
    assert summary["status_code"] == 200
    assert summary["body_bytes"] == len(response["body"])
    # Small enough to keep whole: the useful fields survive, get_urls does not.
    assert summary["body"][0]["object_id"] == "obj-0001"
    assert summary["body"][0]["timerange"] == "[6:0_12:0)"
    assert summary["body"][0]["get_urls"] == REDACTED


def test_presigned_url_outside_get_urls_is_still_masked():
    summary = response_summary(_proxy({"playback": {"href": SIG_V4_URL}}))
    text = _assert_no_leak(summary)
    assert "bucket.s3.us-east-1.amazonaws.com/media/" in text


def test_large_segments_body_is_summarised_by_shape_under_the_cap():
    body = [_segment(i) for i in range(600)]
    response = _proxy(body)
    # Well over the 64 KB X-Ray segment document limit: the shape that failed.
    assert len(response["body"]) > 64 * 1024

    summary = response_summary(response)

    _assert_no_leak(summary)
    assert summary["body"]["type"] == "list"
    assert summary["body"]["count"] == 600
    assert len(summary["body"]["sample"]) == 2
    assert summary["body"]["sample"][0]["object_id"] == "obj-0000"
    assert len(json.dumps(summary).encode()) < TRACE_METADATA_MAX_BYTES


def test_large_dict_body_keeps_keys_and_list_counts():
    body = {"items": [_segment(i) for i in range(300)], "next": "x" * 5000, "total": 300}
    summary = response_summary(_proxy(body))
    _assert_no_leak(summary)
    assert summary["body"]["items"] == {"count": 300}
    assert summary["body"]["total"] == 300
    assert len(summary["body"]["next"]) < 400
    assert len(json.dumps(summary).encode()) < TRACE_METADATA_MAX_BYTES


def test_signed_cookie_and_authorization_headers_are_masked():
    response = {
        "statusCode": 200,
        "headers": {
            "Set-Cookie": "CloudFront-Signature=sigSENTINEL123; Path=/; Secure",
            "Authorization": "Bearer abcdefghijklmnop",
            "Content-Type": "application/json",
        },
        "multiValueHeaders": {
            "Set-Cookie": [
                "CloudFront-Policy=policySENTINEL; Path=/",
                "CloudFront-Key-Pair-Id=K2EXAMPLE; Path=/",
            ]
        },
        "body": "{}",
    }
    summary = response_summary(response)
    text = json.dumps(summary)
    for leak in ("sigSENTINEL123", "abcdefghijklmnop", "policySENTINEL", "K2EXAMPLE"):
        assert leak not in text
    assert summary["headers"]["Content-Type"] == "application/json"


def test_non_json_and_base64_bodies_report_size_only():
    text = response_summary({"statusCode": 200, "headers": {}, "body": "<html>" * 10})
    assert text["body"] == {"type": "text", "bytes": 60}
    binary = response_summary(
        {"statusCode": 200, "headers": {}, "body": "AAAA", "isBase64Encoded": True}
    )
    assert binary["body"] is None
    assert binary["body_bytes"] == 4


def test_non_proxy_return_value_is_summarised_as_a_value():
    summary = response_summary({"batchItemFailures": [{"itemIdentifier": "m-1"}]})
    assert summary == {"value": {"batchItemFailures": [{"itemIdentifier": "m-1"}]}}


def test_request_summary_never_carries_headers_or_body():
    event = {
        "httpMethod": "GET",
        "resource": "/media/{proxy+}",
        "path": "/media/tams/a-1/flows/f-1/segments",
        "headers": {"Authorization": "Bearer abcdefghijklmnop", "Cookie": "s=1"},
        "pathParameters": {"proxy": "tams/a-1/flows/f-1/segments"},
        "queryStringParameters": {"timerange": "[0:0_60:0)", "next": SIG_V4_URL},
        "body": '{"password": "hunter2"}',
    }
    summary = request_summary(event)
    text = _assert_no_leak(summary)
    assert "abcdefghijklmnop" not in text
    assert "hunter2" not in text
    assert summary["resource"] == "/media/{proxy+}"
    assert summary["query_parameters"]["timerange"] == "[0:0_60:0)"
    assert summary["body_bytes"] == len(event["body"])


SHOWN_ONCE = "shownOnceMarker0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKL"


@pytest.fixture(autouse=True)
def _no_omit_carried_between_tests():
    reset_omit_response_body()
    yield
    reset_omit_response_body()


def _shown_once_response() -> dict:
    return _proxy(
        {"data": {"name": "eventKey", "value": SHOWN_ONCE}},
        {"Content-Type": "application/json", "Cache-Control": "no-store"},
    )


def test_a_handler_that_asks_keeps_its_body_out_of_the_trace():
    """A value shown once sits under a plain key (``value``) the redactor does not know."""
    response = _shown_once_response()
    omit_response_body()

    summary = response_summary(response)

    assert SHOWN_ONCE not in json.dumps(summary)
    assert summary["body"] == BODY_NOT_TRACED
    assert summary["status_code"] == 200
    assert summary["body_bytes"] == len(response["body"])


def test_the_same_body_is_summarised_when_the_handler_did_not_ask():
    """The redactor goes by key name and lets ``value`` through: why a handler must ask."""
    summary = response_summary(_shown_once_response())

    assert summary["body"] == {"data": {"name": "eventKey", "value": SHOWN_ONCE}}


def test_a_no_store_response_keeps_its_redacted_summary_unless_the_handler_asks():
    """Media answers are ``no-store`` and keep a summary with their signed URLs masked."""
    response = _proxy(
        [_segment(1, SIG_V2_URL)],
        {"Content-Type": "application/json", "Cache-Control": "private, no-store"},
    )

    summary = response_summary(response)

    _assert_no_leak(summary)
    assert summary["body"][0]["object_id"] == "obj-0001"


def test_asking_covers_a_response_that_is_not_an_api_answer():
    omit_response_body()

    summary = response_summary({"ok": True, "result": {"value": SHOWN_ONCE}})

    assert summary == {"value": BODY_NOT_TRACED}


def test_asking_with_no_body_says_none():
    omit_response_body()

    summary = response_summary({"statusCode": 204, "headers": {}})

    assert summary["body"] is None


def test_the_ask_is_forgotten_after_a_reset():
    omit_response_body()
    reset_omit_response_body()

    summary = response_summary(_shown_once_response())

    assert summary["body"] != BODY_NOT_TRACED


def test_summaries_never_raise():
    class Boom:
        def __str__(self):
            raise RuntimeError("no")

    assert response_summary({"statusCode": 200, "body": Boom()}) == {"error": "RuntimeError"}
    assert request_summary("not an event") == {"type": "str"}
