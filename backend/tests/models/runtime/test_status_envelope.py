"""Signed status from location agents (fake-cloud part).

A real P-256 key signs the digest exactly as KMS ``Sign`` (``MessageType=DIGEST``,
``ECDSA_SHA_256``) does, returning a DER signature.
"""

from __future__ import annotations

import base64
import copy
from collections.abc import Iterator
from datetime import UTC, datetime

import boto3
import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, utils
from moto import mock_aws

from models.runtime.infra.runtime_table import RuntimeTable
from models.runtime.infra.status_signature import verify_digest_signature
from models.runtime.infra.table_schema import TABLE_DEFINITION, create_table_kwargs
from models.runtime.state.status_envelope import (
    Envelope,
    StatusRefusal,
    canonical_json,
    check_event,
    envelope_digest,
    fingerprint,
    stream_key,
)

ACCOUNT, REGION, LOC = "210987654321", "eu-central-1", "loc-eu-central-1-a"
NOW = datetime(2026, 11, 12, 7, 0, tzinfo=UTC)


class Key:
    def __init__(self) -> None:
        self.private = ec.generate_private_key(ec.SECP256R1())
        self.der = self.private.public_key().public_bytes(
            serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
        )
        self.fingerprint = fingerprint(self.der)

    def sign(self, digest: bytes) -> str:
        sig = self.private.sign(digest, ec.ECDSA(utils.Prehashed(hashes.SHA256())))
        return base64.b64encode(sig).decode()


def _wire(seq: int = 1, **over) -> dict:
    wire = {
        "detailType": "ModelDeploymentObserved",
        "accountId": ACCOUNT,
        "region": REGION,
        "locationId": LOC,
        "entityKind": "Deployment",
        "entityId": "01JC8ZK0000000000000000D01",
        "seq": seq,
        "desiredStateVersion": 3,
        "observedAt": "2026-11-12T07:00:00Z",
        "snapshot": {"status": "ready", "version": "1.0.0", "reason": None},
    }
    wire.update(over)
    return wire


def _event(key: Key, wire: dict, **over) -> dict:
    event = {
        "detail-type": wire["detailType"],
        "account": ACCOUNT,
        "region": REGION,
        "detail": {
            "envelope": wire,
            "signature": key.sign(envelope_digest(wire)),
            "keyFingerprint": key.fingerprint,
        },
    }
    event.update(over)
    return event


def _locations(*keys: Key) -> dict:
    return {
        LOC: {
            "account_id": ACCOUNT,
            "region": REGION,
            "fingerprints": [k.fingerprint for k in keys],
        }
    }


def _verify(event: dict, pinned: dict[str, bytes], locations: dict) -> Envelope | StatusRefusal:
    checked = check_event(event, locations=locations)
    if isinstance(checked, StatusRefusal):
        return checked
    envelope, digest, signature, fp = checked
    ok = verify_digest_signature(
        public_key_der=pinned[fp], expected_fingerprint=fp, digest=digest, signature=signature
    )
    return envelope if ok else StatusRefusal("BAD_SIGNATURE", "bad signature")


def test_rfc8785_canonical_form() -> None:
    assert canonical_json({"b": 1, "a": [True, None, "é"], "A": {"y": 2, "x": 1}}) == (
        '{"A":{"x":1,"y":2},"a":[true,null,"é"],"b":1}'.encode()
    )
    with pytest.raises(ValueError):
        canonical_json({"rate": 0.5})


def test_a_signed_envelope_verifies() -> None:
    key = Key()
    got = _verify(_event(key, _wire()), {key.fingerprint: key.der}, _locations(key))
    assert isinstance(got, Envelope) and got.seq == 1 and got.snapshot["status"] == "ready"


def test_a_forged_or_altered_envelope_is_refused() -> None:
    key, other = Key(), Key()
    pinned, locs = {key.fingerprint: key.der}, _locations(key)
    forged = _event(key, _wire())
    forged["detail"]["signature"] = other.sign(envelope_digest(_wire()))
    assert _verify(forged, pinned, locs).code == "BAD_SIGNATURE"
    altered = _event(key, _wire())
    altered["detail"]["envelope"] = copy.deepcopy(altered["detail"]["envelope"])
    altered["detail"]["envelope"]["snapshot"]["status"] = "failed"
    assert _verify(altered, pinned, locs).code == "BAD_SIGNATURE"


