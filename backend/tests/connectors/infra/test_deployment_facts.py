"""Deployment facts read from SSM instead of the function's environment.

The connectors API function's environment is at Lambda's 4 KB limit, so the landing bucket
key and the outbound OIDC issuer are parameters (``connectors.infra.deployment_facts``).
These tests use a fake SSM client: nothing here calls AWS.
"""

from __future__ import annotations

import pytest
from botocore.exceptions import ClientError

from connectors.infra import deployment_facts as facts

KEY_PARAMETER = "/ml2/dev/core/kms-key-arn"
ISSUER_PARAMETER = "/ml2/dev/connectors/outbound-oidc-issuer"
KEY_ARN = "arn:aws:kms:us-east-1:123456789012:key/11111111-2222-3333-4444-555555555555"
ISSUER = "https://a1d2b0fd-1177-4468-9351-2fexample723.tokens.sts.global.api.aws"


class FakeSsm:
    def __init__(self, values=None, error=None):
        self.values = dict(values or {})
        self.error = error
        self.calls: list[str] = []

    def get_parameter(self, *, Name):  # noqa: N803 (the AWS SDK's own name)
        self.calls.append(Name)
        if self.error:
            raise ClientError({"Error": {"Code": self.error, "Message": "x"}}, "GetParameter")
        if Name not in self.values:
            raise ClientError(
                {"Error": {"Code": "ParameterNotFound", "Message": "x"}}, "GetParameter"
            )
        return {"Parameter": {"Name": Name, "Value": self.values[Name]}}


@pytest.fixture
def deployed(monkeypatch):
    """A deployed function: its prefix and environment, and neither fact in a variable."""
    monkeypatch.setenv("RESOURCE_PREFIX", "ml2")
    monkeypatch.setenv("ENVIRONMENT", "dev")
    monkeypatch.delenv(facts.LANDING_BUCKET_KMS_KEY_ENV, raising=False)
    monkeypatch.delenv(facts.OUTBOUND_OIDC_ISSUER_ENV, raising=False)
    clock = {"now": 1000.0}
    monkeypatch.setattr(facts.time, "monotonic", lambda: clock["now"])
    facts.forget()

    def use(ssm):
        monkeypatch.setattr(facts, "_client", ssm)
        return ssm

    use.clock = clock
    yield use
    facts.forget()


def test_the_paths_are_the_ones_the_stacks_write():
    assert facts.landing_bucket_kms_key_parameter("ml2", "dev") == KEY_PARAMETER
    assert facts.outbound_oidc_issuer_parameter("ml2", "dev") == ISSUER_PARAMETER


def test_the_key_is_read_from_the_core_stacks_parameter(deployed):
    ssm = deployed(FakeSsm({KEY_PARAMETER: KEY_ARN}))

    assert facts.landing_bucket_kms_key_arn() == KEY_ARN
    assert ssm.calls == [KEY_PARAMETER]


def test_the_issuer_is_read_from_the_connector_stacks_parameter(deployed):
    ssm = deployed(FakeSsm({ISSUER_PARAMETER: f"  {ISSUER}\n"}))

    assert facts.outbound_oidc_issuer_url() == ISSUER
    assert ssm.calls == [ISSUER_PARAMETER]


def test_a_value_that_was_read_is_kept_for_five_minutes(deployed):
    ssm = deployed(FakeSsm({KEY_PARAMETER: KEY_ARN}))

    facts.landing_bucket_kms_key_arn()
    deployed.clock["now"] += 299
    facts.landing_bucket_kms_key_arn()
    assert len(ssm.calls) == 1

    deployed.clock["now"] += 2
    facts.landing_bucket_kms_key_arn()
    assert len(ssm.calls) == 2


def test_a_parameter_that_is_not_there_is_empty_and_asked_again_after_a_minute(deployed):
    """The issuer parameter appears when a later deploy turns federation on: a warm
    container must see it without being replaced."""
    ssm = deployed(FakeSsm())

    assert facts.outbound_oidc_issuer_url() == ""
    deployed.clock["now"] += 59
    assert facts.outbound_oidc_issuer_url() == ""
    assert len(ssm.calls) == 1

    ssm.values[ISSUER_PARAMETER] = ISSUER
    deployed.clock["now"] += 2
    assert facts.outbound_oidc_issuer_url() == ISSUER


@pytest.mark.parametrize("code", ["AccessDeniedException", "ThrottlingException", "InternalError"])
def test_a_read_that_fails_is_empty_and_is_not_kept(deployed, code):
    ssm = deployed(FakeSsm({KEY_PARAMETER: KEY_ARN}, error=code))

    assert facts.landing_bucket_kms_key_arn() == ""

    ssm.error = None
    assert facts.landing_bucket_kms_key_arn() == KEY_ARN
    assert len(ssm.calls) == 2


def test_a_variable_of_the_facts_name_wins_and_no_parameter_is_read(deployed, monkeypatch):
    ssm = deployed(FakeSsm({KEY_PARAMETER: KEY_ARN, ISSUER_PARAMETER: ISSUER}))
    monkeypatch.setenv(facts.LANDING_BUCKET_KMS_KEY_ENV, "arn:aws:kms:us-east-1:1:key/k")
    monkeypatch.setenv(facts.OUTBOUND_OIDC_ISSUER_ENV, "")

    assert facts.landing_bucket_kms_key_arn() == "arn:aws:kms:us-east-1:1:key/k"
    assert facts.outbound_oidc_issuer_url() == ""
    assert ssm.calls == []


@pytest.mark.parametrize("missing", ["RESOURCE_PREFIX", "ENVIRONMENT"])
def test_without_the_deployments_names_nothing_is_read(deployed, monkeypatch, missing):
    ssm = deployed(FakeSsm({KEY_PARAMETER: KEY_ARN}))
    monkeypatch.delenv(missing)

    assert facts.landing_bucket_kms_key_arn() == ""
    assert ssm.calls == []
