from __future__ import annotations

from datetime import UTC, datetime

import pytest
from box_errors import InvalidBoxLink
from box_signature import compute_signature, verify_webhook_signature
from box_urls import is_web_link, parse_folder_link


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("https://app.box.com/folder/123456", "123456"),
        ("https://app.box.com/folder/123456/", "123456"),
        ("https://app.box.com/folder/123456?s=abc", "123456"),
        ("https://example.app.box.com/folder/42", "42"),
        ("https://example.box.com/folders/42", "42"),
        ("app.box.com/folder/77", "77"),
        ("  987  ", "987"),
        ("0", "0"),
        ("000", "0"),
        ("https://app.box.com/folder/0", "0"),
    ],
)
def test_parse_folder_link(text, expected):
    assert parse_folder_link(text) == expected


@pytest.mark.parametrize(
    "text",
    [
        "",
        "https://app.box.com/file/123",
        "https://app.box.com/s/abcdef",
        "https://evil.example.com/folder/123",
        "https://box.com.evil.example/folder/123",
        "https://user@app.box.com/folder/123",
        "not a link",
    ],
)
def test_parse_folder_link_refuses(text):
    with pytest.raises(InvalidBoxLink):
        parse_folder_link(text)


def test_is_web_link():
    assert is_web_link({"type": "web_link"})
    assert not is_web_link({"type": "file"})


# Pinned vectors. Computed independently with
#   printf '%s%s' "$BODY" "$TS" | openssl dgst -sha256 -hmac "$KEY" -binary | base64
BODY = b'{"type":"webhook_event","id":"evt-1","trigger":"FILE.UPLOADED"}'
TS = "2026-01-15T10:00:00-07:00"
PRIMARY_KEY = "example-primary-key"
SECONDARY_KEY = "example-secondary-key"
PRIMARY_SIG = "bpaqtXdciG+xn5+LXQhWUG/AlZG0CywlgrFXp6pepk8="
SECONDARY_SIG = "PkHzux2G73ptYaHaEttiuTYMpVIgENtL/ng85lwhcp0="
NOW = datetime(2026, 1, 15, 17, 5, 0, tzinfo=UTC)  # five minutes after TS


def _headers(**over):
    h = {
        "BOX-DELIVERY-TIMESTAMP": TS,
        "BOX-SIGNATURE-PRIMARY": PRIMARY_SIG,
        "BOX-SIGNATURE-SECONDARY": SECONDARY_SIG,
        "BOX-SIGNATURE-VERSION": "1",
        "BOX-SIGNATURE-ALGORITHM": "HmacSHA256",
    }
    h.update(over)
    return h


def test_vectors_match_compute():
    assert compute_signature(PRIMARY_KEY, BODY, TS) == PRIMARY_SIG
    assert compute_signature(SECONDARY_KEY, BODY, TS) == SECONDARY_SIG


def test_valid_primary_and_secondary():
    assert verify_webhook_signature(BODY, _headers(), PRIMARY_KEY, SECONDARY_KEY, now=NOW)
    # only the secondary header verifies (primary key rotated away)
    h = _headers(**{"BOX-SIGNATURE-PRIMARY": "AAAA"})
    assert verify_webhook_signature(BODY, h, "other", SECONDARY_KEY, now=NOW)
    # primary alone
    assert verify_webhook_signature(BODY, _headers(), PRIMARY_KEY, None, now=NOW)


def test_header_names_are_case_insensitive():
    h = {k.lower(): v for k, v in _headers().items()}
    assert verify_webhook_signature(BODY, h, PRIMARY_KEY, now=NOW)


def test_tampered_body_timestamp_or_key_fails():
    assert not verify_webhook_signature(
        BODY + b" ", _headers(), PRIMARY_KEY, SECONDARY_KEY, now=NOW
    )
    h = _headers(**{"BOX-DELIVERY-TIMESTAMP": "2026-01-15T10:00:01-07:00"})
    assert not verify_webhook_signature(BODY, h, PRIMARY_KEY, SECONDARY_KEY, now=NOW)
    assert not verify_webhook_signature(BODY, _headers(), "wrong", "wrong", now=NOW)


def test_signature_does_not_cross_keys():
    # the primary signature must not verify under the secondary key
    h = _headers(**{"BOX-SIGNATURE-SECONDARY": PRIMARY_SIG, "BOX-SIGNATURE-PRIMARY": "AAAA"})
    assert not verify_webhook_signature(BODY, h, "wrong", SECONDARY_KEY, now=NOW)


def test_timestamp_age_limit():
    assert verify_webhook_signature(
        BODY, _headers(), PRIMARY_KEY, now=datetime(2026, 1, 15, 17, 10, 0, tzinfo=UTC)
    )  # exactly 10 minutes
    assert not verify_webhook_signature(
        BODY, _headers(), PRIMARY_KEY, now=datetime(2026, 1, 15, 17, 10, 1, tzinfo=UTC)
    )
    assert not verify_webhook_signature(
        BODY, _headers(), PRIMARY_KEY, now=datetime(2026, 1, 15, 16, 49, 0, tzinfo=UTC)
    )  # too far in the future


@pytest.mark.parametrize(
    "header",
    [
        "BOX-DELIVERY-TIMESTAMP",
        "BOX-SIGNATURE-VERSION",
        "BOX-SIGNATURE-ALGORITHM",
    ],
)
def test_missing_headers_fail(header):
    h = _headers()
    del h[header]
    assert not verify_webhook_signature(BODY, h, PRIMARY_KEY, SECONDARY_KEY, now=NOW)


def test_bad_version_algorithm_timestamp_and_no_keys_fail():
    assert not verify_webhook_signature(
        BODY, _headers(**{"BOX-SIGNATURE-VERSION": "2"}), PRIMARY_KEY, now=NOW
    )
    assert not verify_webhook_signature(
        BODY, _headers(**{"BOX-SIGNATURE-ALGORITHM": "HmacSHA1"}), PRIMARY_KEY, now=NOW
    )
    assert not verify_webhook_signature(
        BODY, _headers(**{"BOX-DELIVERY-TIMESTAMP": "yesterday"}), PRIMARY_KEY, now=NOW
    )
    assert not verify_webhook_signature(BODY, _headers(), None, None, now=NOW)
    assert not verify_webhook_signature(BODY, _headers(), "", "", now=NOW)