@pytest.mark.parametrize(
    ("change", "code"),
    [
        ({"detail-type": "ModelLocationHealth"}, "DETAIL_TYPE_MISMATCH"),
        ({"detail-type": "SomethingElse"}, "UNKNOWN_DETAIL_TYPE"),
        ({"account": "111111111111"}, "ACCOUNT_MISMATCH"),
        ({"region": "eu-west-1"}, "REGION_MISMATCH"),
    ],
)
def test_an_event_that_disagrees_with_its_envelope_is_refused(change, code) -> None:
    key = Key()
    event = _event(key, _wire(), **change)
    assert _verify(event, {key.fingerprint: key.der}, _locations(key)).code == code


def test_an_envelope_naming_another_account_than_the_location_is_refused() -> None:
    key = Key()
    wire = _wire(accountId="111111111111")
    event = _event(key, wire, account="111111111111")
    assert _verify(event, {key.fingerprint: key.der}, _locations(key)).code == "ACCOUNT_MISMATCH"


def test_an_unknown_location_or_unpinned_key_is_refused() -> None:
    key, other = Key(), Key()
    assert (
        _verify(_event(key, _wire(locationId="loc-x")), {}, _locations(key)).code
        == "UNKNOWN_LOCATION"
    )
    assert _verify(_event(other, _wire()), {}, _locations(key)).code == "UNPINNED_KEY"
    malformed = _event(key, _wire())
    malformed["detail"]["signature"] = "not base64!"
    assert _verify(malformed, {}, _locations(key)).code == "MALFORMED"


def test_a_rotated_key_verifies_during_the_overlap_and_fails_after_unpinning() -> None:
    old, new = Key(), Key()
    pinned = {old.fingerprint: old.der, new.fingerprint: new.der}
    both = _locations(old, new)
    assert isinstance(_verify(_event(old, _wire()), pinned, both), Envelope)
    assert isinstance(_verify(_event(new, _wire()), pinned, both), Envelope)
    after = _locations(new)
    assert _verify(_event(old, _wire()), pinned, after).code == "UNPINNED_KEY"


def test_a_pinned_fingerprint_must_match_the_key_bytes() -> None:
    key, other = Key(), Key()
    digest = envelope_digest(_wire())
    sig = base64.b64decode(key.sign(digest))
    assert not verify_digest_signature(
        public_key_der=other.der, expected_fingerprint=key.fingerprint, digest=digest, signature=sig
    )


@pytest.fixture
def table(monkeypatch) -> Iterator[RuntimeTable]:
    for k, v in {
        "AWS_DEFAULT_REGION": "eu-west-1",
        "AWS_ACCESS_KEY_ID": "t",
        "AWS_SECRET_ACCESS_KEY": "t",
    }.items():
        monkeypatch.setenv(k, v)
    with mock_aws():
        client = boto3.client("dynamodb", region_name="eu-west-1")
        client.create_table(**create_table_kwargs("ml-dev-models-runtime"))
        client.update_time_to_live(
            TableName="ml-dev-models-runtime",
            TimeToLiveSpecification=TABLE_DEFINITION["TimeToLiveSpecification"],
        )
        yield RuntimeTable("ml-dev-models-runtime", client=client)


def test_newer_replaces_and_equal_or_older_is_skipped_so_out_of_order_converges(table) -> None:
    fp = "sha256:" + "0" * 64
    e = {n: Envelope.from_wire(_wire(seq=n, snapshot={"status": f"s{n}"})) for n in (1, 2, 3)}
    # delivered 2, 1, 3, 3, 2
    assert table.apply_stream_snapshot(e[2], key_fingerprint=fp, now=NOW) is True
    assert table.apply_stream_snapshot(e[1], key_fingerprint=fp, now=NOW) is False
    assert table.apply_stream_snapshot(e[3], key_fingerprint=fp, now=NOW) is True
    assert table.apply_stream_snapshot(e[3], key_fingerprint=fp, now=NOW) is False
    assert table.apply_stream_snapshot(e[2], key_fingerprint=fp, now=NOW) is False
    stored = table.get_stream(stream_key(e[3]))
    assert stored["seq"] == 3 and stored["snapshot"] == {"status": "s3"}


def test_streams_are_independent(table) -> None:
    fp = "sha256:" + "0" * 64
    a = Envelope.from_wire(_wire(seq=5))
    b = Envelope.from_wire(_wire(seq=1, entityId="01JC8ZK0000000000000000D02"))
    assert table.apply_stream_snapshot(a, key_fingerprint=fp, now=NOW)
    assert table.apply_stream_snapshot(b, key_fingerprint=fp, now=NOW)  # its own sequence
