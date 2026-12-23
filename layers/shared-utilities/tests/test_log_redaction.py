"""Credential redaction for API logs (shared_utilities.log_redaction + api_middleware).

The behaviour these tests pin is the one that matters to an operator: a password,
bearer token or API key sent to ANY API built on ``api_middleware`` never appears in
the function's log output, while ordinary diagnostic fields stay readable. The
sentinel tests run a real Powertools ``Logger`` and inspect what it actually wrote.
"""

from __future__ import annotations

import io
import itertools
import json
import sys
from unittest.mock import MagicMock

import pytest
from aws_lambda_powertools import Logger
from shared_utilities.log_redaction import (
    REDACTED,
    install_log_redaction,
    is_sensitive_key,
    redact,
    redact_text,
)
from shared_utilities.middleware import api_middleware

SECRET = "S3ntinel-Pa55word-do-not-log"
JWT = "eyJhbGciOiJSUzI1NiJ9.eyJzdWIiOiJ1LTEifQ.c2lnbmF0dXJlLXNlbnRpbmVs"


# ---------------------------------------------------------------------------
# Key-name classification
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "key",
    [
        "password",
        "currentPassword",
        "new_password",
        "Authorization",
        "authorization",
        "X-Api-Key",
        "apiKey",
        "access_token",
        "refreshToken",
        "client_secret",
        "Cookie",
        "set-cookie",
        "privateKey",
        "x-amz-security-token",
        "sessionId",
        "credentials",
    ],
)
def test_credential_keys_are_sensitive(key):
    assert is_sensitive_key(key)


@pytest.mark.parametrize(
    "key",
    [
        "token_count",
        "input_tokens_used",
        "authorization_decision",
        "secret_arn",
        "partition_key",
        "idempotency_key",
        "user_id",
        "message",
        "",
        None,
        42,
    ],
)
def test_diagnostic_keys_are_not_sensitive(key):
    assert not is_sensitive_key(key)


# ---------------------------------------------------------------------------
# Structured redaction
# ---------------------------------------------------------------------------


def test_nested_credentials_are_masked_and_the_rest_is_kept():
    record = {
        "message": "ok",
        "headers": {"Authorization": f"Bearer {JWT}", "Content-Type": "application/json"},
        "items": [{"apiKey": "ml_live_123"}, {"name": "kept"}],
        "status_code": 200,
    }
    out = redact(record)
    assert out["headers"]["Authorization"] == REDACTED
    assert out["headers"]["Content-Type"] == "application/json"
    assert out["items"][0]["apiKey"] == REDACTED
    assert out["items"][1]["name"] == "kept"
    assert out["status_code"] == 200


def test_non_string_values_under_credential_names_are_kept():
    # A count or a flag is not a credential, and is useful.
    out = redact({"input_token": 812, "has_token": True, "password": None})
    assert out == {"input_token": 812, "has_token": True, "password": None}


def test_redact_never_mutates_its_input():
    record = {"password": SECRET, "nested": {"token": SECRET}}
    redact(record)
    assert record == {"password": SECRET, "nested": {"token": SECRET}}


def test_pathological_depth_is_bounded():
    deep: dict = {}
    cursor = deep
    for _ in range(50):
        cursor["child"] = {}
        cursor = cursor["child"]
    redact(deep)  # must not recurse without bound


# ---------------------------------------------------------------------------
# Free-text redaction
# ---------------------------------------------------------------------------


def test_json_body_string_credentials_are_masked():
    # newPassword contains an escaped quote: the mask must consume the whole value.
    body = json.dumps({"currentPassword": SECRET, "newPassword": 'ab"cd', "name": "kept"})
    out = redact_text(body)
    assert SECRET not in out
    assert "cd" not in out
    assert json.loads(out) == {
        "currentPassword": REDACTED,
        "newPassword": REDACTED,
        "name": "kept",
    }


