"""Run one custom-resource handler in isolation with injected AWS outcomes.

Invoked as a subprocess by ``test_provider_handlers_raise_on_failure.py`` (each
handler imports its own ``domain`` / ``infra`` packages, which collide in one
interpreter). Reads a JSON config on argv[1], prints one JSON result line.

Every botocore API call goes through ``BaseClient._make_api_call``, which is
replaced here: an operation named in ``fail`` raises ``AccessDeniedException``;
any other returns ``canned[op]`` or ``{}``. SigV4-signed HTTP calls to the
platform API go through ``URLLib3Session.send``, recorded as ``http.<METHOD>``:
a failing one answers 503, any other 200 with ``canned["http"]`` (default ``{}``).
``fail="*"`` fails everything. Sockets and sleeps are disabled so nothing reaches
the network or waits.
"""

from __future__ import annotations

import importlib.util
import io
import json
import os
import socket
import sys
import time
import traceback


class _Context:
    function_name = "handler-under-test"
    function_version = "$LATEST"
    invoked_function_arn = "arn:aws:lambda:us-east-1:123456789012:function:handler-under-test"
    memory_limit_in_mb = 256
    aws_request_id = "req-under-test"
    log_group_name = "/aws/lambda/handler-under-test"
    log_stream_name = "2026/11/02/[$LATEST]under-test"

    @staticmethod
    def get_remaining_time_in_millis() -> int:
        return 600_000


def _materialize(value):
    """``{"__bytes__": "..."}`` in a canned response becomes a readable body."""
    if isinstance(value, dict):
        if set(value) == {"__bytes__"}:
            return io.BytesIO(value["__bytes__"].encode())
        return {k: _materialize(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_materialize(v) for v in value]
    return value


def main() -> None:
    cfg = json.loads(sys.argv[1])
    for path in reversed(cfg["sys_path"]):
        sys.path.insert(0, path)
    os.environ.update(
        {
            "AWS_ACCESS_KEY_ID": "testing",
            "AWS_SECRET_ACCESS_KEY": "testing",
            "AWS_SESSION_TOKEN": "testing",
            "AWS_DEFAULT_REGION": "us-east-1",
            "AWS_REGION": "us-east-1",
            "POWERTOOLS_TRACE_DISABLED": "1",
            "POWERTOOLS_METRICS_NAMESPACE": "test",
        }
    )
    os.environ.update(cfg.get("env") or {})

    import botocore.client
    from botocore.exceptions import ClientError

    calls: list[str] = []
    fail = cfg.get("fail")
    canned = cfg.get("canned") or {}

    def fake_api_call(self, operation_name, api_params):
        op = f"{self.meta.service_model.service_name}.{operation_name}"
        calls.append(op)
        if op == fail or fail == "*":
            raise ClientError(
                {"Error": {"Code": "AccessDeniedException", "Message": f"injected: {op}"}},
                operation_name,
            )
        return _materialize(canned.get(op, {}))

    botocore.client.BaseClient._make_api_call = fake_api_call  # noqa: SLF001

    import botocore.httpsession
    from botocore.awsrequest import AWSResponse

    class _Raw:
        def __init__(self, body: bytes):
            self._body = body

        def stream(self, *args, **kwargs):
            yield self._body

    def fake_send(self, request):
        op = f"http.{request.method}"
        calls.append(op)
        failing = op == fail or fail == "*"
        status = 503 if failing else 200
        body = (
            json.dumps({"message": f"injected: {op}"})
            if failing
            else json.dumps(canned.get("http", {}))
        ).encode()
        return AWSResponse(request.url, status, {"Content-Type": "application/json"}, _Raw(body))

    botocore.httpsession.URLLib3Session.send = fake_send

    class _NoNetwork(socket.socket):
        def connect(self, *args, **kwargs):
            calls.append("network.connect")
            raise OSError("network disabled by the custom-resource contract test")

    socket.socket = _NoNetwork  # type: ignore[misc]
    time.sleep = lambda _seconds: None

    spec = importlib.util.spec_from_file_location("handler_under_test", cfg["file"])
    module = importlib.util.module_from_spec(spec)
    sys.modules["handler_under_test"] = module
    event = {
        "RequestType": cfg.get("request_type", "Create"),
        "ServiceToken": "arn:aws:lambda:us-east-1:123456789012:function:provider-framework",
        "StackId": "arn:aws:cloudformation:us-east-1:123456789012:stack/test/guid",
        "RequestId": "req-1",
        "LogicalResourceId": "UnderTest",
        "ResourceType": "Custom::UnderTest",
        "ResourceProperties": cfg.get("props") or {},
        # Deliberately no ResponseURL: the CDK Provider framework strips it and
        # answers CloudFormation itself, SUCCESS for any normal return.
    }
    result: dict = {}
    try:
        spec.loader.exec_module(module)
        returned = getattr(module, cfg["function"])(event, _Context())
        result = {"outcome": "returned", "returned": repr(returned)[:500]}
    except BaseException as exc:  # noqa: BLE001 — the outcome under test
        result = {
            "outcome": "raised",
            "error": f"{type(exc).__name__}: {exc}"[:500],
            "traceback": traceback.format_exc()[-1500:],
        }
    result["calls"] = calls
    print("RESULT " + json.dumps(result))


if __name__ == "__main__":
    main()
