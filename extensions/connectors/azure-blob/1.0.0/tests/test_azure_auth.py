"""The sign-in: the AWS web identity token, the Entra exchange, the cache and the refusals."""

from __future__ import annotations

import logging

import azure_auth
import pytest
from azure_auth import AzureAuth
from botocore.exceptions import ClientError
from shared_utilities.copy_worker.errors import SignInLost, StoreUnavailable

from tests.world import CLIENT_ID, DIRECTORY, TOKEN_URL, FakeAzure, FakeResponse, FakeSts, OldSts


def make(azure=None, *, client_id=CLIENT_ID, sts=None):
    azure = azure or FakeAzure()
    sts = sts or FakeSts(azure)
    clock = [1_000_000.0]
    sleeps: list[float] = []
    auth = AzureAuth(
        tenant_id=DIRECTORY,
        client_id=client_id,
        session=azure,
        sts=sts,
        region="eu-west-1",
        clock=lambda: clock[0],
        sleep=sleeps.append,
    )
    return auth, azure, sts, clock, sleeps


def client_error(code, status=403):
    return ClientError(
        {"Error": {"Code": code, "Message": "m"}, "ResponseMetadata": {"HTTPStatusCode": status}},
        "GetWebIdentityToken",
    )


# ------------------------------------------------------------------ what is asked of AWS and Entra


def test_aws_is_asked_for_an_rs256_token_for_the_one_audience_for_300_seconds():
    auth, _, sts, _, _ = make()
    auth.token()
    assert sts.calls == [
        {
            "Audience": ["api://AzureADTokenExchange"],
            "SigningAlgorithm": "RS256",
            "DurationSeconds": 300,
        }
    ]


def test_entra_gets_the_client_credentials_form_with_the_aws_token_as_the_assertion():
    auth, azure, sts, _, _ = make()
    assert auth.token() == "eyJ.access-1"
    (form,) = azure.entra_forms
    assert form == {
        "client_id": CLIENT_ID,
        "scope": "https://storage.azure.com/.default",
        "grant_type": "client_credentials",
        "client_assertion_type": "urn:ietf:params:oauth:client-assertion-type:jwt-bearer",
        "client_assertion": "aws.web.identity.1",
    }
    call = azure.calls[0]
    assert call["method"] == "POST" and call["url"] == TOKEN_URL
    assert DIRECTORY in call["url"]


def test_the_operation_is_the_sdks_get_web_identity_token_on_a_regional_endpoint():
    import boto3

    client = boto3.client(
        "sts", region_name="eu-west-1", endpoint_url="https://sts.eu-west-1.amazonaws.com"
    )
    model = client.meta.service_model.operation_model("GetWebIdentityToken")
    assert {"Audience", "SigningAlgorithm", "DurationSeconds"} <= set(model.input_shape.members)
    assert model.input_shape.required_members == ["Audience", "SigningAlgorithm"]
    assert "WebIdentityToken" in model.output_shape.members
    assert (
        azure_auth._regional_sts("eu-west-1").meta.endpoint_url
        == "https://sts.eu-west-1.amazonaws.com"
    )


# ------------------------------------------------------------------ the cache


def test_the_token_is_kept_until_five_minutes_before_it_ends_then_asked_for_again():
    auth, azure, sts, clock, _ = make()
    auth.token()
    clock[0] += azure.token_lifetime - 301
    assert auth.token() == "eyJ.access-1" and auth.exchanges == 1
    clock[0] += 2  # now inside the last five minutes
    assert auth.token() == "eyJ.access-2" and auth.exchanges == 2 and sts.count == 2


def test_invalidate_makes_the_next_call_ask_again():
    auth, _, sts, _, _ = make()
    auth.token()
    auth.invalidate()
    auth.token()
    assert sts.count == 2 and auth.exchanges == 2


# ------------------------------------------------------------------ the refusals


def test_no_client_id_is_a_sign_in_error_with_its_own_code_and_asks_nobody():
    auth, azure, sts, _, _ = make(client_id=None)
    with pytest.raises(SignInLost) as caught:
        auth.token()
    assert caught.value.code == "CLIENT_ID_MISSING"
    assert sts.calls == [] and azure.calls == []