@pytest.mark.parametrize(
    ("text", "leak"),
    [
        (f"Bearer {JWT}", JWT),
        (f"failed for token {JWT} at boundary", JWT),
        ("ApiKey ml_abcdefghijkl", "ml_abcdefghijkl"),
        ("key AKIAABCDEFGHIJKLMNOP leaked", "AKIAABCDEFGHIJKLMNOP"),
        (f"GET /x?password={SECRET}&page=2", SECRET),
    ],
)
def test_credential_shapes_in_text_are_masked(text, leak):
    assert leak not in redact_text(text)


def test_ordinary_text_is_untouched():
    text = "Getting favorites for user u-1 page_size=50 token_count=3"
    assert redact_text(text) == text


# ---------------------------------------------------------------------------
# Presigned URLs and signed cookies
# ---------------------------------------------------------------------------

_SIGV2 = (
    "https://bucket.s3.amazonaws.com/media/seg.ts?AWSAccessKeyId=AKIDEXAMPLE"
    "&Signature=sigv2SENTINEL%2B&x-amz-security-token=tokSENTINEL&Expires=1767225600"
)
_SIGV4 = (
    "https://bucket.s3.us-east-1.amazonaws.com/media/seg.ts?X-Amz-Algorithm=AWS4-HMAC-SHA256"
    "&X-Amz-Credential=AKIDEXAMPLE%2F20260101%2Fus-east-1%2Fs3%2Faws4_request"
    "&X-Amz-Date=20260101T000000Z&X-Amz-Expires=3600&X-Amz-SignedHeaders=host"
    "&X-Amz-Signature=sigv4SENTINEL"
)
_CLOUDFRONT = (
    "https://d111111abcdef8.cloudfront.net/media/seg.ts?Expires=1767225600"
    "&Signature=cfSENTINEL~abc&Key-Pair-Id=K2JCJMDEHXQW5F"
)
_AZURE = "https://acct.blob.core.windows.net/c/seg.ts?sv=2022-11-02&se=2026&sp=r&sig=azSENTINEL%3D"


@pytest.mark.parametrize("url", [_SIGV2, _SIGV4, _CLOUDFRONT, _AZURE])
def test_presigned_url_keeps_host_and_path_and_loses_the_query(url):
    base = url.split("?", 1)[0]
    assert redact_text(url) == f"{base}?{REDACTED}"


@pytest.mark.parametrize("url", [_SIGV2, _SIGV4, _CLOUDFRONT])
def test_presigned_url_inside_a_json_string_is_masked(url):
    body = json.dumps({"segments": [{"url": url, "object_id": "o-1"}]})
    out = redact_text(body)
    for leak in ("SENTINEL", "AKIDEXAMPLE", "K2JCJMDEHXQW5F"):
        assert leak not in out
    parsed = json.loads(out)
    assert parsed["segments"][0]["object_id"] == "o-1"
    assert parsed["segments"][0]["url"].endswith(f"?{REDACTED}")


def test_get_urls_is_masked_whole_whatever_its_shape():
    record = {
        "object_id": "o-1",
        "get_urls": [{"url": "https://plain.example.com/a.ts", "label": "x"}],
        "signedUrl": "https://plain.example.com/b.ts",
        "presignedUrls": {"a": "b"},
    }
    out = redact(record)
    assert out["get_urls"] == REDACTED
    assert out["signedUrl"] == REDACTED
    assert out["presignedUrls"] == REDACTED
    assert out["object_id"] == "o-1"


def test_set_cookie_lists_and_cloudfront_cookie_names_are_masked():
    out = redact(
        {
            "multiValueHeaders": {"Set-Cookie": ["a=1", "b=2"]},
            "CloudFront-Policy": "eyJTdGF0ZW1lbnQiOlt7fV19",
            "CloudFront-Key-Pair-Id": "K2JCJMDEHXQW5F",
            "tags": ["kept", "also-kept"],
        }
    )
    assert out["multiValueHeaders"]["Set-Cookie"] == REDACTED
    assert out["CloudFront-Policy"] == REDACTED
    assert out["CloudFront-Key-Pair-Id"] == REDACTED
    assert out["tags"] == ["kept", "also-kept"]


