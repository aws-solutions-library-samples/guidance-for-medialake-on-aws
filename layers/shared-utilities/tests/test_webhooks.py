"""Tests for shared_utilities.webhooks — signing, verifiers, JWKS cache, policy evaluation.

Expected signature values come from ``contracts/webhooks/signature-vectors.json``, whose
values are vendor-published or computed with openssl — never with this library.
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import socket
import urllib.error
import urllib.request
from pathlib import Path

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding as KeyEncoding
from cryptography.hazmat.primitives.serialization import PublicFormat
from shared_utilities.webhooks import (
    AuthPolicy,
    InboundRequest,
    SecretMaterial,
    SignatureError,
    VerifierConfigError,
    VerifierSpec,
    evaluate_policy,
    jwks,
    sign_standard_webhook,
    validate_verifier,
    verify_standard_webhook,
)
from shared_utilities.webhooks.jwks import JwksCache, JwksError
from shared_utilities.webhooks.signing import check_timestamp, parse_rfc3339
from shared_utilities.webhooks.verifiers import FalVerifier

VECTORS = json.loads(
    (
        Path(__file__).resolve().parents[3] / "contracts" / "webhooks" / "signature-vectors.json"
    ).read_text()
)

NOW = 1_700_000_000


def _request(headers=None, body=b"", ip="198.51.100.7", now=NOW) -> InboundRequest:
    return InboundRequest(headers=headers or {}, body=body, source_ip=ip, now=now)


def _secrets(**refs: SecretMaterial):
    def resolve(ref: str) -> SecretMaterial:
        return refs[ref]

    return resolve


def _policy(*specs: dict, mode: str = "all") -> AuthPolicy:
    return AuthPolicy(mode=mode, verifiers=[VerifierSpec(**s) for s in specs])


# ---------------------------------------------------------------------------
# signing
# ---------------------------------------------------------------------------


class TestStandardWebhooks:
    @pytest.mark.parametrize("vector", VECTORS["standardWebhooks"], ids=lambda v: v["name"])
    def test_sign_matches_published_vector(self, vector):
        assert (
            sign_standard_webhook(
                vector["secret"], vector["msgId"], vector["timestamp"], vector["body"].encode()
            )
            == vector["signature"]
        )

    @pytest.mark.parametrize("vector", VECTORS["standardWebhooks"], ids=lambda v: v["name"])
    def test_verify_published_vector(self, vector):
        verify_standard_webhook(
            [vector["secret"]],
            msg_id=vector["msgId"],
            timestamp=str(vector["timestamp"]),
            signature_header=f"v1,bogus {vector['signature']}",
            body=vector["body"].encode(),
            now=vector["timestamp"] + 10,
        )

    def test_tampered_body_is_refused(self):
        vector = VECTORS["standardWebhooks"][0]
        with pytest.raises(SignatureError) as exc:
            verify_standard_webhook(
                [vector["secret"]],
                msg_id=vector["msgId"],
                timestamp=str(vector["timestamp"]),
                signature_header=vector["signature"],
                body=b'{"test": 1}',
                now=vector["timestamp"],
            )
        assert exc.value.code == "signature_mismatch"

    def test_replay_outside_tolerance_is_refused(self):
        vector = VECTORS["standardWebhooks"][0]
        with pytest.raises(SignatureError) as exc:
            verify_standard_webhook(
                [vector["secret"]],
                msg_id=vector["msgId"],
                timestamp=str(vector["timestamp"]),
                signature_header=vector["signature"],
                body=vector["body"].encode(),
                now=vector["timestamp"] + 301,
            )
        assert exc.value.code == "timestamp_out_of_tolerance"


class TestTimestamp:
    def test_future_skew_beyond_tolerance_refused(self):
        with pytest.raises(SignatureError):
            check_timestamp(NOW + 301, now=NOW)

    def test_non_integer_refused(self):
        with pytest.raises(SignatureError) as exc:
            check_timestamp("yesterday", now=NOW)
        assert exc.value.code == "timestamp_invalid"


# ---------------------------------------------------------------------------
# hmac + presets
# ---------------------------------------------------------------------------


class TestHmacAndPresets:
    @pytest.mark.parametrize("vector", VECTORS["hmac"], ids=lambda v: v["name"])
    def test_generic_hmac_matches_vendor_vector(self, vector):
        policy = _policy(
            {
                "type": "hmac",
                "config": {"secretRef": "s", "header": vector["header"], "prefix": "sha256="},
            }
        )
        result = evaluate_policy(
            policy,
            _request({vector["header"]: vector["headerValue"]}, vector["body"].encode()),
            _secrets(s=SecretMaterial(vector["secret"])),
        )
        assert result.ok, result.code

    def test_jira_preset_verifies_documented_vector(self):
        vector = VECTORS["hmac"][0]
        result = evaluate_policy(
            _policy({"type": "jira", "config": {"secretRef": "s"}}),
            _request({"x-hub-signature": vector["headerValue"]}, vector["body"].encode()),
            _secrets(s=SecretMaterial(vector["secret"])),
        )
        assert result.ok

    def test_github_preset_verifies_documented_vector(self):
        vector = VECTORS["hmac"][1]
        result = evaluate_policy(
            _policy({"type": "github", "config": {"secretRef": "s"}}),
            _request({"X-Hub-Signature-256": vector["headerValue"]}, vector["body"].encode()),
            _secrets(s=SecretMaterial(vector["secret"])),
        )
        assert result.ok

    def test_preset_rejects_overrides(self):
        with pytest.raises(VerifierConfigError):
            validate_verifier(
                VerifierSpec(type="jira", config={"secretRef": "s", "header": "X-Other"})
            )

    def test_wrong_secret_fails(self):
        vector = VECTORS["hmac"][0]
        result = evaluate_policy(
            _policy({"type": "jira", "config": {"secretRef": "s"}}),
            _request({"X-Hub-Signature": vector["headerValue"]}, vector["body"].encode()),
            _secrets(s=SecretMaterial("not-the-secret")),
        )
        assert not result.ok
        assert result.code == "signature_mismatch"

    def test_previous_secret_accepted_only_inside_grace_window(self):
        vector = VECTORS["hmac"][0]
        headers = {"X-Hub-Signature": vector["headerValue"]}
        rotated = SecretMaterial("new", previous=vector["secret"], previous_valid_until=NOW + 60)
        policy = _policy({"type": "jira", "config": {"secretRef": "s"}})
        assert evaluate_policy(
            policy, _request(headers, vector["body"].encode()), _secrets(s=rotated)
        ).ok
        assert not evaluate_policy(
            policy, _request(headers, vector["body"].encode(), now=NOW + 61), _secrets(s=rotated)
        ).ok

    def test_timestamped_template(self):
        # Signed payload "{timestamp}.{body}" — the TwelveLabs vector expressed as generic hmac.
        vector = VECTORS["twelvelabs"][0]
        sig = vector["headerValue"].split("v1=")[1]
        policy = _policy(
            {
                "type": "hmac",
                "config": {
                    "secretRef": "s",
                    "header": "X-Sig",
                    "signedPayload": "{timestamp}.{body}",
                    "timestampHeader": "X-Ts",
                },
            }
        )
        request = _request(
            {"X-Sig": sig, "X-Ts": str(vector["timestamp"])},
            vector["body"].encode(),
            now=vector["timestamp"],
        )
        assert evaluate_policy(policy, request, _secrets(s=SecretMaterial(vector["secret"]))).ok

    def test_template_must_include_body(self):
        with pytest.raises(VerifierConfigError):
            validate_verifier(
                VerifierSpec(
                    type="hmac",
                    config={"secretRef": "s", "header": "X", "signedPayload": "{timestamp}"},
                )
            )

    def test_missing_secret_denies(self):
        result = evaluate_policy(
            _policy({"type": "jira", "config": {"secretRef": "gone"}}),
            _request({"X-Hub-Signature": "sha256=00"}, b"x"),
            _secrets(),
        )
        assert not result.ok
        assert result.code == "secret_unavailable"


# ---------------------------------------------------------------------------
# TwelveLabs
# ---------------------------------------------------------------------------


class TestTwelveLabs:
    vector = VECTORS["twelvelabs"][0]

    def _eval(self, header: str, body: bytes, now: int):
        return evaluate_policy(
            _policy({"type": "twelvelabs", "config": {"secretRef": "tl"}}),
            _request({"TL-Signature": header}, body, now=now),
            _secrets(tl=SecretMaterial(self.vector["secret"])),
        )

    def test_documented_format_verifies(self):
        result = self._eval(
            self.vector["headerValue"], self.vector["body"].encode(), self.vector["timestamp"] + 5
        )
        assert result.ok, result.code

    def test_stale_notification_refused(self):
        result = self._eval(
            self.vector["headerValue"], self.vector["body"].encode(), self.vector["timestamp"] + 400
        )
        assert result.code == "timestamp_out_of_tolerance"

    def test_parsed_and_reserialized_body_fails(self):
        # The docs warn: parsing the body first changes the signature.
        reserialized = json.dumps(json.loads(self.vector["body"]), indent=1).encode()
        result = self._eval(self.vector["headerValue"], reserialized, self.vector["timestamp"])
        assert result.code == "signature_mismatch"

    def test_malformed_header(self):
        assert self._eval("garbage", b"{}", NOW).code == "signature_malformed"


# ---------------------------------------------------------------------------
# fal (ED25519 + JWKS)
# ---------------------------------------------------------------------------


def _fal_fixture():
    private = Ed25519PrivateKey.generate()
    public_raw = private.public_key().public_bytes(KeyEncoding.Raw, PublicFormat.Raw)
    jwk = {
        "kty": "OKP",
        "crv": "Ed25519",
        "x": base64.urlsafe_b64encode(public_raw).rstrip(b"=").decode(),
    }
    return private, jwk


def _fal_headers(private, body: bytes, *, user="user-1", request_id="req-1", ts=NOW):
    message = "\n".join([request_id, user, str(ts), hashlib.sha256(body).hexdigest()]).encode()
    return {
        "X-Fal-Webhook-Request-Id": request_id,
        "X-Fal-Webhook-User-Id": user,
        "X-Fal-Webhook-Timestamp": str(ts),
        "X-Fal-Webhook-Signature": private.sign(message).hex(),
    }


class TestFal:
    def _verifier(self, keys):
        calls = []

        def fetch(url):
            calls.append(url)
            return {"keys": keys()}

        return FalVerifier(JwksCache(fetch, clock=lambda: NOW)), calls

    def _eval(self, verifier, headers, body, config=None):
        return evaluate_policy(
            _policy({"type": "fal", "config": config or {}}),
            _request(headers, body),
            _secrets(),
            registry={"fal": verifier},
        )

    def test_valid_signature_with_delivery_id_and_principal(self):
        private, jwk = _fal_fixture()
        verifier, _ = self._verifier(lambda: [jwk])
        body = b'{"request_id":"req-1","status":"OK"}'
        result = self._eval(verifier, _fal_headers(private, body), body)
        assert result.ok, result.code
        assert result.delivery_id == "req-1"
        assert result.principal == "user-1"

    def test_other_fal_account_refused(self):
        private, jwk = _fal_fixture()
        verifier, _ = self._verifier(lambda: [jwk])
        body = b"{}"
        result = self._eval(
            verifier, _fal_headers(private, body), body, {"expectedUserId": "someone-else"}
        )
        assert result.code == "principal_mismatch"

    def test_tampered_body_refused(self):
        private, jwk = _fal_fixture()
        verifier, _ = self._verifier(lambda: [jwk])
        result = self._eval(verifier, _fal_headers(private, b"{}"), b'{"x":1}')
        assert result.code == "signature_mismatch"

    def test_rotated_key_triggers_one_refresh(self):
        old_private, old_jwk = _fal_fixture()
        new_private, new_jwk = _fal_fixture()
        published = [[old_jwk]]
        verifier, calls = self._verifier(lambda: published[0])
        body = b"{}"
        assert self._eval(verifier, _fal_headers(old_private, body), body).ok
        published[0] = [old_jwk, new_jwk]
        assert self._eval(verifier, _fal_headers(new_private, body), body).ok
        assert len(calls) == 2

    def test_missing_headers(self):
        verifier, _ = self._verifier(lambda: [])
        assert self._eval(verifier, {}, b"{}").code == "signature_missing"


class TestJwksCache:
    def test_serves_stale_keys_when_refresh_fails_within_grace(self):
        now = [NOW]
        responses = [{"keys": [{"x": "a"}]}]

        def fetch(_url):
            if not responses:
                raise OSError("down")
            return responses.pop()

        cache = JwksCache(fetch, ttl_seconds=60, stale_grace_seconds=60, clock=lambda: now[0])
        assert cache.keys("https://k") == [{"x": "a"}]
        now[0] += 90
        assert cache.keys("https://k") == [{"x": "a"}]
        now[0] += 60
        with pytest.raises(JwksError):
            cache.keys("https://k")

    def test_ttl_capped_at_24h(self):
        cache = JwksCache(lambda _u: {"keys": []}, ttl_seconds=10**9)
        assert cache._ttl == 24 * 60 * 60


class TestDefaultJwksFetch:
    """The JWKS URL can be tenant-configured, so the real fetch refuses private
    hosts and redirects instead of following them into the VPC."""

    URL = "https://keys.example.com/.well-known/jwks.json"

    class _Opener:
        def __init__(self, body: bytes = b'{"keys": [{"kid": "k1"}]}', error=None):
            self.body, self.error, self.requests = body, error, []

        def open(self, request, timeout):
            self.requests.append(request)
            if self.error is not None:
                raise self.error
            return io.BytesIO(self.body)

    def _resolve_to(self, monkeypatch, address: str) -> None:
        family = socket.AF_INET6 if ":" in address else socket.AF_INET
        monkeypatch.setattr(
            jwks.socket,
            "getaddrinfo",
            lambda *_a, **_k: [(family, socket.SOCK_STREAM, 6, "", (address, 443))],
        )

    def test_http_url_is_refused(self, monkeypatch):
        opener = self._Opener()
        monkeypatch.setattr(jwks, "_OPENER", opener)
        with pytest.raises(JwksError, match="https"):
            jwks._default_fetch("http://keys.example.com/jwks.json")
        assert opener.requests == []

    @pytest.mark.parametrize("address", ["10.0.0.1", "127.0.0.1", "169.254.169.254", "::1"])
    def test_a_host_on_a_private_address_is_refused(self, monkeypatch, address):
        opener = self._Opener()
        monkeypatch.setattr(jwks, "_OPENER", opener)
        self._resolve_to(monkeypatch, address)
        with pytest.raises(JwksError, match="non-public"):
            jwks._default_fetch(self.URL)
        assert opener.requests == []

    def test_a_host_that_does_not_resolve_is_refused(self, monkeypatch):
        def fail(*_a, **_k):
            raise socket.gaierror("no such host")

        monkeypatch.setattr(jwks.socket, "getaddrinfo", fail)
        with pytest.raises(JwksError):
            jwks._default_fetch(self.URL)

    def test_a_public_host_is_fetched_through_the_opener(self, monkeypatch):
        opener = self._Opener()
        monkeypatch.setattr(jwks, "_OPENER", opener)
        self._resolve_to(monkeypatch, "93.184.215.14")
        assert jwks._default_fetch(self.URL) == {"keys": [{"kid": "k1"}]}
        assert opener.requests[0].full_url == self.URL

    def test_a_redirect_becomes_a_jwks_error(self, monkeypatch):
        redirect = urllib.error.HTTPError(
            self.URL, 302, "Found", {"Location": "http://169.254.169.254/"}, None
        )
        monkeypatch.setattr(jwks, "_OPENER", self._Opener(error=redirect))
        self._resolve_to(monkeypatch, "93.184.215.14")
        with pytest.raises(JwksError):
            JwksCache().keys(self.URL)

    def test_the_opener_follows_no_redirects(self):
        redirectors = [
            h for h in jwks._OPENER.handlers if isinstance(h, urllib.request.HTTPRedirectHandler)
        ]
        assert redirectors
        assert all(isinstance(h, jwks._NoRedirects) for h in redirectors)
        assert redirectors[0].redirect_request(None, None, 302, "Found", {}, "http://x/") is None


# ---------------------------------------------------------------------------
# bearer, ip_allowlist, url_secret, policy modes
# ---------------------------------------------------------------------------


class TestOtherVerifiers:
    def test_bearer_header_and_scheme(self):
        policy = _policy({"type": "bearer", "config": {"secretRef": "t"}})
        secrets = _secrets(t=SecretMaterial("tok-123"))
        assert evaluate_policy(policy, _request({"authorization": "bearer tok-123"}), secrets).ok
        assert (
            evaluate_policy(policy, _request({"Authorization": "Bearer nope"}), secrets).code
            == "credential_mismatch"
        )
        assert (
            evaluate_policy(policy, _request({"Authorization": "tok-123"}), secrets).code
            == "credential_malformed"
        )

    def test_bearer_bare_header(self):
        policy = _policy(
            {"type": "bearer", "config": {"secretRef": "t", "header": "X-Api-Key", "scheme": ""}}
        )
        assert evaluate_policy(
            policy, _request({"X-Api-Key": "tok"}), _secrets(t=SecretMaterial("tok"))
        ).ok

    def test_ip_allowlist(self):
        policy = _policy({"type": "ip_allowlist", "config": {"cidrs": ["198.51.100.0/24"]}})
        assert evaluate_policy(policy, _request(ip="198.51.100.7"), _secrets()).ok
        assert (
            evaluate_policy(policy, _request(ip="203.0.113.1"), _secrets()).code
            == "source_ip_denied"
        )

    def test_ip_allowlist_rejects_bad_cidr(self):
        with pytest.raises(VerifierConfigError):
            validate_verifier(VerifierSpec(type="ip_allowlist", config={"cidrs": ["nope"]}))

    def test_url_secret_requires_acknowledgement(self):
        with pytest.raises(VerifierConfigError):
            validate_verifier(VerifierSpec(type="url_secret", config={}))
        verifier, _ = validate_verifier(
            VerifierSpec(type="url_secret", config={"acknowledged": True})
        )
        assert verifier.proves_origin is False

    def test_all_mode_requires_every_verifier(self):
        policy = _policy(
            {"type": "bearer", "config": {"secretRef": "t"}},
            {"type": "ip_allowlist", "config": {"cidrs": ["10.0.0.0/8"]}},
        )
        result = evaluate_policy(
            policy, _request({"Authorization": "Bearer tok"}), _secrets(t=SecretMaterial("tok"))
        )
        assert not result.ok
        assert result.code == "source_ip_denied"

    def test_any_mode_accepts_one(self):
        policy = _policy(
            {"type": "bearer", "config": {"secretRef": "t"}},
            {"type": "ip_allowlist", "config": {"cidrs": ["198.51.100.0/24"]}},
            mode="any",
        )
        assert evaluate_policy(policy, _request(), _secrets(t=SecretMaterial("tok"))).ok

    def test_unknown_type_in_stored_policy_denies(self):
        result = evaluate_policy(
            _policy({"type": "removed-verifier", "config": {}}), _request(), _secrets()
        )
        assert not result.ok
        assert result.code == "config_invalid"

    def test_verifier_exception_denies_without_leaking(self):
        class Boom:
            type = "boom"
            config_model = VerifierSpec.__base__  # pydantic BaseModel: accepts {}
            proves_origin = True

            def verify(self, *_):
                raise RuntimeError("secret-derived detail")

        result = evaluate_policy(
            _policy({"type": "boom", "config": {}}),
            _request(),
            _secrets(),
            registry={"boom": Boom()},
        )
        assert result.code == "verifier_error"

    def test_policy_requires_a_verifier(self):
        with pytest.raises(ValueError):
            AuthPolicy(verifiers=[])


# ---------------------------------------------------------------------------
# jwt
# ---------------------------------------------------------------------------


def _b64u(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def _int_b64u(value: int) -> str:
    return _b64u(value.to_bytes((value.bit_length() + 7) // 8, "big"))


def _jwt_keys():
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa
    from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature

    rsa_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    ec_key = ec.generate_private_key(ec.SECP256R1())
    ed_key = Ed25519PrivateKey.generate()
    rn = rsa_key.public_key().public_numbers()
    en = ec_key.public_key().public_numbers()
    jwks = [
        {"kty": "RSA", "kid": "rsa", "n": _int_b64u(rn.n), "e": _int_b64u(rn.e)},
        {
            "kty": "EC",
            "kid": "ec",
            "crv": "P-256",
            "x": _b64u(en.x.to_bytes(32, "big")),
            "y": _b64u(en.y.to_bytes(32, "big")),
        },
        {
            "kty": "OKP",
            "kid": "ed",
            "crv": "Ed25519",
            "x": _b64u(ed_key.public_key().public_bytes(KeyEncoding.Raw, PublicFormat.Raw)),
        },
    ]

    def sign(alg: str, signing_input: bytes) -> bytes:
        if alg == "RS256":
            return rsa_key.sign(signing_input, padding.PKCS1v15(), hashes.SHA256())
        if alg == "ES256":
            r, s = decode_dss_signature(ec_key.sign(signing_input, ec.ECDSA(hashes.SHA256())))
            return r.to_bytes(32, "big") + s.to_bytes(32, "big")
        return ed_key.sign(signing_input)

    return jwks, sign


JWKS, SIGN = _jwt_keys()
KID = {"RS256": "rsa", "ES256": "ec", "EdDSA": "ed"}
JWT_CONFIG = {
    "issuer": "https://idp.example",
    "audience": "medialake-hooks",
    "jwksUrl": "https://idp.example/jwks",
}


def _token(alg="RS256", kid=None, **claims) -> str:
    body = {
        "iss": "https://idp.example",
        "aud": "medialake-hooks",
        "iat": NOW,
        "exp": NOW + 300,
        "jti": "j-1",
        "sub": "svc-1",
        **claims,
    }
    body = {k: v for k, v in body.items() if v is not None}
    header = _b64u(json.dumps({"alg": alg, "kid": kid or KID.get(alg, "rsa")}).encode())
    payload = _b64u(json.dumps(body).encode())
    signing_input = f"{header}.{payload}".encode()
    return f"{header}.{payload}.{_b64u(SIGN(alg, signing_input))}"


class TestJwt:
    def _eval(self, token, config=None):
        from shared_utilities.webhooks.verifiers import JwtVerifier

        verifier = JwtVerifier(JwksCache(lambda _u: {"keys": JWKS}, clock=lambda: NOW))
        return evaluate_policy(
            _policy({"type": "jwt", "config": config or JWT_CONFIG}),
            _request({"Authorization": f"Bearer {token}"}),
            _secrets(),
            registry={"jwt": verifier},
        )

    @pytest.mark.parametrize("alg", ["RS256", "ES256", "EdDSA"])
    def test_each_algorithm_verifies(self, alg):
        result = self._eval(_token(alg))
        assert result.ok, result.code
        assert result.delivery_id == "j-1"
        assert result.principal == "svc-1"

    def test_alg_none_and_hs256_refused(self):
        for alg in ("none", "HS256"):
            header = _b64u(json.dumps({"alg": alg}).encode())
            payload = _b64u(json.dumps({"iss": "https://idp.example"}).encode())
            assert self._eval(f"{header}.{payload}.").code == "algorithm_not_allowed"

    def test_wrong_issuer_and_audience(self):
        assert self._eval(_token(iss="https://evil")).code == "issuer_mismatch"
        assert self._eval(_token(aud="other")).code == "audience_mismatch"
        assert self._eval(_token(aud=["x", "medialake-hooks"])).ok

    def test_expiry_and_lifetime(self):
        assert self._eval(_token(exp=NOW - 120)).code == "token_expired"
        assert self._eval(_token(exp=None)).code == "token_expiry_missing"
        assert self._eval(_token(exp=NOW + 7200)).code == "token_lifetime_too_long"
        assert (
            self._eval(_token(nbf=NOW + 600, iat=None, exp=NOW + 900)).code == "token_not_yet_valid"
        )

    def test_tampered_payload(self):
        header, _payload, sig = _token().split(".")
        forged = _b64u(
            json.dumps(
                {
                    "iss": "https://idp.example",
                    "aud": "medialake-hooks",
                    "iat": NOW,
                    "exp": NOW + 60,
                    "sub": "admin",
                }
            ).encode()
        )
        assert self._eval(f"{header}.{forged}.{sig}").code == "signature_mismatch"

    def test_key_of_wrong_type_for_alg_does_not_verify(self):
        # An RS256 header pointing at the EC key id.
        assert self._eval(_token("RS256", kid="ec")).code == "signature_mismatch"

    def test_algorithm_allowlist(self):
        config = {**JWT_CONFIG, "algorithms": ["EdDSA"]}
        assert self._eval(_token("RS256"), config).code == "algorithm_not_allowed"

    def test_required_claims_match(self):
        config = {
            **JWT_CONFIG,
            "requiredClaims": {"email": "push@p.iam.example", "email_verified": True, "n": 3},
        }
        assert self._eval(_token(email="push@p.iam.example", email_verified=True, n=3), config).ok

    def test_required_claim_missing(self):
        config = {**JWT_CONFIG, "requiredClaims": {"email": "push@p.iam.example"}}
        assert self._eval(_token(), config).code == "claim_mismatch"

    def test_required_claim_wrong_value(self):
        config = {**JWT_CONFIG, "requiredClaims": {"email": "push@p.iam.example"}}
        assert self._eval(_token(email="other@p.iam.example"), config).code == "claim_mismatch"
        config = {**JWT_CONFIG, "requiredClaims": {"email_verified": True}}
        assert self._eval(_token(email_verified=False), config).code == "claim_mismatch"

    def test_required_claim_types_are_not_coerced(self):
        as_bool = {**JWT_CONFIG, "requiredClaims": {"email_verified": True}}
        assert self._eval(_token(email_verified="true"), as_bool).code == "claim_mismatch"
        assert self._eval(_token(email_verified=1), as_bool).code == "claim_mismatch"
        as_str = {**JWT_CONFIG, "requiredClaims": {"email_verified": "true"}}
        assert self._eval(_token(email_verified=True), as_str).code == "claim_mismatch"
        as_int = {**JWT_CONFIG, "requiredClaims": {"n": 1}}
        assert self._eval(_token(n=True), as_int).code == "claim_mismatch"
        assert self._eval(_token(n=1), as_int).ok

    def test_required_claims_do_not_replace_the_other_checks(self):
        config = {**JWT_CONFIG, "requiredClaims": {"email": "a@b.example"}}
        assert self._eval(_token(email="a@b.example", aud="other"), config).code == (
            "audience_mismatch"
        )

    def test_required_claims_config_limits(self):
        from shared_utilities.webhooks.verifiers import JwtConfig

        many = {f"c{i}": "x" for i in range(9)}
        with pytest.raises(ValueError):
            JwtConfig.model_validate({**JWT_CONFIG, "requiredClaims": many})
        assert JwtConfig.model_validate(
            {**JWT_CONFIG, "requiredClaims": {f"c{i}": "x" for i in range(8)}}
        )
        with pytest.raises(ValueError):
            JwtConfig.model_validate({**JWT_CONFIG, "requiredClaims": {"a": 1.5}})
        with pytest.raises(ValueError):
            JwtConfig.model_validate({**JWT_CONFIG, "requiredClaims": {"a": None}})


# ---------------------------------------------------------------------------
# box presets (RFC 3339 timestamp, base64, body then timestamp)
# ---------------------------------------------------------------------------

BOX = VECTORS["box"][0]
BOX_POLICY = _policy(
    {"type": "box", "config": {"secretRef": "primary"}},
    {"type": "box_secondary", "config": {"secretRef": "secondary"}},
    mode="any",
)


def _box_request(headers: dict | None = None, *, body: bytes | None = None, now: int | None = None):
    base = {
        "BOX-DELIVERY-TIMESTAMP": BOX["timestamp"],
        "BOX-SIGNATURE-PRIMARY": BOX["primarySignature"],
        "BOX-SIGNATURE-SECONDARY": BOX["secondarySignature"],
    }
    base.update(headers or {})
    return _request(
        base,
        BOX["body"].encode() if body is None else body,
        now=BOX["timestampEpoch"] + 300 if now is None else now,
    )


def _box_secrets(primary: str = BOX["primaryKey"], secondary: str = BOX["secondaryKey"]):
    def resolve(ref: str) -> SecretMaterial:
        value = {"primary": primary, "secondary": secondary}[ref]
        if not value:
            raise KeyError(ref)  # what the ingress's reader does for an unset field
        return SecretMaterial(value)

    return resolve


class TestBoxPreset:
    def test_rfc3339_parses_offsets(self):
        assert parse_rfc3339(BOX["timestamp"]) == BOX["timestampEpoch"]
        assert parse_rfc3339("2026-01-15T17:00:00Z") == BOX["timestampEpoch"]
        assert parse_rfc3339("2026-01-15T17:00:00.123456+00:00") == BOX["timestampEpoch"]
        assert parse_rfc3339("2026-01-15T10:00:00-0700") == BOX["timestampEpoch"]

    @pytest.mark.parametrize(
        "value", ["", "yesterday", "2026-01-15", "2026-01-15T10:00:00", "2026-13-15T10:00:00Z"]
    )
    def test_rfc3339_refuses_malformed(self, value):
        with pytest.raises(ValueError):
            parse_rfc3339(value)

    def test_check_timestamp_rfc3339_window_is_ten_minutes_inclusive(self):
        epoch = BOX["timestampEpoch"]
        assert check_timestamp(
            BOX["timestamp"], now=epoch + 600, tolerance_seconds=600, rfc3339=True
        )
        with pytest.raises(SignatureError) as exc:
            check_timestamp(BOX["timestamp"], now=epoch + 601, tolerance_seconds=600, rfc3339=True)
        assert exc.value.code == "timestamp_out_of_tolerance"
        with pytest.raises(SignatureError) as exc:
            check_timestamp("1768496400", now=epoch, rfc3339=True)
        assert exc.value.code == "timestamp_invalid"

    def test_epoch_default_still_refuses_rfc3339(self):
        with pytest.raises(SignatureError) as exc:
            check_timestamp(BOX["timestamp"], now=BOX["timestampEpoch"])
        assert exc.value.code == "timestamp_invalid"

    def test_both_signatures_verify(self):
        assert evaluate_policy(BOX_POLICY, _box_request(), _box_secrets()).ok

    def test_secondary_alone_verifies_when_primary_key_rotated_away(self):
        result = evaluate_policy(
            BOX_POLICY, _box_request(), _box_secrets(primary="rotated-away-key")
        )
        assert result.ok

    def test_primary_alone_verifies_when_secondary_key_is_unset(self):
        assert evaluate_policy(BOX_POLICY, _box_request(), _box_secrets(secondary="")).ok

    def test_unset_keys_fail_closed(self):
        result = evaluate_policy(BOX_POLICY, _box_request(), _box_secrets(primary="", secondary=""))
        assert not result.ok
        assert {r.code for r in result.results} == {"secret_unavailable"}

    def test_a_signature_does_not_verify_under_the_other_key(self):
        swapped = _box_request(
            {"BOX-SIGNATURE-PRIMARY": "AAAA", "BOX-SIGNATURE-SECONDARY": BOX["primarySignature"]}
        )
        assert not evaluate_policy(
            BOX_POLICY, swapped, _box_secrets("wrong", BOX["secondaryKey"])
        ).ok

    def test_tampered_body_timestamp_and_key_fail(self):
        assert not evaluate_policy(BOX_POLICY, _box_request(body=b"{}"), _box_secrets()).ok
        later = {"BOX-DELIVERY-TIMESTAMP": "2026-01-15T10:00:01-07:00"}
        assert not evaluate_policy(BOX_POLICY, _box_request(later), _box_secrets()).ok
        assert not evaluate_policy(BOX_POLICY, _box_request(), _box_secrets("x", "y")).ok

    def test_timestamp_older_than_ten_minutes_is_refused(self):
        epoch = BOX["timestampEpoch"]
        assert evaluate_policy(BOX_POLICY, _box_request(now=epoch + 600), _box_secrets()).ok
        late = evaluate_policy(BOX_POLICY, _box_request(now=epoch + 601), _box_secrets())
        assert not late.ok
        assert {r.code for r in late.results} == {"timestamp_out_of_tolerance"}

    @pytest.mark.parametrize(
        "missing", ["BOX-DELIVERY-TIMESTAMP", "BOX-SIGNATURE-PRIMARY", "BOX-SIGNATURE-SECONDARY"]
    )
    def test_a_missing_header_fails_its_verifier(self, missing):
        request = _box_request()
        headers = {k: v for k, v in request.headers.items() if k != missing}
        bare = _request(headers, request.body, now=request.now)
        only_primary = _policy({"type": "box", "config": {"secretRef": "primary"}})
        only_secondary = _policy({"type": "box_secondary", "config": {"secretRef": "secondary"}})
        failing = {
            "BOX-DELIVERY-TIMESTAMP": (only_primary, only_secondary),
            "BOX-SIGNATURE-PRIMARY": (only_primary,),
            "BOX-SIGNATURE-SECONDARY": (only_secondary,),
        }[missing]
        for policy in failing:
            assert not evaluate_policy(policy, bare, _box_secrets()).ok

    def test_box_preset_rejects_overrides(self):
        with pytest.raises(VerifierConfigError):
            validate_verifier(
                VerifierSpec(type="box", config={"secretRef": "s", "toleranceSeconds": 3000})
            )
