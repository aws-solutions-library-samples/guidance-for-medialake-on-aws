"""The signed caller identity a service call carries (signed service identity).

``mint_identity_proof`` presigns an ``sts:GetCallerIdentity`` request; the custom
authorizer redeems it at STS for the caller's role. What has to hold for that to be a
proof rather than a header anyone can write:

* the presign covers EXACTLY ``host`` and the audience header, so the authorizer can
  re-create the request and STS can verify the signature;
* the audience is the host the call goes to — a proof minted for one endpoint fails at
  every other, because the signature covers it;
* it is short-lived (``X-Amz-Expires`` 300; the authorizer refuses more than 900);
* it carries a session token when the credentials do (every Lambda role does);
* minting is local and cached per credentials/audience/region, refreshed before expiry.

No network: presigning is computation.
"""

from __future__ import annotations

import hashlib
import hmac
from urllib.parse import parse_qs, quote

import pytest
from botocore.credentials import Credentials
from shared_utilities.identity_proof import (
    AUDIENCE_HEADER,
    IDENTITY_PROOF_HEADER,
    PROOF_TTL_S,
    REFRESH_MARGIN_S,
    IdentityProofError,
    audience_for_url,
    clear_identity_proof_cache,
    identity_proof_headers,
    mint_identity_proof,
)

HOST = "abc123.execute-api.us-east-1.amazonaws.com"
CREDS = Credentials("AKIAIOSFODNN7EXAMPLE", "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY", "SESSION")


@pytest.fixture(autouse=True)
def _fresh_cache():
    clear_identity_proof_cache()
    yield
    clear_identity_proof_cache()


def _params(proof: str) -> dict[str, str]:
    return {key: values[0] for key, values in parse_qs(proof, keep_blank_values=True).items()}


def _sigv4(params: dict[str, str], *, host: str, audience: str, secret: str) -> str:
    """The signature STS computes for a presigned GET carrying ``audience``.

    Written out by hand (AWS SigV4, query-string form) rather than by calling botocore,
    so the assertion is about what STS will verify, not about botocore agreeing with
    itself. The payload hash is that of the empty body the authorizer sends: a generic
    (non-S3) presign signs the real payload, not ``UNSIGNED-PAYLOAD``.
    """
    amz_date = params["X-Amz-Date"]
    _key, date, region, service, _terminal = params["X-Amz-Credential"].split("/")
    query = sorted((k, v) for k, v in params.items() if k != "X-Amz-Signature")
    canonical_query = "&".join(f"{quote(k, safe='-_.~')}={quote(v, safe='-_.~')}" for k, v in query)
    canonical_request = "\n".join(
        [
            "GET",
            "/",
            canonical_query,
            f"host:{host}",
            f"{AUDIENCE_HEADER}:{audience}",
            "",
            f"host;{AUDIENCE_HEADER}",
            hashlib.sha256(b"").hexdigest(),
        ]
    )
    scope = f"{date}/{region}/{service}/aws4_request"
    string_to_sign = "\n".join(
        [
            "AWS4-HMAC-SHA256",
            amz_date,
            scope,
            hashlib.sha256(canonical_request.encode()).hexdigest(),
        ]
    )

    def _hmac(key: bytes, msg: str) -> bytes:
        return hmac.new(key, msg.encode(), hashlib.sha256).digest()

    signing_key = _hmac(
        _hmac(_hmac(_hmac(f"AWS4{secret}".encode(), date), region), service), "aws4_request"
    )
    return hmac.new(signing_key, string_to_sign.encode(), hashlib.sha256).hexdigest()