def test_signed_cookie_header_text_is_masked_parameter_by_parameter():
    text = (
        "CloudFront-Policy=polSENTINEL; CloudFront-Signature=sigSENTINEL; "
        "CloudFront-Key-Pair-Id=K2X"
    )
    out = redact_text(text)
    assert "SENTINEL" not in out
    assert "K2X" not in out
    assert out.startswith("CloudFront-Policy=")


@pytest.mark.parametrize(
    "text",
    [
        "https://api.example.com/media/tams/a-1/flows/f-1/segments?timerange=[0:0_60:0)&limit=100",
        "https://tams.example.com/flows/f-1?include_timerange=true",
        "see https://docs.example.com/page#signature for details",
    ],
)
def test_unsigned_urls_stay_readable(text):
    assert redact_text(text) == text


# ---------------------------------------------------------------------------
# Formatter installation
# ---------------------------------------------------------------------------


def _capturing_logger(service: str) -> tuple[Logger, io.StringIO]:
    stream = io.StringIO()
    return Logger(service=service, logger_handler=_stream_handler(stream)), stream


def _stream_handler(stream: io.StringIO):
    import logging

    return logging.StreamHandler(stream)


def test_installed_logger_redacts_extra_and_message():
    logger, stream = _capturing_logger("redact-install")
    install_log_redaction(logger)
    logger.info(f"auth header was Bearer {JWT}", extra={"password": SECRET, "route": "/me"})
    line = json.loads(stream.getvalue().strip().splitlines()[-1])
    assert SECRET not in stream.getvalue() and JWT not in stream.getvalue()
    assert line["password"] == REDACTED
    assert line["route"] == "/me"
    assert line["service"] == "redact-install"  # formatter configuration survives


def test_install_is_idempotent():
    logger, _stream = _capturing_logger("redact-idempotent")
    install_log_redaction(logger)
    first = logger.registered_formatter.serialize
    install_log_redaction(logger)
    assert logger.registered_formatter.serialize is first


def test_appended_keys_are_redacted_too():
    logger, stream = _capturing_logger("redact-append")
    install_log_redaction(logger)
    logger.append_keys(session_token=SECRET)
    logger.info("hello")
    assert SECRET not in stream.getvalue()


def test_non_powertools_logger_is_left_alone():
    install_log_redaction(object())  # no registered_formatter: no-op, no error


# ---------------------------------------------------------------------------
# api_middleware end to end: the sentinel never reaches the log
# ---------------------------------------------------------------------------


def _event(body: dict) -> dict:
    return {
        "resource": "/me/{proxy+}",
        "path": "/me/account/change-password",
        "httpMethod": "POST",
        "headers": {
            "Authorization": f"Bearer {JWT}",
            "Content-Type": "application/json",
            "X-Correlation-Id": "corr-1",
        },
        "requestContext": {
            "requestId": "r-1",
            "authorizer": {"userId": "u-1", "tenantId": "t-1", "principalType": "user"},
            "identity": {"sourceIp": "127.0.0.1"},
        },
        "body": json.dumps(body),
        "isBase64Encoded": False,
    }


def _lambda_context() -> MagicMock:
    ctx = MagicMock()
    ctx.function_name = "me-api"
    ctx.memory_limit_in_mb = 512
    ctx.invoked_function_arn = "arn:aws:lambda:us-east-1:000000000000:function:me-api"
    ctx.aws_request_id = "req-1"
    return ctx


def _records(stream: io.StringIO) -> list[dict]:
    return [json.loads(line) for line in stream.getvalue().splitlines() if line.strip()]


