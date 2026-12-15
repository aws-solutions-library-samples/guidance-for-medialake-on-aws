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


def test_auth_projection_is_an_expected_domain():
    """Auth's authz-projection erasure acks with this name; verification must wait for it."""
    assert "authz-projection" in EXPECTED_ERASURE_DOMAINS
    assert verify_erasure(
        "t1", set(EXPECTED_ERASURE_DOMAINS) - {"authz-projection"}
    ).missing_domains == ("authz-projection",)


def test_every_expected_domain_has_a_producer():
    # ``resources`` sat in the set with nothing acknowledging it, so verification never finished.
    assert "resources" not in EXPECTED_ERASURE_DOMAINS
    assert "tenants" in EXPECTED_ERASURE_DOMAINS


def test_search_saved_matches_is_an_expected_domain():
    """Search's tenant-erasure worker acks with this name; verification must wait for it."""
    assert "search-saved-matches" in EXPECTED_ERASURE_DOMAINS
    assert verify_erasure(
        "t1", set(EXPECTED_ERASURE_DOMAINS) - {"search-saved-matches"}
    ).missing_domains == ("search-saved-matches",)