class TestTheProofIsAPresignedGetCallerIdentity:
    def test_it_names_the_sts_action(self):
        params = _params(mint_identity_proof(audience=HOST, credentials=CREDS, region="us-east-1"))
        assert params["Action"] == "GetCallerIdentity"
        assert params["Version"] == "2011-06-15"
        assert params["X-Amz-Algorithm"] == "AWS4-HMAC-SHA256"

    def test_it_signs_exactly_the_host_and_the_audience(self):
        """The authorizer re-creates the request with these two headers and nothing else;
        a third signed header could not be reproduced and STS would reject the proof."""
        params = _params(mint_identity_proof(audience=HOST, credentials=CREDS, region="us-east-1"))
        assert params["X-Amz-SignedHeaders"] == f"host;{AUDIENCE_HEADER}"

    def test_it_is_scoped_to_sts_in_the_callers_region(self):
        params = _params(mint_identity_proof(audience=HOST, credentials=CREDS, region="eu-west-1"))
        access_key, _date, region, service, terminal = params["X-Amz-Credential"].split("/")
        assert (access_key, region, service, terminal) == (
            "AKIAIOSFODNN7EXAMPLE",
            "eu-west-1",
            "sts",
            "aws4_request",
        )

    def test_it_is_short_lived(self):
        params = _params(mint_identity_proof(audience=HOST, credentials=CREDS, region="us-east-1"))
        assert int(params["X-Amz-Expires"]) == PROOF_TTL_S == 300

    def test_it_carries_the_session_token(self):
        params = _params(mint_identity_proof(audience=HOST, credentials=CREDS, region="us-east-1"))
        assert params["X-Amz-Security-Token"] == "SESSION"

    def test_the_secret_never_appears(self):
        proof = mint_identity_proof(audience=HOST, credentials=CREDS, region="us-east-1")
        assert CREDS.secret_key not in proof


class TestTheAudienceIsInsideTheSignature:
    def test_sts_verifies_the_proof_for_the_audience_it_was_minted_for(self):
        """What STS recomputes, given the request the authorizer re-creates: the host it
        forwards to and the audience header set to the host the AUTHORIZER was reached
        on. The signature matches only for the minted audience — so a proof minted for
        one endpoint fails at every other, on signature mismatch."""
        params = _params(mint_identity_proof(audience=HOST, credentials=CREDS, region="us-east-1"))
        sts_host = "sts.us-east-1.amazonaws.com"
        assert params["X-Amz-Signature"] == _sigv4(
            params, host=sts_host, audience=HOST, secret=CREDS.secret_key
        )
        assert params["X-Amz-Signature"] != _sigv4(
            params,
            host=sts_host,
            audience="other.execute-api.us-east-1.amazonaws.com",
            secret=CREDS.secret_key,
        )

    def test_the_proof_is_bound_to_the_sts_region_it_names(self):
        params = _params(mint_identity_proof(audience=HOST, credentials=CREDS, region="eu-west-1"))
        # The authorizer redeems at sts.{credential-scope region}; the host is signed.
        assert params["X-Amz-Signature"] == _sigv4(
            params, host="sts.eu-west-1.amazonaws.com", audience=HOST, secret=CREDS.secret_key
        )

    def test_the_audience_is_lower_cased(self):
        upper = mint_identity_proof(audience=HOST.upper(), credentials=CREDS, region="us-east-1")
        lower = mint_identity_proof(audience=HOST, credentials=CREDS, region="us-east-1")
        # Same cache key: the audience is normalised before it is signed.
        assert upper == lower

    def test_an_empty_audience_is_refused(self):
        with pytest.raises(ValueError, match="audience"):
            mint_identity_proof(audience="  ", credentials=CREDS)


class TestAudienceForUrl:
    @pytest.mark.parametrize(
        ("url", "expected"),
        [
            (f"https://{HOST}/v1/assets", HOST),
            (f"https://{HOST.upper()}/v1/assets", HOST),
            (f"https://{HOST}:443/v1/assets", HOST),
            ("https://api.example.com/v1/x?y=1", "api.example.com"),
        ],
    )
    def test_it_is_the_host_lower_cased_without_a_port(self, url, expected):
        # API Gateway reports the Host it was reached on without a port; the authorizer
        # verifies against that.
        assert audience_for_url(url) == expected

    def test_a_url_without_a_host_is_refused(self):
        with pytest.raises(ValueError):
            audience_for_url("/v1/assets")