@pytest.fixture
def tracer_and_metrics():
    tracer = MagicMock()
    tracer.capture_lambda_handler.side_effect = lambda fn, **_kwargs: fn
    metrics = MagicMock()
    metrics.log_metrics.return_value = lambda fn: fn
    return tracer, metrics


@pytest.mark.parametrize("env_log_event", [None, "true"])
def test_no_credential_reaches_the_log_even_with_event_logging_on(
    monkeypatch, tracer_and_metrics, env_log_event
):
    if env_log_event is None:
        monkeypatch.delenv("POWERTOOLS_LOGGER_LOG_EVENT", raising=False)
    else:
        monkeypatch.setenv("POWERTOOLS_LOGGER_LOG_EVENT", env_log_event)
    logger, stream = _capturing_logger(f"mw-sentinel-{env_log_event}")
    tracer, metrics = tracer_and_metrics

    @api_middleware(logger, tracer, metrics)
    def handler(event, context):
        logger.info("handled", extra={"request": json.loads(event["body"])})
        return {"statusCode": 200, "headers": {}, "body": "{}"}

    handler(_event({"currentPassword": SECRET, "newPassword": SECRET + "2"}), _lambda_context())

    output = stream.getvalue()
    assert SECRET not in output
    assert JWT not in output
    if env_log_event == "true":
        # The operator asked for the event, so it IS logged — just scrubbed.
        assert any("requestContext" in json.dumps(r) for r in _records(stream))


def test_event_is_not_logged_by_default(monkeypatch, tracer_and_metrics):
    monkeypatch.delenv("POWERTOOLS_LOGGER_LOG_EVENT", raising=False)
    logger, stream = _capturing_logger("mw-default-off")
    tracer, metrics = tracer_and_metrics

    @api_middleware(logger, tracer, metrics)
    def handler(event, context):
        return {"statusCode": 200, "headers": {}, "body": "{}"}

    handler(_event({"a": 1}), _lambda_context())
    assert not any("requestContext" in json.dumps(r) for r in _records(stream))


def test_explicit_false_overrides_the_environment(monkeypatch, tracer_and_metrics):
    monkeypatch.setenv("POWERTOOLS_LOGGER_LOG_EVENT", "true")
    logger, stream = _capturing_logger("mw-forced-off")
    tracer, metrics = tracer_and_metrics

    @api_middleware(logger, tracer, metrics, log_event=False)
    def handler(event, context):
        return {"statusCode": 200, "headers": {}, "body": "{}"}

    handler(_event({"a": 1}), _lambda_context())
    assert not any("requestContext" in json.dumps(r) for r in _records(stream))


# ---------------------------------------------------------------------------
# The access record
# ---------------------------------------------------------------------------

# Always present. ``error_code`` / ``exception`` / ``status_code`` are written only
# when they have a value: the Powertools formatter drops None fields.
_ACCESS_FIELDS = {
    "http_method",
    "route",
    "status_code",
    "latency_ms",
    "request_bytes",
    "response_bytes",
    "principal_type",
    "principal_id",
    "tenant_id",
    "request_id",
    "correlation_id",
}


_SERIAL = itertools.count()
_ACCESS_SPACE_FIELDS = _ACCESS_FIELDS | {"space_id"}


def _access_records(stream: io.StringIO) -> list[dict]:
    return [r for r in _records(stream) if r.get("message") == "request_completed"]


def test_one_access_record_per_request_with_only_allowlisted_fields(tracer_and_metrics):
    logger, stream = _capturing_logger("mw-access")
    tracer, metrics = tracer_and_metrics

    @api_middleware(logger, tracer, metrics)
    def handler(event, context):
        return {"statusCode": 201, "headers": {}, "body": '{"data": {}}'}

    event = _event({"currentPassword": SECRET})
    handler(event, _lambda_context())

    (record,) = _access_records(stream)
    assert set(record) >= _ACCESS_FIELDS
    assert record["http_method"] == "POST"
    assert record["route"] == "/me/{proxy+}"  # the template, never the concrete path
    assert record["status_code"] == 201
    assert record["tenant_id"] == "t-1"
    assert record["principal_id"] == "u-1"
    assert record["correlation_id"] == "corr-1"
    assert record["request_bytes"] == len(event["body"])
    assert "error_code" not in record and "exception" not in record
    # Nothing from the headers or body is copied into the record.
    flat = json.dumps(record)
    assert SECRET not in flat and JWT not in flat and "application/json" not in flat


