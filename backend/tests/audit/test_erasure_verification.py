"""Erasure verification for tenant deletion (pure domain logic)."""

from __future__ import annotations

from audit.domain.erasure_verification import (
    EXPECTED_ERASURE_DOMAINS,
    verify_erasure,
)


def test_all_domains_acked_is_verified():
    out = verify_erasure("t1", set(EXPECTED_ERASURE_DOMAINS))
    assert out.verified is True
    assert out.missing_domains == ()
    assert set(out.acked_domains) == set(EXPECTED_ERASURE_DOMAINS)


def test_missing_domain_is_not_verified():
    partial = set(EXPECTED_ERASURE_DOMAINS) - {"teams"}
    out = verify_erasure("t1", partial)
    assert out.verified is False
    assert out.missing_domains == ("teams",)


def test_extra_ack_does_not_block_verification():
    acked = set(EXPECTED_ERASURE_DOMAINS) | {"some-future-domain"}
    out = verify_erasure("t1", acked)
    assert out.verified is True
    # acked_domains is intersected with expected — the extra is not reported.
    assert "some-future-domain" not in out.acked_domains


def test_empty_acks_reports_all_missing():
    out = verify_erasure("t1", set())
    assert out.verified is False
    assert set(out.missing_domains) == set(EXPECTED_ERASURE_DOMAINS)
