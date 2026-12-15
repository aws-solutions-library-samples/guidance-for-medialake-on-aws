"""Drive one S3 worker version through the recorded scenarios and print what it did.

``python run_version.py <version-root> <profile>`` imports ``<version-root>/src/handler.py``
the way Lambda does (``src`` is the code root; modules import each other by bare name),
replaces every boundary the worker reaches (boto3 clients and resources, the Asset Service
over ``urllib``, the clock, sleeping) with recording stubs, feeds the scenarios in
``scenarios.py`` through ``handler()`` and ``record_handler()``, and writes one JSON document
to stdout: for each scenario the returned value or raised error, every AWS and Asset Service
call in order, and the structured log and metric lines.

It is version-agnostic on purpose: ``test_characterisation.py`` runs it against 1.0.0 (the
single-file handler) and 1.1.0 (one module per job) and compares the documents.
"""

from __future__ import annotations

import datetime as _dt
import importlib
import io
import json
import os
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path
from types import SimpleNamespace
from typing import Any

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import scenarios  # noqa: E402  (after the path tweak)

version_root = Path(sys.argv[1]).resolve()
profile_name = sys.argv[2]
profile = scenarios.PROFILES[profile_name]

# --- environment (read by the worker at import) -----------------------------------------
os.environ.update(
    {
        "CONNECTOR_ID": "conn-char-1",
        "TENANT_ID": "tenant-char-1",
        "EVENT_BUS_NAME": "bus-char",
        "POWERTOOLS_SERVICE_NAME": "s3-connector-char",
        "POWERTOOLS_METRICS_NAMESPACE": "MediaLake/Connectors",
        "POWERTOOLS_TRACE_DISABLED": "1",
        "POWERTOOLS_LOG_LEVEL": "DEBUG",
        "DEPLOYED_VERSION": "char",
        "ASSET_SERVICE_URL": "https://assets.example.test/v1",
        "CONNECTOR_CONFIG": "{}",
        "AWS_ACCESS_KEY_ID": "AKIACHARACTERISE",
        "AWS_SECRET_ACCESS_KEY": "secret",
        "AWS_SESSION_TOKEN": "token",
        "AWS_DEFAULT_REGION": "us-east-1",
        "AWS_REGION": "us-east-1",
        "HUMAN_REVIEW_TABLE": "human-review-char",
    }
)
for name in ("EVENT_BUS_ARN", "CHECKSUM_COMPUTE_QUEUE_URL", "VERSION_RETENTION"):
    os.environ.pop(name, None)
os.environ.update(profile.get("env", {}))

# Logger and metrics write to the stdout object that exists when the worker is imported.
LOG = io.StringIO()
REAL_STDOUT = sys.stdout
sys.stdout = LOG

# --- the recording boundary ---------------------------------------------------------------
CALLS: list[dict[str, Any]] = []
NOW = 1_800_000_000.0


def _plain(value: Any) -> Any:
    """JSON-safe, order-stable rendering of a call argument."""
    if isinstance(value, dict):
        return {str(k): _plain(v) for k, v in sorted(value.items(), key=lambda kv: str(kv[0]))}
    if isinstance(value, (list, tuple, set, frozenset)):
        items = [_plain(v) for v in value]
        return sorted(items, key=json.dumps) if isinstance(value, (set, frozenset)) else items
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    if isinstance(value, (bytes, bytearray)):
        return f"<{len(value)} bytes>"
    if isinstance(value, _dt.datetime):
        return value.isoformat()
    if hasattr(value, "read"):
        return "<stream>"
    return f"<{type(value).__name__}>"


class _ClientError(Exception):
    pass


def _client_error(code: str, operation: str) -> Exception:
    from botocore.exceptions import ClientError

    return ClientError({"Error": {"Code": code, "Message": code}}, operation)


