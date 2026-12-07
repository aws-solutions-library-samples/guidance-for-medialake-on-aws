"""The authorizer keeps its policy and context out of X-Ray.

The authorizer's response is the IAM policy plus the request context (tenant,
teams, permissions, metadata grants). Powertools' automatic response capture would
copy all of it into every trace, so the handler turns it off and puts a value-free
summary (effect, principal type, context key names) instead.
"""

from __future__ import annotations

import ast
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

import handler as handler_module  # noqa: E402

HANDLER_SOURCE = Path(handler_module.__file__).read_text()


def _capture_decorator() -> ast.Call:
    tree = ast.parse(HANDLER_SOURCE)
    (fn,) = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "handler"]
    for decorator in fn.decorator_list:
        if (
            isinstance(decorator, ast.Call)
            and isinstance(decorator.func, ast.Attribute)
            and decorator.func.attr == "capture_lambda_handler"
        ):
            return decorator
    raise AssertionError("handler is not decorated with tracer.capture_lambda_handler(...)")


def test_the_handler_turns_automatic_response_capture_off():
    keywords = {k.arg: k.value for k in _capture_decorator().keywords}
    assert isinstance(keywords.get("capture_response"), ast.Constant)
    assert keywords["capture_response"].value is False


def test_every_returned_policy_goes_through_the_trace_summary():
    assert "return response.model_dump(" not in HANDLER_SOURCE
    assert HANDLER_SOURCE.count("return _traced_decision(response.model_dump(") == 3


def _allow_response() -> dict:
    return {
        "principalId": "user-1",
        "policyDocument": {
            "Version": "2012-10-17",
            "Statement": [
                {
                    "Action": "execute-api:Invoke",
                    "Effect": "Allow",
                    "Resource": "arn:aws:execute-api:us-east-1:1:abc/v1/GET/media/x",
                }
            ],
        },
        "context": {
            "principalType": "user",
            "tenantId": "tenant-SENTINEL",
            "permissions": "assets:read,SENTINEL:*",
            "metadataGrants": '[{"actions":["read"],"namespaces":["SENTINEL"]}]',
        },
    }


def test_the_summary_carries_the_decision_and_key_names_only(monkeypatch):
    recorded: dict = {}
    monkeypatch.setattr(handler_module.tracer, "disabled", False)
    monkeypatch.setattr(
        handler_module.tracer,
        "put_metadata",
        lambda key, value, namespace=None: recorded.__setitem__(key, value),
    )
    response = _allow_response()

    assert handler_module._traced_decision(response) is response

    summary = recorded["authorizer_decision"]
    assert summary == {
        "effect": "Allow",
        "principal_type": "user",
        "context_keys": ["metadataGrants", "permissions", "principalType", "tenantId"],
    }
    text = json.dumps(summary)
    assert "SENTINEL" not in text
    assert "arn:aws" not in text


def test_a_failing_trace_never_changes_the_decision(monkeypatch):
    def boom(**_kwargs):
        raise RuntimeError("x-ray down")

    monkeypatch.setattr(handler_module.tracer, "disabled", False)
    monkeypatch.setattr(handler_module.tracer, "put_metadata", boom)
    response = _allow_response()
    assert handler_module._traced_decision(response) is response
