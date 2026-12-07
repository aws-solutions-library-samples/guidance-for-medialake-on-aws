"""Unit tests for the per-run redactor.

The redactor registers the values a run resolves (tokens, API keys, client
secrets) and keeps them out of everything the run writes: log lines, error
strings and event payloads are scrubbed; presigned-URL signatures are stripped;
and a run-store write that still carries a registered value is **refused** and
counted (`RunContentWriteRefused`) through an injected metrics port — never
scrubbed and written.

Pure domain logic: the metrics port is injected, there is no boto3 and no global
logging/stdout hijack (that lives in the infra adapter). Modelled on
`layers/node-middleware-python/python/medialake_node_core/redaction.py`.

"""

from __future__ import annotations

import pytest
from domain.redactor import (
    MIN_SECRET_LENGTH,
    RunContentWriteRefused,
    RunRedactor,
    SecretTooShortError,
)


class _RecordingMetrics:
    """A tiny metrics port the redactor increments on a refused write."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, str]]] = []

    def increment(self, name: str, *, dimensions: dict[str, str] | None = None) -> None:
        self.calls.append((name, dict(dimensions or {})))


def _redactor(**kwargs):
    return RunRedactor(metrics=_RecordingMetrics(), component="runtime", **kwargs)


class TestRegisteredValuesScrubbed:
    def test_registered_values_scrubbed_from_logs_errors_events(self) -> None:
        red = _redactor()
        red.register("sk-live-9f8e7d6c5b4a3210", label="server_api_key")
        red.register("user-token-abcdef123456", label="user_token")

        # A log line.
        line = "calling tool with key sk-live-9f8e7d6c5b4a3210 for user-token-abcdef123456"
        scrubbed = red.scrub(line)
        assert "sk-live-9f8e7d6c5b4a3210" not in scrubbed
        assert "user-token-abcdef123456" not in scrubbed
        assert "[REDACTED:server_api_key]" in scrubbed
        assert "[REDACTED:user_token]" in scrubbed

        # An error string.
        err = red.scrub("auth failed with sk-live-9f8e7d6c5b4a3210")
        assert "sk-live-9f8e7d6c5b4a3210" not in err

        # An event payload (nested structure) is deep-scrubbed by value.
        event = {
            "detail": {
                "headers": {"Authorization": "Bearer user-token-abcdef123456"},
                "items": ["sk-live-9f8e7d6c5b4a3210", "harmless"],
            }
        }
        clean = red.redact(event)
        assert clean["detail"]["headers"]["Authorization"] == "Bearer [REDACTED:user_token]"
        assert clean["detail"]["items"][0] == "[REDACTED:server_api_key]"
        assert clean["detail"]["items"][1] == "harmless"
        # The input is not mutated.
        assert event["detail"]["items"][0] == "sk-live-9f8e7d6c5b4a3210"

    def test_a_value_too_short_is_refused_at_registration(self) -> None:
        red = _redactor()
        with pytest.raises(SecretTooShortError):
            red.register("ab", label="too_short")
        assert len(red) == 0

    def test_contains_detects_a_registered_value(self) -> None:
        red = _redactor()
        red.register("sk-live-9f8e7d6c5b4a3210", label="k")
        assert red.contains("prefix sk-live-9f8e7d6c5b4a3210 suffix") is True
        assert red.contains("nothing to see here") is False

    def test_an_empty_redactor_is_a_passthrough(self) -> None:
        red = _redactor()
        assert red.scrub("no secrets registered") == "no secrets registered"
        assert red.redact({"a": "b"}) == {"a": "b"}
        assert red.contains("anything") is False


class TestPresignedSignatureStripped:
    def test_presigned_signature_stripped(self) -> None:
        red = _redactor()
        url = (
            "https://bucket.s3.amazonaws.com/runs/t-1/run-1/result.json"
            "?X-Amz-Algorithm=AWS4-HMAC-SHA256"
            "&X-Amz-Credential=AKIA%2F20260101%2Fus-east-1%2Fs3%2Faws4_request"
            "&X-Amz-Date=20260101T000000Z"
            "&X-Amz-Expires=300"
            "&X-Amz-SignedHeaders=host"
            "&X-Amz-Signature=deadbeefcafef00dba5eba11c0ffee1234567890abcdef1234567890abcdef12"
        )
        stripped = red.strip_presigned_signature(url)
        # The actual signature value is gone.
        assert "deadbeefcafef00d" not in stripped
        assert "X-Amz-Signature=" not in stripped or "X-Amz-Signature=[REDACTED" in stripped
        # The non-sensitive parts of the URL survive so a log reader still sees
        # which object was signed.
        assert "runs/t-1/run-1/result.json" in stripped

    def test_security_token_is_also_stripped(self) -> None:
        red = _redactor()
        url = (
            "https://bucket.s3.amazonaws.com/o?X-Amz-Signature=abc123def456abc123def456"
            "&X-Amz-Security-Token=FwoGZXIvYXdzEABCDEF1234567890token"
        )
        stripped = red.strip_presigned_signature(url)
        assert "FwoGZXIvYXdzEABCDEF1234567890token" not in stripped
        assert "abc123def456abc123def456" not in stripped

    def test_scrub_strips_signatures_embedded_in_a_log_line(self) -> None:
        red = _redactor()
        line = "minted url ...&X-Amz-Signature=0123456789abcdef0123456789abcdef for GET"
        clean = red.scrub(line)
        assert "0123456789abcdef0123456789abcdef" not in clean


class TestRunStoreWriteRefused:
    def test_run_store_write_refused_and_counted(self) -> None:
        metrics = _RecordingMetrics()
        red = RunRedactor(metrics=metrics, component="runtime")
        red.register("sk-live-9f8e7d6c5b4a3210", label="server_api_key")

        payload = b'{"result": "leaked sk-live-9f8e7d6c5b4a3210 in output"}'
        with pytest.raises(RunContentWriteRefused) as exc:
            red.assert_safe_to_store(payload, where="runs/t-1/run-1/result.json")

        # The refusal names the location, never the data.
        assert "sk-live-9f8e7d6c5b4a3210" not in str(exc.value)
        assert "runs/t-1/run-1/result.json" in str(exc.value)

        # Counted exactly once, with the Component dimension.
        assert metrics.calls == [("RunContentWriteRefused", {"Component": "runtime"})]

    def test_the_component_dimension_follows_the_surface(self) -> None:
        metrics = _RecordingMetrics()
        red = RunRedactor(metrics=metrics, component="api")
        red.register("sk-live-9f8e7d6c5b4a3210", label="k")
        with pytest.raises(RunContentWriteRefused):
            red.assert_safe_to_store("holds sk-live-9f8e7d6c5b4a3210", where="runs/t/r/x.json")
        assert metrics.calls[0][1] == {"Component": "api"}

    def test_a_clean_write_is_allowed_and_not_counted(self) -> None:
        metrics = _RecordingMetrics()
        red = RunRedactor(metrics=metrics, component="runtime")
        red.register("sk-live-9f8e7d6c5b4a3210", label="k")
        # Must not raise, must not count.
        red.assert_safe_to_store(b'{"result": "clean output"}', where="runs/t/r/x.json")
        assert metrics.calls == []

    def test_a_write_is_never_scrubbed_then_written(self) -> None:
        # A credential-bearing write is REFUSED, never silently scrubbed
        # and written. The redactor offers no "scrub then store" path.
        red = _redactor()
        assert not hasattr(red, "scrub_then_store")


def test_min_secret_length_is_exposed() -> None:
    # The infra adapter and tests both key off this threshold.
    assert isinstance(MIN_SECRET_LENGTH, int)
    assert MIN_SECRET_LENGTH >= 6