class FakeClient:
    """A boto3 client double: records every call, answers from ``scenarios.s3_answer``."""

    def __init__(self, service: str):
        self._service = service

    def __getattr__(self, method: str):
        if method.startswith("__"):
            raise AttributeError(method)

        def call(*args: Any, **kwargs: Any) -> Any:
            CALLS.append(
                {
                    "svc": self._service,
                    "op": method,
                    "args": _plain(list(args)) if args else [],
                    "kwargs": _plain(kwargs),
                }
            )
            answer = scenarios.answer(self._service, method, kwargs, CURRENT["scenario"])
            if isinstance(answer, Exception):
                raise answer
            if isinstance(answer, tuple) and answer and answer[0] == "client_error":
                raise _client_error(answer[1], method)
            if isinstance(answer, dict) and "Body" in answer and isinstance(answer["Body"], bytes):
                answer = {**answer, "Body": io.BytesIO(answer["Body"])}
            return answer

        return call

    # paginators and waiters are not used by the worker
    def get_paginator(self, name: str):  # pragma: no cover - guard
        raise AssertionError(f"unexpected paginator {name}")


class FakeTable:
    def __init__(self, name: str):
        self._name = name

    def __getattr__(self, method: str):
        def call(*args: Any, **kwargs: Any) -> Any:
            CALLS.append(
                {
                    "svc": "dynamodb",
                    "op": method,
                    "table": self._name,
                    "args": _plain(list(args)),
                    "kwargs": _plain(kwargs),
                }
            )
            return {}

        return call


class FakeResource:
    def Table(self, name: str) -> FakeTable:  # noqa: N802
        return FakeTable(name)

    def __getattr__(self, method: str):
        def call(*args: Any, **kwargs: Any) -> Any:
            CALLS.append({"svc": "dynamodb", "op": method, "args": _plain(list(args)), "kwargs": _plain(kwargs)})
            return {}

        return call


import boto3  # noqa: E402

boto3.client = lambda service, *a, **k: FakeClient(service)  # type: ignore[assignment]
boto3.resource = lambda service, *a, **k: FakeResource()  # type: ignore[assignment]

SKIP_HEADERS = {"authorization", "x-amz-date", "x-amz-security-token", "x-amz-content-sha256", "host"}
SIGNED_PROOF_HEADERS = {"x-ml-caller-proof", "x-ml-identity-proof"}


class _Resp:
    def __init__(self, status: int, body: dict[str, Any]):
        self.status = status
        self._body = json.dumps(body).encode() if body is not None else b""

    def read(self) -> bytes:
        return self._body


def fake_urlopen(req: urllib.request.Request, timeout: float | None = None) -> _Resp:
    url = req.full_url
    path = url.split("assets.example.test/v1", 1)[-1]
    try:
        body = json.loads(req.data.decode()) if req.data else None
    except ValueError:
        body = "<non-json>"
    headers = {}
    for k, v in req.header_items():
        lk = k.lower()
        if lk in SKIP_HEADERS:
            continue
        headers[lk] = "<present>" if lk in SIGNED_PROOF_HEADERS else v
    CALLS.append(
        {
            "svc": "asset-service",
            "method": req.get_method(),
            "path": path,
            "body": _plain(body),
            "headers": _plain(headers),
            "timeout": timeout,
        }
    )
    status, payload = scenarios.asset_answer(req.get_method(), path, body, CURRENT["scenario"])
    if status == 0:
        raise urllib.error.URLError("connection refused")
    if status >= 400:
        raise urllib.error.HTTPError(url, status, "err", {}, io.BytesIO(json.dumps(payload).encode()))
    return _Resp(status, payload)


urllib.request.urlopen = fake_urlopen  # type: ignore[assignment]

import time  # noqa: E402

time.time = lambda: NOW  # type: ignore[assignment]
time.sleep = lambda s: CALLS.append({"svc": "clock", "op": "sleep"})  # type: ignore[assignment]
import random  # noqa: E402

random.seed(7)

CURRENT: dict[str, Any] = {"scenario": None}

# --- import the version under test ---------------------------------------------------------
sys.path.insert(0, str(version_root / "src"))
handler_module = importlib.import_module("handler")

from aws_lambda_powertools.utilities.data_classes.sqs_event import SQSRecord  # noqa: E402