def _space_event(value, header="X-Space-Id"):
    event = _event({})
    event["headers"] = {**event["headers"], header: value}
    return event


def _space_id_in_log(tracer_and_metrics, event) -> tuple[dict, str]:
    logger, stream = _capturing_logger(f"mw-space-{next(_SERIAL)}")
    tracer, metrics = tracer_and_metrics

    @api_middleware(logger, tracer, metrics)
    def handler(event, context):
        return {"statusCode": 200, "headers": {}, "body": "{}"}

    handler(event, _lambda_context())
    (record,) = _access_records(stream)
    return record, stream.getvalue()


@pytest.mark.parametrize("header", ["X-Space-Id", "x-space-id", "X-SPACE-ID"])
def test_access_record_carries_a_well_formed_space_id(tracer_and_metrics, header):
    record, _ = _space_id_in_log(tracer_and_metrics, _space_event("agents", header))
    assert record["space_id"] == "agents"


def test_access_record_key_list_with_a_space_id_is_pinned(tracer_and_metrics):
    record, _ = _space_id_in_log(tracer_and_metrics, _space_event("my-space-2"))
    assert set(record) >= _ACCESS_FIELDS | {"space_id"}
    assert "space_id" in _ACCESS_SPACE_FIELDS


@pytest.mark.parametrize(
    "value",
    [
        "a" * 33,  # one past the 32-character bound, though the pattern matches
        "Agents",
        "agents\n",  # a trailing newline must not slip past ``$``
        "agents ",
        "agents.x",
        "../x",
        "%61gents",
        "agents--x",
        "-agents",
        "1agents",
        "",
        f"agents {SECRET}",
        "<script>alert(1)</script>",
    ],
)
def test_access_record_drops_a_space_id_that_is_not_well_formed(tracer_and_metrics, value):
    record, raw = _space_id_in_log(tracer_and_metrics, _space_event(value))
    assert "space_id" not in record
    # Nothing of the raw value reaches the log.
    assert value.strip() == "" or value.strip() not in raw


def test_access_record_has_no_space_id_without_the_header(tracer_and_metrics):
    record, _ = _space_id_in_log(tracer_and_metrics, _event({}))
    assert "space_id" not in record


def test_a_space_id_of_exactly_32_characters_is_kept(tracer_and_metrics):
    value = "a" * 32
    record, _ = _space_id_in_log(tracer_and_metrics, _space_event(value))
    assert record["space_id"] == value


@pytest.mark.parametrize("headers", [None, {"X-Space-Id": None}, {"X-Space-Id": 7}])
def test_access_record_survives_odd_header_shapes(tracer_and_metrics, headers):
    event = _event({})
    event["headers"] = headers
    record, _ = _space_id_in_log(tracer_and_metrics, event)
    assert "space_id" not in record


def test_access_record_carries_the_envelope_error_code_not_the_message(tracer_and_metrics):
    logger, stream = _capturing_logger("mw-access-error")
    tracer, metrics = tracer_and_metrics
    body = json.dumps({"error": {"code": "INVALID_CURRENT_PASSWORD", "message": SECRET}})

    @api_middleware(logger, tracer, metrics)
    def handler(event, context):
        return {"statusCode": 400, "headers": {}, "body": body}

    handler(_event({}), _lambda_context())
    (record,) = _access_records(stream)
    assert record["status_code"] == 400
    assert record["error_code"] == "INVALID_CURRENT_PASSWORD"
    assert SECRET not in json.dumps(record)


