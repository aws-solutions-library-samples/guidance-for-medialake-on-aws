"""The outbound_identity_federation custom resource handler, over a stubbed IAM client.

No AWS call is made. The stub answers like the two IAM operations do (IAM API reference:
EnableOutboundWebIdentityFederation fails with ``FeatureEnabled`` when the feature is
already on; GetOutboundWebIdentityFederationInfo fails with ``FeatureDisabled`` when it is
off).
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
    / "outbound_identity_federation"
    / "handler.py"
)
_spec = importlib.util.spec_from_file_location(
    "outbound_identity_federation_handler", _HANDLER_PATH
)
assert _spec is not None and _spec.loader is not None
_mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_mod)

ISSUER = "https://a1d2b0fd-1177-4468-9351-2fexample723.tokens.sts.global.api.aws"


def _error(code: str, operation: str) -> ClientError:
    return ClientError({"Error": {"Code": code, "Message": code}}, operation)


class FakeIam:
    """The two operations, with the account's state in ``enabled``."""

    def __init__(self, *, enabled: bool = False, race: bool = False) -> None:
        self.enabled = enabled
        self.race = race
        self.calls: list[str] = []

    def get_outbound_web_identity_federation_info(self):
        self.calls.append("get")
        if not self.enabled:
            raise _error("FeatureDisabled", "GetOutboundWebIdentityFederationInfo")
        return {"IssuerIdentifier": ISSUER, "JwtVendingEnabled": True}

    def enable_outbound_web_identity_federation(self):
        self.calls.append("enable")
        if self.race or self.enabled:
            self.enabled = True
            raise _error("FeatureEnabled", "EnableOutboundWebIdentityFederation")
        self.enabled = True
        return {"IssuerIdentifier": ISSUER}


class FakeIamWithoutTheOperations:
    """An SDK that predates the feature."""

    def __init__(self) -> None:
        self.calls: list[str] = []


@pytest.fixture
def use(monkeypatch):
    def _use(client):
        monkeypatch.setattr(_mod, "iam", client)
        return client

    return _use


def _event(request_type="Create", **extra):
    return {"RequestType": request_type, "ResourceProperties": {"Revision": "1"}, **extra}


def test_create_turns_the_feature_on_and_answers_the_issuer(use):
    iam = use(FakeIam(enabled=False))

    out = _mod.handler(_event(), None)

    assert iam.enabled is True
    assert iam.calls == ["get", "enable", "get"]
    assert out["Data"] == {"IssuerUrl": ISSUER}
    assert out["PhysicalResourceId"] == _mod.PHYSICAL_ID


def test_an_account_that_has_it_on_is_not_asked_to_enable_it_again(use):
    iam = use(FakeIam(enabled=True))

    out = _mod.handler(_event(), None)

    assert iam.calls == ["get"]
    assert out["Data"] == {"IssuerUrl": ISSUER}


def test_update_is_the_same_as_create(use):
    iam = use(FakeIam(enabled=True))

    out = _mod.handler(_event("Update", PhysicalResourceId=_mod.PHYSICAL_ID), None)

    assert iam.calls == ["get"]
    assert out["Data"] == {"IssuerUrl": ISSUER}


def test_a_second_create_after_the_first_changes_nothing(use):
    iam = use(FakeIam(enabled=False))

    first = _mod.handler(_event(), None)
    second = _mod.handler(_event(), None)

    assert first == second
    assert iam.calls.count("enable") == 1


def test_someone_turning_it_on_between_the_read_and_the_call_is_not_a_failure(use):
    class Racing(FakeIam):
        def get_outbound_web_identity_federation_info(self):
            self.calls.append("get")
            if self.calls.count("get") == 1:
                raise _error("FeatureDisabled", "GetOutboundWebIdentityFederationInfo")
            return {"IssuerIdentifier": ISSUER, "JwtVendingEnabled": True}

    iam = use(Racing(enabled=False, race=True))

    out = _mod.handler(_event(), None)

    assert out["Data"] == {"IssuerUrl": ISSUER}
    assert iam.calls == ["get", "enable", "get"]


def test_an_sdk_without_the_operations_fails_with_a_message_that_says_so(use):
    iam = use(FakeIamWithoutTheOperations())

    with pytest.raises(RuntimeError) as err:
        _mod.handler(_event(), None)

    message = str(err.value)
    assert "enable_outbound_web_identity_federation" in message
    assert "get_outbound_web_identity_federation_info" in message
    assert "SDK" in message
    assert iam.calls == []