CONFIG_MODULES = [m for m in ("worker_runtime", "handler") if m in sys.modules]


def _set(name: str, value: Any) -> None:
    """Set a worker setting where this version keeps it (1.0.0: handler; 1.1.0: worker_runtime)."""
    holder = sys.modules.get("worker_runtime") or handler_module
    setattr(holder, name, value)


class Ctx:
    function_name = "char-fn"
    memory_limit_in_mb = 1024
    invoked_function_arn = "arn:aws:lambda:us-east-1:123456789012:function:char-fn"
    aws_request_id = "req-char"

    def get_remaining_time_in_millis(self) -> int:
        return 250_000


ISO = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?(?:Z|[+-]\d\d:\d\d)?")
UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


def normalise(text: str) -> str:
    """Wall-clock stamps and generated ids differ per run; everything else must not."""
    text = re.sub(r'"ttl": \d+', '"ttl": "<epoch>"', text)  # failure records expire a fixed time after "now"
    return UUID.sub("<uuid>", ISO.sub("<ts>", text))


DROP_LOG_KEYS = {"timestamp", "location", "invocation_duration_ms", "elapsed_ms", "xray_trace_id"}


def _log_lines(text: str) -> list[Any]:
    out = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            doc = json.loads(line)
        except ValueError:
            out.append({"raw": normalise(line)})
            continue
        if isinstance(doc, dict):
            doc = {k: v for k, v in doc.items() if k not in DROP_LOG_KEYS}
            # A traceback names files, lines and the module of the exception class, which
            # move when the single file becomes modules; its type and message do not.
            doc.pop("exception", None)
            trace = doc.get("stack_trace")
            if isinstance(trace, dict):
                doc["stack_trace"] = {k: trace[k] for k in ("type", "value") if k in trace}
            # EMF metric documents carry a millisecond timestamp.
            if "_aws" in doc and isinstance(doc["_aws"], dict):
                doc["_aws"] = {k: v for k, v in doc["_aws"].items() if k != "Timestamp"}
        out.append(doc)
    return out


def _outcome(fn, *args):
    try:
        return {"returned": _plain(fn(*args))}
    except BaseException as exc:  # noqa: BLE001 - the error is the observable outcome
        # A batch failure's message embeds the records' tracebacks, whose file paths and
        # caret lines depend on where and under which interpreter the run happens; the
        # text before the traceback is what the handler says.
        message = str(exc).split("Traceback (most recent call last):", 1)[0]
        return {
            "raised": type(exc).__name__,
            "message": message[:300],
            "error_code": getattr(exc, "error_code", None),
        }


def run_scenario(sc: dict[str, Any]) -> dict[str, Any]:
    CURRENT["scenario"] = sc
    CALLS.clear()
    LOG.seek(0)
    LOG.truncate(0)
    _set("CONNECTOR_CONFIG", sc.get("config", {}))
    _set("ASSET_SERVICE_URL", "" if sc.get("no_asset_url") else "https://assets.example.test/v1")
    if sc.get("no_config"):
        _set("CONNECTOR_CONFIG", None)
    event = scenarios.sqs_event(sc)
    result: dict[str, Any] = {"name": sc["name"]}
    result["batch"] = _outcome(handler_module.handler, event, Ctx())
    result["batch_calls"] = list(CALLS)
    result["batch_log"] = _log_lines(LOG.getvalue())
    for i, rec in enumerate(event["Records"]):
        CALLS.clear()
        LOG.seek(0)
        LOG.truncate(0)
        result[f"record{i}"] = _outcome(handler_module.record_handler, SQSRecord(rec))
        result[f"record{i}_calls"] = list(CALLS)
        result[f"record{i}_log"] = _log_lines(LOG.getvalue())
    return result


def main() -> None:
    docs = [run_scenario(sc) for sc in scenarios.scenarios_for(profile_name)]
    text = normalise(json.dumps({"profile": profile_name, "scenarios": docs}, indent=1, sort_keys=True))
    sys.stdout = REAL_STDOUT
    sys.stdout.write(text + "\n")


main()