def test_an_sdk_without_the_operation_says_so_with_a_clear_code_and_sends_nothing():
    auth, azure, _, _, _ = make(sts=OldSts())
    with pytest.raises(SignInLost) as caught:
        auth.token()
    assert caught.value.code == "WEB_IDENTITY_UNSUPPORTED" and azure.calls == []


def test_an_sdk_that_builds_the_method_late_is_the_same_error():
    class Late:
        def get_web_identity_token(self, **_kw):
            raise AttributeError("no such operation")

    auth, _, _, _, _ = make(sts=Late())
    with pytest.raises(SignInLost) as caught:
        auth.token()
    assert caught.value.code == "WEB_IDENTITY_UNSUPPORTED"


@pytest.mark.parametrize(
    ("aws_code", "ours"),
    [
        ("OutboundWebIdentityFederationDisabled", "WEB_IDENTITY_DISABLED"),
        ("AccessDenied", "WEB_IDENTITY_DENIED"),
    ],
)
def test_aws_refusals_are_named(aws_code, ours):
    auth, azure, sts, _, _ = make()
    sts.error = client_error(aws_code)
    with pytest.raises(SignInLost) as caught:
        auth.token()
    assert caught.value.code == ours and azure.calls == []


def test_a_throttled_aws_is_unavailable_not_a_lost_sign_in():
    auth, _, sts, _, _ = make()
    sts.error = client_error("ThrottlingException", 429)
    with pytest.raises(StoreUnavailable) as caught:
        auth.token()
    assert not isinstance(caught.value, SignInLost)


def test_an_answer_without_a_token_is_refused():
    class Empty:
        def get_web_identity_token(self, **_kw):
            return {"Expiration": 1}

    auth, _, _, _, _ = make(sts=Empty())
    with pytest.raises(SignInLost) as caught:
        auth.token()
    assert caught.value.code == "WEB_IDENTITY_DENIED"


def test_entra_refusing_the_assertion_is_a_lost_sign_in_with_the_aadsts_number():
    auth, azure, _, _, sleeps = make()
    azure.entra_status = 400
    with pytest.raises(SignInLost) as caught:
        auth.token()
    assert caught.value.code == "SIGN_IN_REFUSED" and caught.value.status == 400
    assert caught.value.detail == "AADSTS70021"
    assert sleeps == []  # a refusal is not retried


def test_a_wrong_client_id_is_refused_by_entra():
    auth, _, _, _, _ = make(client_id="99999999-bbbb-cccc-dddd-eeeeeeeeeeee")
    with pytest.raises(SignInLost) as caught:
        auth.token()
    assert caught.value.code == "SIGN_IN_REFUSED" and caught.value.detail == "AADSTS700016"


def test_entra_outages_are_retried_then_unavailable():
    auth, azure, _, _, sleeps = make()
    azure.entra_faults = [503, 500, 429, 502]
    with pytest.raises(StoreUnavailable) as caught:
        auth.token()
    assert caught.value.code == "ENTRA_UNAVAILABLE" or caught.value.status in (429, 502, 503)
    assert len(sleeps) == len(azure_auth.RETRY_DELAYS)


def test_entra_outages_that_clear_are_ridden_out():
    auth, azure, _, _, _ = make()
    azure.entra_faults = [503, 503]
    assert auth.token() == "eyJ.access-1"


def test_an_answer_with_no_access_token_is_refused():
    class Session:
        def request(self, *_a, **_k):
            return FakeResponse(200, {"expires_in": 3600})

    azure = FakeAzure()
    auth = AzureAuth(
        tenant_id=DIRECTORY, client_id=CLIENT_ID, session=Session(), sts=FakeSts(azure)
    )
    with pytest.raises(SignInLost):
        auth.token()


# ------------------------------------------------------------------ nothing signed or secret leaks


def test_no_error_and_no_log_holds_a_token_or_the_assertion(caplog):
    caplog.set_level(logging.DEBUG)
    auth, azure, sts, _, _ = make()
    auth.token()
    azure.entra_status = 400
    auth.invalidate()
    with pytest.raises(SignInLost) as caught:
        auth.token()
    secrets = [*azure.tokens, *azure.valid_assertions, "client_assertion"]
    for secret in secrets:
        assert secret not in caplog.text
        assert secret not in str(caught.value) and secret not in repr(caught.value.__dict__)
