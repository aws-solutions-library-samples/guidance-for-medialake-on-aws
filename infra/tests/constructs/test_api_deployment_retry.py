"""The shared API deployment handler retries the races parallel stack deploys cause.

The handler is inline source (``_HANDLER_CODE``), so it is executed here with its
API Gateway client stubbed: a transient conflict is retried, a real error is not.
"""

from __future__ import annotations

import types

import pytest

from constructs.edge import api_deployment


class _Exceptions:
    class TooManyRequestsException(Exception):
        pass


class _ApiGateway:
    exceptions = _Exceptions

    def __init__(self, failures: list[Exception]) -> None:
        self.failures = list(failures)
        self.calls = 0

    def create_deployment(self, **_kwargs):
        self.calls += 1
        if self.failures:
            raise self.failures.pop(0)
        return {"id": "dep-1"}


def _handler(client: _ApiGateway, monkeypatch) -> types.ModuleType:
    import boto3

    monkeypatch.setattr(boto3, "client", lambda *_a, **_kw: client)
    module = types.ModuleType("api_deployment_handler")
    exec(api_deployment._HANDLER_CODE, module.__dict__)  # noqa: S102 — our own inline source
    module.time.sleep = lambda _s: None
    return module


def test_a_concurrent_deployment_conflict_is_retried(monkeypatch):
    client = _ApiGateway(
        [
            Exception(
                "An error occurred (ConflictException) when calling the CreateDeployment "
                "operation: Another Deployment is in progress for rest api with id x."
            )
        ]
    )
    module = _handler(client, monkeypatch)
    assert module._create_deployment_with_retry("api", "v1", "d") == "dep-1"
    assert client.calls == 2


def test_a_real_error_is_not_retried(monkeypatch):
    client = _ApiGateway([Exception("AccessDenied: not authorized")])
    module = _handler(client, monkeypatch)
    with pytest.raises(Exception, match="AccessDenied"):
        module._create_deployment_with_retry("api", "v1", "d")
    assert client.calls == 1