def test_an_sdk_with_only_one_of_the_operations_fails_the_same_way(use):
    class OnlyInfo(FakeIamWithoutTheOperations):
        def get_outbound_web_identity_federation_info(self):
            raise AssertionError("must not be called")

    use(OnlyInfo())

    with pytest.raises(RuntimeError, match="enable_outbound_web_identity_federation"):
        _mod.handler(_event(), None)


@pytest.mark.parametrize("code", ["AccessDenied", "ServiceFailure", "Throttling"])
def test_any_other_iam_error_on_the_read_fails_the_resource(use, code):
    class Broken(FakeIam):
        def get_outbound_web_identity_federation_info(self):
            raise _error(code, "GetOutboundWebIdentityFederationInfo")

    use(Broken())

    with pytest.raises(ClientError):
        _mod.handler(_event(), None)


def test_any_other_iam_error_on_enable_fails_the_resource(use):
    class CannotEnable(FakeIam):
        def enable_outbound_web_identity_federation(self):
            self.calls.append("enable")
            raise _error("AccessDenied", "EnableOutboundWebIdentityFederation")

    use(CannotEnable(enabled=False))

    with pytest.raises(ClientError):
        _mod.handler(_event(), None)


@pytest.mark.parametrize(
    "issuer", ["", "http://x.example", "no-scheme.example", "https://" + "a" * 510]
)
def test_an_unusable_issuer_address_fails_the_resource(use, issuer):
    class OddIssuer(FakeIam):
        def get_outbound_web_identity_federation_info(self):
            self.calls.append("get")
            return {"IssuerIdentifier": issuer, "JwtVendingEnabled": True}

    use(OddIssuer(enabled=True))

    with pytest.raises(RuntimeError, match="issuer"):
        _mod.handler(_event(), None)


def test_a_feature_that_is_still_off_after_enabling_fails_the_resource(use):
    class StillOff(FakeIam):
        def enable_outbound_web_identity_federation(self):
            self.calls.append("enable")
            return {"IssuerIdentifier": ISSUER}

    use(StillOff(enabled=False))

    with pytest.raises(RuntimeError, match="not on"):
        _mod.handler(_event(), None)


@pytest.mark.parametrize("physical_id", [None, "outbound-web-identity-federation", "other"])
def test_delete_does_nothing_to_the_account(use, physical_id):
    iam = use(FakeIam(enabled=True))
    event = _event("Delete")
    if physical_id:
        event["PhysicalResourceId"] = physical_id

    out = _mod.handler(event, None)

    assert iam.calls == []
    assert iam.enabled is True
    assert out["PhysicalResourceId"] == (physical_id or _mod.PHYSICAL_ID)


def test_delete_does_nothing_even_when_the_sdk_cannot_do_the_work(use):
    iam = use(FakeIamWithoutTheOperations())

    _mod.handler(_event("Delete"), None)

    assert iam.calls == []


def test_the_handler_never_names_the_disable_operation():
    import ast

    tree = ast.parse(_HANDLER_PATH.read_text())
    docstrings = {
        id(node.body[0].value)
        for node in ast.walk(tree)
        if isinstance(node, (ast.Module, ast.FunctionDef))
        and node.body
        and isinstance(node.body[0], ast.Expr)
        and isinstance(node.body[0].value, ast.Constant)
    }
    names = [
        node.value.lower()
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and id(node) not in docstrings
    ] + [node.id.lower() for node in ast.walk(tree) if isinstance(node, ast.Name)]
    names += [node.attr.lower() for node in ast.walk(tree) if isinstance(node, ast.Attribute)]

    # "FeatureDisabled" is the error code IAM answers a read with; it is not the operation.
    assert not [n for n in names if "disable_outbound" in n or "disableoutbound" in n]


def test_the_real_sdk_has_both_operations_the_handler_calls():
    """The SDK installed here knows the two operations, so the handler's names are right."""
    import boto3

    client = boto3.client("iam", region_name="us-east-1")

    assert hasattr(client, _mod.ENABLE_OPERATION)
    assert hasattr(client, _mod.INFO_OPERATION)