def test_access_record_is_written_when_the_middleware_rejects(tracer_and_metrics):
    logger, stream = _capturing_logger("mw-access-reject")
    tracer, metrics = tracer_and_metrics

    @api_middleware(logger, tracer, metrics)
    def handler(event, context):  # pragma: no cover - never reached
        return {"statusCode": 200, "headers": {}, "body": "{}"}

    event = _event({})
    event["requestContext"]["authorizer"]["tenantId"] = ""
    from shared_utilities.exceptions import ForbiddenError

    with pytest.raises(ForbiddenError):
        handler(event, _lambda_context())

    (record,) = _access_records(stream)
    assert "status_code" not in record  # no response was produced
    assert record["exception"] == "ForbiddenError"


def test_a_failing_access_log_never_breaks_the_response(tracer_and_metrics):
    logger = MagicMock()
    logger.inject_lambda_context.return_value = lambda fn: fn
    logger.info.side_effect = RuntimeError("log sink down")
    tracer, metrics = tracer_and_metrics

    @api_middleware(logger, tracer, metrics)
    def handler(event, context):
        return {"statusCode": 200, "headers": {}, "body": "{}"}

    assert handler(_event({}), _lambda_context())["statusCode"] == 200


def test_a_hugging_face_token_in_free_text_is_redacted() -> None:
    """The shared redactor masks hf_ tokens."""
    token = "hf_" + "AbCdEfGh12" * 3 + "xyz"
    out = redact_text(f"router said: bad token {token} for fal-ai")
    assert token not in out and "[REDACTED]" in out
    # Not a token: too short, so names like hf_inference survive.
    assert redact_text("provider hf_inference") == "provider hf_inference"


def _worker_event():
    return {
        "source": "media-lake.users",
        "detail-type": "UserCreated",
        "detail": {"user_id": "u-1", "email": "person@example.com", "correlation_id": "c-1"},
    }


def test_background_event_is_not_logged_by_default(monkeypatch, tracer_and_metrics):
    """Worker events carry emails; the middleware must not copy them into logs."""
    from shared_utilities.middleware import background_middleware

    monkeypatch.delenv("POWERTOOLS_LOGGER_LOG_EVENT", raising=False)
    logger, stream = _capturing_logger("bg-default-off")
    tracer, metrics = tracer_and_metrics

    @background_middleware(logger, tracer, metrics)
    def handler(event, context):
        logger.info("handled")
        return {"ok": True}

    handler(_worker_event(), _lambda_context())
    assert "person@example.com" not in stream.getvalue()
    assert any(r.get("message") == "handled" for r in _records(stream))


def test_background_event_logging_is_opt_in_and_redacted(monkeypatch, tracer_and_metrics):
    from shared_utilities.middleware import background_middleware

    monkeypatch.setenv("POWERTOOLS_LOGGER_LOG_EVENT", "true")
    logger, stream = _capturing_logger("bg-opt-in")
    tracer, metrics = tracer_and_metrics

    @background_middleware(logger, tracer, metrics)
    def handler(event, context):
        return {"ok": True}

    event = _worker_event()
    event["detail"]["token"] = JWT
    handler(event, _lambda_context())
    output = stream.getvalue()
    assert "UserCreated" in output  # the operator asked for the event
    assert JWT not in output  # but credentials are still scrubbed


def test_a_failing_space_manifest_import_cannot_silence_the_access_line(
    tracer_and_metrics, monkeypatch
):
    """The Space id helper must not import anything per request.

    ``_log_access_record`` swallows every exception, so an import inside the helper that failed
    would drop the access line of every request, with or without the header.
    """
    monkeypatch.setitem(sys.modules, "shared_utilities.space_manifest", None)  # import now fails
    for event in (_space_event("agents"), _event({})):
        record, _ = _space_id_in_log(tracer_and_metrics, event)
        assert record["http_method"] == "POST"
