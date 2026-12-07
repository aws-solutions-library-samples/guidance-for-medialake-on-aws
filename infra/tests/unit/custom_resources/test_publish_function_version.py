"""Unit tests for the ``Custom::LambdaPublishedVersion`` handler.

The handler publishes a version of a warm Lambda and returns its number. Lambda
publishes only when the function changed, so an unchanged function gets its
existing version back and the ``live`` alias does not move.
"""

import importlib.util
import os
from pathlib import Path

import pytest
from botocore.exceptions import ClientError

os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")

_HANDLER_PATH = (
    Path(__file__).parent.parent.parent.parent
    / "custom_resources"
    / "publish_function_version"
    / "handler.py"
)
_spec = importlib.util.spec_from_file_location("publish_function_version_handler", _HANDLER_PATH)
assert _spec is not None and _spec.loader is not None
_mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_mod)

NAME = "ml2-dev-warm"
PROPS = {"FunctionName": NAME, "ConfigurationDigest": "0" * 64, "DeployTimeInputs": []}


def _err(code: str, op: str) -> ClientError:
    return ClientError({"Error": {"Code": code, "Message": code}}, op)


class FakeLambda:
    def __init__(self, *, version="1", configs=None, publish_errors=None):
        self.version = version
        #: successive GetFunctionConfiguration responses; the last one repeats
        self.configs = list(configs or [{"State": "Active", "LastUpdateStatus": "Successful"}])
        self.publish_errors = list(publish_errors or [])
        self.calls: list[str] = []

    def get_function_configuration(self, *, FunctionName):
        assert FunctionName == NAME
        self.calls.append("get")
        return self.configs.pop(0) if len(self.configs) > 1 else self.configs[0]

    def publish_version(self, *, FunctionName):
        assert FunctionName == NAME
        self.calls.append("publish")
        if self.publish_errors:
            raise _err(self.publish_errors.pop(0), "PublishVersion")
        return {"Version": self.version}


@pytest.fixture
def fake(monkeypatch):
    def install(**kwargs) -> FakeLambda:
        client = FakeLambda(**kwargs)
        monkeypatch.setattr(_mod, "lambda_client", client)
        return client

    monkeypatch.setattr(_mod.time, "sleep", lambda _s: None)
    return install


def _event(request_type="Create", props=None, **extra) -> dict:
    return {"RequestType": request_type, "ResourceProperties": props or dict(PROPS), **extra}


def test_create_publishes_and_returns_the_version(fake):
    client = fake(version="9")
    result = _mod.handler(_event(), None)
    assert result == {"PhysicalResourceId": NAME, "Data": {"Version": "9"}}
    assert client.calls == ["get", "publish"]


def test_an_unchanged_function_gets_its_existing_version_back(fake):
    # Lambda returns the latest version instead of publishing a duplicate: the
    # first upgrade of an environment at version 8 must keep the alias on 8.
    fake(version="8")
    result = _mod.handler(_event("Update", OldResourceProperties=dict(PROPS)), None)
    assert result["Data"]["Version"] == "8"


def test_it_waits_for_an_in_progress_update_before_publishing(fake):
    client = fake(
        configs=[
            {"State": "Active", "LastUpdateStatus": "InProgress"},
            {"State": "Pending"},
            {"State": "Active", "LastUpdateStatus": "Successful"},
        ]
    )
    _mod.handler(_event("Update"), None)
    assert client.calls == ["get", "get", "get", "publish"]


def test_a_failed_function_update_raises(fake):
    fake(configs=[{"LastUpdateStatus": "Failed", "LastUpdateStatusReason": "bad image"}])
    with pytest.raises(RuntimeError, match="bad image"):
        _mod.handler(_event(), None)


def test_an_update_that_never_finishes_times_out(fake, monkeypatch):
    fake(configs=[{"State": "Active", "LastUpdateStatus": "InProgress"}])
    ticks = iter(range(0, 10_000, 100))
    monkeypatch.setattr(_mod.time, "monotonic", lambda: next(ticks))
    with pytest.raises(RuntimeError, match="InProgress"):
        _mod.handler(_event(), None)


def test_a_conflict_is_retried(fake):
    client = fake(version="4", publish_errors=["ResourceConflictException"])
    result = _mod.handler(_event(), None)
    assert result["Data"]["Version"] == "4"
    assert client.calls == ["get", "publish", "get", "publish"]


def test_any_other_error_raises(fake):
    fake(publish_errors=["AccessDeniedException"])
    with pytest.raises(ClientError):
        _mod.handler(_event(), None)


def test_delete_makes_no_call(fake):
    client = fake()
    result = _mod.handler(_event("Delete", PhysicalResourceId=NAME), None)
    assert result == {"PhysicalResourceId": NAME}
    assert client.calls == []


def test_a_missing_function_name_raises(fake):
    fake()
    with pytest.raises(ValueError, match="FunctionName"):
        _mod.handler(_event(props={"ConfigurationDigest": "x"}), None)