class TestCaching:
    def test_a_proof_is_reused_until_it_nears_expiry_then_re_minted(self, monkeypatch):
        import botocore.auth

        signed = {"n": 0}
        real_add_auth = botocore.auth.SigV4QueryAuth.add_auth

        def counting(self, request):
            signed["n"] += 1
            return real_add_auth(self, request)

        monkeypatch.setattr(botocore.auth.SigV4QueryAuth, "add_auth", counting)
        now = {"t": 1_800_000_000.0}
        clock = lambda: now["t"]  # noqa: E731

        def mint():
            return mint_identity_proof(
                audience=HOST, credentials=CREDS, region="us-east-1", clock=clock
            )

        first = mint()
        now["t"] += PROOF_TTL_S - REFRESH_MARGIN_S - 1
        assert mint() == first
        assert signed["n"] == 1, "a live proof must be served from the cache"
        # Past the refresh point: a proof is never sent with less than the margin left.
        now["t"] += 2
        mint()
        assert signed["n"] == 2

    def test_other_credentials_get_their_own_proof(self):
        other = Credentials("AKIAOTHER0000000000", "secret", "OTHER-SESSION")
        a = mint_identity_proof(audience=HOST, credentials=CREDS, region="us-east-1")
        b = mint_identity_proof(audience=HOST, credentials=other, region="us-east-1")
        assert _params(a)["X-Amz-Credential"] != _params(b)["X-Amz-Credential"]

    def test_a_rotated_session_token_is_not_served_the_old_proof(self):
        rotated = Credentials(CREDS.access_key, CREDS.secret_key, "ROTATED")
        mint_identity_proof(audience=HOST, credentials=CREDS, region="us-east-1")
        proof = mint_identity_proof(audience=HOST, credentials=rotated, region="us-east-1")
        assert _params(proof)["X-Amz-Security-Token"] == "ROTATED"


class TestHeaders:
    def test_identity_proof_headers_names_the_header(self):
        headers = identity_proof_headers(f"https://{HOST}/v1/x", credentials=CREDS)
        assert list(headers) == [IDENTITY_PROOF_HEADER]
        assert _params(headers[IDENTITY_PROOF_HEADER])["Action"] == "GetCallerIdentity"

    def test_no_credentials_is_an_error_not_an_unsigned_call(self, monkeypatch):
        import botocore.session

        class _NoCreds:
            def get_credentials(self):
                return None

        monkeypatch.setattr(botocore.session, "Session", _NoCreds)
        with pytest.raises(IdentityProofError):
            mint_identity_proof(audience=HOST)


#: The proof for fixed inputs. The TypeScript minter
#: (``layers/node-middleware-js/nodejs/node_middleware/identity_proof.ts``, and its copy
#: in the Models service) is pinned to the SAME constant by ``identity_proof.test.mjs``,
#: so the two languages cannot drift apart without one of these failing.
KNOWN_ANSWER = (
    "Action=GetCallerIdentity&Version=2011-06-15&X-Amz-Algorithm=AWS4-HMAC-SHA256"
    "&X-Amz-Credential=AKIAIOSFODNN7EXAMPLE%2F20261007%2Fus-east-1%2Fsts%2Faws4_request"
    "&X-Amz-Date=20261007T123456Z&X-Amz-Expires=300&X-Amz-SignedHeaders=host%3Bx-ml-audience"
    "&X-Amz-Security-Token=FwoGZXIvYXdzEJr%2F%2F%2F%2F%2F%2F%2F%2F%2F%2FwEaDOEXAMPLE%2BTOKEN%2F%3D"
    "&X-Amz-Signature=d719e82a6e2c91d5dda2b73c47310798afa9de8622f9051b6d141a7eb88fe69a"
)


class TestTheKnownAnswer:
    def test_fixed_inputs_give_the_pinned_proof(self, monkeypatch):
        import datetime

        import botocore.auth

        monkeypatch.setattr(
            botocore.auth,
            "get_current_datetime",
            lambda: datetime.datetime(2026, 10, 7, 12, 34, 56),
        )
        creds = Credentials(
            "AKIAIOSFODNN7EXAMPLE",
            "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",
            "FwoGZXIvYXdzEJr//////////wEaDOEXAMPLE+TOKEN/=",
        )
        proof = mint_identity_proof(
            audience="abc123.execute-api.us-east-1.amazonaws.com",
            credentials=creds,
            region="us-east-1",
        )
        assert proof == KNOWN_ANSWER

    def test_the_pinned_proof_is_what_sts_verifies(self):
        params = _params(KNOWN_ANSWER)
        assert params["X-Amz-Signature"] == _sigv4(
            params,
            host="sts.us-east-1.amazonaws.com",
            audience="abc123.execute-api.us-east-1.amazonaws.com",
            secret="wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",
        )
