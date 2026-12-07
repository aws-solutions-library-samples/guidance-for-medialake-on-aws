"""The media signing material: one load per container, two lanes in parallel.

Measured on a test deployment before this module: every ``POST /media/access-session`` read three
SSM parameters one after another, an uncached secret, and re-parsed the RSA key — whose
validation alone was 250–700 ms on a 512 MB Lambda. These tests pin the replacement:

* the material is loaded once and reused until the TTL passes;
* a cold load is ONE ``GetParameters``, not three ``GetParameter`` calls;
* the key read runs IN PARALLEL with it (a barrier proves both are in flight at once);
* the parameter store's published ARN stays the authority over the name-addressed read;
* an unconfigured plane is ``None`` and is never cached.

"""

from __future__ import annotations

import threading

import pytest
import signing
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

ARN = "arn:aws:secretsmanager:us-east-1:123456789012:secret:ml/dev/media/signing-private-key-AbCdEf"
NAME = "ml/dev/media/signing-private-key"
PATHS = {
    "MEDIA_CLOUDFRONT_DOMAIN_SSM_PARAM": "/ml/dev/cloudfront-domain",
    "MEDIA_SIGNING_KEY_PAIR_ID_SSM_PARAM": "/ml/dev/media/signing-key-pair-id",
    "MEDIA_SIGNING_KEY_SECRET_ARN_SSM_PARAM": "/ml/dev/media/signing-key-secret-arn",
}
VALUES = {
    "/ml/dev/cloudfront-domain": "d123.cloudfront.net",
    "/ml/dev/media/signing-key-pair-id": "TESTKEYPAIRID",
    "/ml/dev/media/signing-key-secret-arn": ARN,
}


@pytest.fixture(scope="module")
def private_key():
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


@pytest.fixture(scope="module")
def pem(private_key):
    return private_key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode("ascii")


class FakeSsm:
    def __init__(self, values=VALUES, barrier=None, error=None):
        self.values, self.barrier, self.error = dict(values), barrier, error
        self.calls: list[list[str]] = []

    def get_parameters(self, Names):  # noqa: N803 — the boto3 keyword
        self.calls.append(list(Names))
        if self.barrier is not None:
            self.barrier.wait()
        if self.error is not None:
            raise self.error
        return {
            "Parameters": [{"Name": n, "Value": self.values[n]} for n in Names if n in self.values],
            "InvalidParameters": [n for n in Names if n not in self.values],
        }


class FakeSecrets:
    def __init__(self, pem, arn=ARN, barrier=None, fail_ids=()):
        self.pem, self.arn, self.barrier, self.fail_ids = pem, arn, barrier, set(fail_ids)
        self.calls: list[str] = []

    def get_secret_value(self, SecretId):  # noqa: N803 — the boto3 keyword
        self.calls.append(SecretId)
        if self.barrier is not None:
            self.barrier.wait()
        if SecretId in self.fail_ids:
            raise RuntimeError("ResourceNotFoundException")
        return {"ARN": self.arn, "SecretString": self.pem}


@pytest.fixture()
def env(monkeypatch):
    """The deployed shape: SSM paths plus the key's name, no direct values."""
    for var in (
        "MEDIA_CLOUDFRONT_DOMAIN",
        "MEDIA_SIGNING_KEY_PAIR_ID",
        "MEDIA_SIGNING_KEY_SECRET_ARN",
    ):
        monkeypatch.delenv(var, raising=False)
    for var, path in PATHS.items():
        monkeypatch.setenv(var, path)
    monkeypatch.setenv("MEDIA_SIGNING_KEY_SECRET_NAME", NAME)
    signing.clear_cache()
    yield monkeypatch
    signing.clear_cache()


def _install(monkeypatch, ssm, secrets, clock=None):
    monkeypatch.setattr(signing, "_clients", lambda: (ssm, secrets))
    if clock is not None:
        monkeypatch.setattr(signing, "_now", lambda: clock[0])


def _signs_verifiably(material, private_key):
    message = b"policy"
    signature = material.private_key.sign(message, padding.PKCS1v15(), hashes.SHA1())
    private_key.public_key().verify(signature, message, padding.PKCS1v15(), hashes.SHA1())


