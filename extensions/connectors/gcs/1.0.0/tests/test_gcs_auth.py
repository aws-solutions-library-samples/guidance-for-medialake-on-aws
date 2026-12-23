"""The AWS-role to Google sign-in: the signed request, the exchange, the cache, the refusals."""

from __future__ import annotations

import json
import logging
from urllib.parse import unquote

import gcs_auth
import pytest
from botocore.credentials import Credentials
from shared_utilities.copy_worker.errors import SignInLost, StoreUnavailable

from tests.world import AUDIENCE, PROJECT_NUMBER, SHORT_ID, STS, FakeGoogle

CREDENTIALS = Credentials("AKIAEXAMPLE", "wJalrXUtnFEMI-secret-key", "session-token-value")


class Clock:
    def __init__(self) -> None:
        self.now = 1_000.0

    def __call__(self) -> float:
        return self.now


def make(google=None, clock=None, **kw):
    google = google or FakeGoogle()
    clock = clock or Clock()
    slept: list[float] = []
    auth = gcs_auth.GcsAuth(
        project_number=PROJECT_NUMBER,
        short_id=SHORT_ID,
        session=google,
        credentials=lambda: CREDENTIALS.get_frozen_credentials(),
        region="us-east-1",
        clock=clock,
        sleep=slept.append,
        **kw,
    )
    return auth, google, clock, slept


def test_the_audience_is_the_pool_provider_of_the_connector():
    auth, *_ = make()
    assert auth.audience == AUDIENCE
    assert gcs_auth.pool_provider_audience("42", "abcd1234").endswith(
        "/workloadIdentityPools/medialake-abcd1234/providers/medialake-aws"
    )


def test_the_provider_id_is_one_google_accepts_and_the_one_the_customer_template_makes():
    """Google refuses a provider id shorter than 4 or longer than 32 characters (a first
    live run refused ``aws``). The worker and the customer's Terraform must use one id."""
    import re
    from pathlib import Path

    provider_id = gcs_auth.POOL_PROVIDER_ID
    assert re.fullmatch(r"[a-z0-9-]{4,32}", provider_id)
    assert not provider_id.startswith("gcp-")  # a prefix Google reserves
    main_tf = (Path(__file__).resolve().parents[1] / "customer" / "main.tf").read_text()
    assert f'workload_identity_pool_provider_id = "{provider_id}"' in main_tf


def test_the_exchange_asks_google_for_a_read_only_token_for_the_pool():
    auth, google, *_ = make()
    token = auth.token()
    assert token == "ya29.tok-1"
    body = google.sts_bodies[0]
    assert google.calls[0]["url"] == STS and google.calls[0]["method"] == "POST"
    assert body["grant_type"] == "urn:ietf:params:oauth:grant-type:token-exchange"
    assert body["audience"] == AUDIENCE
    assert body["scope"] == "https://www.googleapis.com/auth/devstorage.read_only"
    assert body["requested_token_type"] == "urn:ietf:params:oauth:token-type:access_token"
    assert body["subject_token_type"] == "urn:ietf:params:aws:token-type:aws4_request"


def test_the_subject_token_is_a_signed_get_caller_identity_bound_to_the_pool():
    auth, google, *_ = make()
    auth.token()
    subject = google.subject_tokens[0]
    assert subject["method"] == "POST"
    assert subject["url"] == (
        "https://sts.us-east-1.amazonaws.com?Action=GetCallerIdentity&Version=2011-06-15"
    )
    headers = {h["key"]: h["value"] for h in subject["headers"]}
    assert headers["host"] == "sts.us-east-1.amazonaws.com"
    assert headers["x-goog-cloud-target-resource"] == AUDIENCE
    assert headers["x-amz-security-token"] == "session-token-value"
    assert "x-amz-date" in headers
    authorization = headers["Authorization"]
    assert authorization.startswith("AWS4-HMAC-SHA256 Credential=AKIAEXAMPLE/")
    assert "/us-east-1/sts/aws4_request" in authorization
    signed = authorization.split("SignedHeaders=")[1].split(",")[0].split(";")
    assert "x-goog-cloud-target-resource" in signed and "host" in signed
    assert "wJalrXUtnFEMI" not in json.dumps(subject)  # the secret key never leaves


def test_the_subject_token_is_url_encoded_json():
    token = gcs_auth.aws_subject_token(CREDENTIALS.get_frozen_credentials(), "eu-west-1", AUDIENCE)
    assert "{" not in token and "%7B" in token
    assert json.loads(unquote(token))["url"].startswith("https://sts.eu-west-1.amazonaws.com")


def test_the_token_is_cached_until_five_minutes_before_it_ends():
    auth, google, clock, _ = make()
    auth.token()
    clock.now += 3600 - 301
    assert auth.token() == "ya29.tok-1"
    assert len(google.tokens) == 1 and auth.exchanges == 1
    clock.now += 2
    assert auth.token() == "ya29.tok-2"
    assert len(google.tokens) == 2


def test_a_short_lived_token_is_asked_for_again_at_once():
    google = FakeGoogle()
    google.token_lifetime = 100  # shorter than the margin: never cached
    auth, _, clock, _ = make(google)
    auth.token()
    auth.token()
    assert len(google.tokens) == 2


def test_invalidate_makes_the_next_call_ask_again():
    auth, google, *_ = make()
    auth.token()
    auth.invalidate()
    auth.token()
    assert len(google.tokens) == 2


def test_google_refusing_the_request_is_a_lost_sign_in_with_no_retry():
    google = FakeGoogle()
    google.sts_status = 403
    auth, _, _, slept = make(google)
    with pytest.raises(SignInLost) as err:
        auth.token()
    assert err.value.code == "SIGN_IN_REFUSED" and err.value.status == 403
    assert len(google.sts_bodies) == 1 and slept == []


def test_a_busy_token_service_is_tried_again_then_unavailable():
    google = FakeGoogle()
    google.sts_faults = [503, 429]
    auth, _, _, slept = make(google)
    assert auth.token() == "ya29.tok-1"
    assert len(slept) == 2
    google2 = FakeGoogle()
    google2.sts_faults = [503] * 10
    auth2, *_ = make(google2)
    with pytest.raises(StoreUnavailable):
        auth2.token()
    assert len(google2.sts_bodies) == len(gcs_auth.RETRY_DELAYS) + 1


def test_an_answer_without_a_token_is_a_refusal():
    class Odd:
        def request(self, *a, **k):
            from tests.world import FakeResponse

            return FakeResponse(200, {"expires_in": 5})

    auth, *_ = make(Odd())
    with pytest.raises(SignInLost):
        auth.token()


def test_nothing_secret_reaches_the_logs_or_an_error(caplog):
    google = FakeGoogle()
    google.sts_status = 400
    auth, *_ = make(google)
    with caplog.at_level(logging.DEBUG), pytest.raises(SignInLost) as err:
        auth.token()
    text = caplog.text + str(err.value) + repr(err.value)
    for secret in ("wJalrXUtnFEMI", "session-token-value", "AWS4-HMAC", "subject_token"):
        assert secret not in text
