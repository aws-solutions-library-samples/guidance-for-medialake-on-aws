"""Gap 4: the runtime's log lines carry runId, traceId and
tenantId, as JSON fields, and the content filters are installed.

Found while doing this: ContentFreeFilter and the per-run secret scrub were
defined and tested but never installed on the runtime's handlers, so neither
applied to a real log line.
"""

from __future__ import annotations

import io
import json
import logging

import log_capture


def _logger():
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    log = logging.getLogger("test-runtime-keys")
    log.handlers = [handler]
    log.propagate = False
    log.setLevel(logging.INFO)
    log_capture.install_runtime_logging(log)
    return log, stream


def _lines(stream):
    return [json.loads(line) for line in stream.getvalue().splitlines() if line.strip()]


def test_a_turns_lines_carry_its_run_trace_and_tenant():
    log, stream = _logger()
    log_capture.bind_run_keys(run_id="run-1", trace_id="1-abc-def", tenant_id="t-1")
    log.info("turn started", extra={"code": "OK"})
    (line,) = _lines(stream)
    assert (line["runId"], line["traceId"], line["tenantId"]) == ("run-1", "1-abc-def", "t-1")
    assert line["message"] == "turn started" and line["code"] == "OK"


def test_the_next_turn_does_not_inherit_the_previous_run():
    log, stream = _logger()
    log_capture.bind_run_keys(run_id="run-1", trace_id="t", tenant_id="t-1")
    log_capture.bind_run_keys(run_id=None, trace_id=None, tenant_id=None)
    log.info("idle")
    (line,) = _lines(stream)
    assert "runId" not in line and "traceId" not in line


def test_content_never_reaches_a_line():
    log, stream = _logger()
    log.info("tool done", extra={"result": "the secret answer", "toolName": "search"})
    (line,) = _lines(stream)
    assert "result" not in line and "the secret answer" not in stream.getvalue()
    assert line["toolName"] == "search"


def test_the_server_installs_the_runtime_logging():
    import inspect

    import server

    source = inspect.getsource(server)
    assert "install_runtime_logging(" in source
    assert "install_log_scrubbing(" in source
