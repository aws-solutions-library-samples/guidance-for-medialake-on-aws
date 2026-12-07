"""The redactor: every form a credential takes, and every sink it guards."""

from __future__ import annotations

import base64
import json
import logging
import sys
import threading
import urllib.parse

import pytest
from medialake_node_core import redaction
from medialake_node_core.errors import NodeContractError, NodePermanentError
from medialake_node_core.redaction import (
    CredentialLeakError,
    Redactor,
    SecretTooShortError,
)

SECRET = 'k3y+With/Odd=chars&"quote'


@pytest.fixture()
def active() -> Redactor:
    red = redaction.activate()
    red.register(SECRET, label="apiKey")
    yield red
    redaction.deactivate()


class TestForms:
    def test_raw_value_is_scrubbed(self, active: Redactor) -> None:
        assert redaction.scrub(f"key={SECRET}!") == "key=[REDACTED:apiKey]!"

    def test_json_escaped_form_is_scrubbed(self, active: Redactor) -> None:
        document = json.dumps({"k": SECRET})
        assert SECRET not in document  # the quote is escaped, so the raw form misses
        assert "[REDACTED:apiKey]" in redaction.scrub(document)
        assert not active.contains(redaction.scrub(document))

    @pytest.mark.parametrize("quote", [urllib.parse.quote, urllib.parse.quote_plus])
    def test_url_encoded_forms_are_scrubbed(self, active: Redactor, quote) -> None:
        url = f"https://api.dp.la/v2/items?api_key={quote(SECRET, safe='')}"
        assert active.contains(url)
        assert not active.contains(redaction.scrub(url))

    def test_urlencode_form_is_scrubbed(self, active: Redactor) -> None:
        query = urllib.parse.urlencode({"api_key": SECRET, "q": "x"})
        assert not active.contains(redaction.scrub(query))

    def test_json_secret_contributes_each_leaf(self) -> None:
        red = Redactor()
        red.register(json.dumps({"apiKey": "leaf-value-1", "headerName": "X-Key"}), label="f")
        # A leaf of six or more characters is scrubbed on its own; a short one is not.
        assert red.scrub("got leaf-value-1") == "got [REDACTED:f]"
        assert red.scrub("X-Key") == "X-Key"

    def test_longest_secret_is_replaced_whole(self) -> None:
        red = Redactor()
        red.register("abcdef", label="short")
        red.register("abcdefghij", label="long")
        assert red.scrub("abcdefghij") == "[REDACTED:long]"

    def test_too_short_a_secret_is_refused(self) -> None:
        with pytest.raises(SecretTooShortError):
            Redactor().register("abc", label="f")

    def test_redact_walks_containers_and_keys(self, active: Redactor) -> None:
        value = {"a": [SECRET, ("x", SECRET)], SECRET: 1, "n": 3}
        assert redaction.redact(value) == {
            "a": ["[REDACTED:apiKey]", ("x", "[REDACTED:apiKey]")],
            "[REDACTED:apiKey]": 1,
            "n": 3,
        }

    def test_no_active_redactor_is_a_no_op(self) -> None:
        redaction.deactivate()
        assert redaction.scrub(SECRET) == SECRET
        redaction.assert_no_secret(SECRET.encode(), where="s3://b/k")  # does not raise

    def test_derived_basic_form_can_be_registered(self) -> None:
        red = Redactor()
        token = base64.b64encode(b"user:password-1").decode()
        red.register(token, label="basic")
        assert red.scrub(f"Authorization: Basic {token}") == "Authorization: Basic [REDACTED:basic]"


class TestAssertNoSecret:
    def test_refuses_bytes_carrying_a_secret(self, active: Redactor) -> None:
        with pytest.raises(CredentialLeakError) as info:
            redaction.assert_no_secret(json.dumps({"k": SECRET}).encode(), where="s3://b/out.json")
        assert "s3://b/out.json" in str(info.value)
        assert SECRET not in str(info.value)

    def test_leak_error_is_a_contract_error(self) -> None:
        assert issubclass(CredentialLeakError, NodeContractError)

    def test_clean_bytes_pass(self, active: Redactor) -> None:
        redaction.assert_no_secret(b'{"ok": true}', where="s3://b/k")


class TestScrubbedException:
    def test_clean_exception_is_returned_unchanged(self, active: Redactor) -> None:
        exc = ValueError("nothing here")
        assert redaction.scrubbed_exception(exc) is exc

    def test_message_is_scrubbed_and_class_kept(self, active: Redactor) -> None:
        exc = NodePermanentError(f"bad key {SECRET}")
        clean = redaction.scrubbed_exception(exc)
        assert type(clean) is NodePermanentError
        assert SECRET not in str(clean)
        assert "[REDACTED:apiKey]" in str(clean)

    def test_cause_chain_carrying_the_secret_is_dropped(self, active: Redactor) -> None:
        try:
            try:
                raise ConnectionError(f"GET https://x/?api_key={SECRET}")
            except ConnectionError as inner:
                raise NodePermanentError("provider failed") from inner
        except NodePermanentError as exc:
            clean = redaction.scrubbed_exception(exc)
        assert clean.__cause__ is None
        assert clean.__context__ is None
        assert clean.__suppress_context__ is True
        assert str(clean) == "provider failed"


class TestLogFilter:
    @pytest.fixture()
    def captured(self, active: Redactor):
        records: list[str] = []

        class _Handler(logging.Handler):
            def emit(self, record: logging.LogRecord) -> None:
                records.append(self.format(record))

        handler = _Handler()
        handler.setFormatter(logging.Formatter("%(message)s %(extra_field)s"))
        log = logging.getLogger("test.redaction.captured")
        log.propagate = False
        log.addHandler(handler)
        log.setLevel(logging.DEBUG)
        redaction.install_log_filter()
        yield log, records
        log.removeHandler(handler)

    def test_message_arguments_and_extras_are_scrubbed(self, captured) -> None:
        log, records = captured
        log.info("key is %s", SECRET, extra={"extra_field": {"k": SECRET}})
        assert records and SECRET not in records[0]
        assert "[REDACTED:apiKey]" in records[0]

    def test_exception_text_is_scrubbed(self, captured) -> None:
        log, records = captured
        try:
            raise RuntimeError(f"failed with {SECRET}")
        except RuntimeError:
            log.exception("boom", extra={"extra_field": ""})
        assert SECRET not in records[0]

    def test_filter_reaches_handlers_created_on_any_logger(self, active: Redactor) -> None:
        log = logging.getLogger("test.redaction.late")
        handler = logging.StreamHandler()
        log.addHandler(handler)
        try:
            redaction.install_log_filter()
            assert any(isinstance(f, redaction.RedactingLogFilter) for f in handler.filters)
        finally:
            log.removeHandler(handler)

    def test_logs_from_worker_threads_are_scrubbed(self, captured) -> None:
        log, records = captured
        worker = threading.Thread(
            target=lambda: log.info("thread %s", SECRET, extra={"extra_field": ""})
        )
        worker.start()
        worker.join()
        assert records and SECRET not in records[0]


class TestStdStreams:
    def test_print_is_scrubbed_while_active(self, capsys) -> None:
        redaction.activate().register(SECRET, label="apiKey")
        try:
            print(f"value {SECRET}")
        finally:
            redaction.deactivate()
        out = capsys.readouterr().out
        assert SECRET not in out
        assert "[REDACTED:apiKey]" in out

    def test_streams_are_restored_on_deactivate(self) -> None:
        before = sys.stdout
        redaction.activate()
        assert sys.stdout is not before
        redaction.deactivate()
        assert sys.stdout is before