class TestAColdLoad:
    def test_config_is_one_batched_read_and_the_key_is_parsed(self, env, pem, private_key):
        ssm, secrets = FakeSsm(), FakeSecrets(pem)
        _install(env, ssm, secrets)

        material = signing.get_signing_material()

        assert material.media_domain == "d123.cloudfront.net"
        assert material.key_pair_id == "TESTKEYPAIRID"
        assert ssm.calls == [list(PATHS.values())]  # ONE call for all three
        assert secrets.calls == [NAME]  # by name — no need to wait for the ARN
        _signs_verifiably(material, private_key)

    def test_the_two_reads_are_in_flight_at_the_same_time(self, env, pem):
        # Each fake blocks until the OTHER has arrived. Run one after the other, the
        # first would wait on the barrier until it timed out and broke.
        barrier = threading.Barrier(2, timeout=5)
        _install(env, FakeSsm(barrier=barrier), FakeSecrets(pem, barrier=barrier))

        assert signing.get_signing_material() is not None

    def test_a_direct_arn_is_read_by_arn(self, env, pem):
        env.setenv("MEDIA_SIGNING_KEY_SECRET_ARN", ARN)
        ssm, secrets = FakeSsm(), FakeSecrets(pem)
        _install(env, ssm, secrets)

        signing.get_signing_material()

        assert secrets.calls == [ARN]
        assert "/ml/dev/media/signing-key-secret-arn" not in ssm.calls[0]

    def test_fully_direct_config_makes_no_parameter_call(self, env, pem):
        env.setenv("MEDIA_CLOUDFRONT_DOMAIN", "d123.cloudfront.net")
        env.setenv("MEDIA_SIGNING_KEY_PAIR_ID", "TESTKEYPAIRID")
        env.setenv("MEDIA_SIGNING_KEY_SECRET_ARN", ARN)
        ssm, secrets = FakeSsm(), FakeSecrets(pem)
        _install(env, ssm, secrets)

        assert signing.get_signing_material() is not None
        assert ssm.calls == []


class TestThePublishedArnIsTheAuthority:
    def test_a_key_found_under_another_arn_is_re_read_by_the_published_one(self, env, pem):
        # The name resolved to a different secret than the one the plane published.
        other = FakeSecrets(pem, arn="arn:aws:secretsmanager:us-east-1:1:secret:other-XyZ")
        ssm = FakeSsm()
        _install(env, ssm, other)

        signing.get_signing_material()

        assert other.calls == [NAME, ARN]

    def test_a_failed_name_read_falls_back_to_the_arn(self, env, pem):
        secrets = FakeSecrets(pem, fail_ids={NAME})
        _install(env, FakeSsm(), secrets)

        assert signing.get_signing_material() is not None
        assert secrets.calls == [NAME, ARN]

    def test_a_failed_arn_read_is_a_real_failure(self, env, pem):
        _install(env, FakeSsm(), FakeSecrets(pem, fail_ids={NAME, ARN}))

        with pytest.raises(RuntimeError):
            signing.get_signing_material()


class TestTheCache:
    def test_a_warm_call_makes_no_aws_call(self, env, pem):
        clock = [1000.0]
        ssm, secrets = FakeSsm(), FakeSecrets(pem)
        _install(env, ssm, secrets, clock)

        first = signing.get_signing_material()
        clock[0] += signing.TTL_SECONDS - 1
        second = signing.get_signing_material()

        assert second is first
        assert len(ssm.calls) == 1 and len(secrets.calls) == 1

    def test_it_reloads_after_the_ttl_so_a_new_key_is_picked_up(self, env, pem):
        clock = [1000.0]
        ssm, secrets = FakeSsm(), FakeSecrets(pem)
        _install(env, ssm, secrets, clock)

        signing.get_signing_material()
        clock[0] += signing.TTL_SECONDS + 1
        signing.get_signing_material()

        assert len(ssm.calls) == 2 and len(secrets.calls) == 2


class TestAnUnconfiguredPlane:
    def test_a_missing_parameter_is_none(self, env, pem):
        values = {k: v for k, v in VALUES.items() if "key-pair-id" not in k}
        _install(env, FakeSsm(values=values), FakeSecrets(pem))

        assert signing.get_signing_material() is None

    def test_none_is_not_cached_so_a_later_plane_is_found(self, env, pem):
        ssm = FakeSsm(values={})
        _install(env, ssm, FakeSecrets(pem))

        assert signing.get_signing_material() is None
        ssm.values = dict(VALUES)
        assert signing.get_signing_material() is not None

    def test_unreadable_parameters_are_none_as_before(self, env, pem):
        _install(env, FakeSsm(error=RuntimeError("AccessDenied")), FakeSecrets(pem))

        assert signing.get_signing_material() is None
