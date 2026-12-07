"""Unit tests for the tenant face-collection id derivation.

This id is the boundary of a tenant's biometric data, so the tests are mostly about
the two ways that boundary can be broken:

* **Collision** — two tenants deriving the same id share a collection. The external
  stack shipped exactly this (a build-time ``DefaultCollectionId`` mapping, so every
  tenant went into one collection), and the lossy slug reintroduces it unless the hash
  is taken over the RAW tenant id.
* **Namespace escape** — an id that matches ``{prefix}-{env}-transient-*`` falls inside
  the IAM pattern that grants ``IndexFaces`` to pipeline roles. A *tenant*
  collection reachable by that grant defeats the only boundary IAM actually enforces.

The rest is Rekognition's own contract: ``[a-zA-Z0-9_.\\-]+`` at ≤ 255 characters.

"""

from __future__ import annotations

import hashlib

import pytest
from domain.face_collection import (
    MAX_COLLECTION_ID_LENGTH,
    MAX_TENANT_SLUG_LENGTH,
    CollectionIdError,
    build_tenant_collection_id,
    build_transient_collection_id,
    is_tenant_collection_id,
    is_transient_collection_id,
    sanitize_tenant_slug,
    tenant_hash8,
)

PREFIX = "mlake"
ENV = "dev"


def _build(tenant_id: str) -> str:
    return build_tenant_collection_id(PREFIX, ENV, tenant_id)


class TestShape:
    def test_the_id_carries_prefix_env_infix_slug_and_hash(self):
        assert _build("t-abc123") == f"mlake-dev-t-t-abc123-{tenant_hash8('t-abc123')}"

    def test_the_id_is_legal_for_rekognition(self):
        collection_id = _build("Tenant/With Spaces & Symbols!")
        assert all(char.isalnum() or char in "_.-" for char in collection_id)

    def test_the_id_is_stable(self):
        assert _build("t-abc123") == _build("t-abc123")

    def test_the_hash_is_over_the_raw_tenant_id_not_the_slug(self):
        """Hashing the slug would carry the slug's collision forward instead of
        resolving it — which is the whole reason the hash is there."""
        raw = "Tenant A!"
        expected = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:8]
        assert tenant_hash8(raw) == expected
        assert expected != hashlib.sha256(sanitize_tenant_slug(raw).encode("utf-8")).hexdigest()[:8]


class TestCollisionResistance:
    @pytest.mark.parametrize(
        ("first", "second"),
        [
            ("tenant/A", "tenant?A"),
            ("Tenant A", "tenant a"),
            ("acme!", "acme?"),
            ("a" * 40 + "-one", "a" * 40 + "-two"),
        ],
    )
    def test_tenants_that_slug_identically_still_get_distinct_ids(self, first, second):
        """The slug is lossy on purpose (Rekognition's charset is narrow, and the id
        should stay readable). Without the hash these pairs would share a collection,
        which is a cross-tenant biometric pool."""
        assert sanitize_tenant_slug(first) == sanitize_tenant_slug(second)
        assert _build(first) != _build(second)


class TestNamespaceIsolation:
    def test_a_tenant_id_matches_the_tenant_pattern(self):
        assert is_tenant_collection_id(_build("t-abc123"), PREFIX, ENV)

    def test_a_tenant_id_never_matches_the_transient_pattern(self):
        """The `t-` infix requires a `-` after the `t`; `transient` continues with
        `r`. That disjointness is what lets the IAM policy grant IndexFaces on one wildcard and
        SearchFacesByImage on the other."""
        assert not is_transient_collection_id(_build("t-abc123"), PREFIX, ENV)

    def test_a_transient_id_never_matches_the_tenant_pattern(self):
        transient = build_transient_collection_id(PREFIX, ENV, "nr-run-42")
        assert is_transient_collection_id(transient, PREFIX, ENV)
        assert not is_tenant_collection_id(transient, PREFIX, ENV)

    @pytest.mark.parametrize(
        "tenant_id",
        ["ransient-x", "RANSIENT-abc", "ransient-anything-at-all"],
    )
    def test_a_tenant_id_that_would_land_in_the_transient_namespace_is_refused(self, tenant_id):
        """`…-t-ransient-x-hash` matches `…-transient-*`, and that pattern grants
        IndexFaces to every face pipeline. Refused rather than mangled: silently
        rewriting the slug would hide a tenant whose collection is in the wrong
        security namespace."""
        with pytest.raises(CollectionIdError, match="TRANSIENT"):
            _build(tenant_id)

    def test_a_tenant_id_merely_containing_transient_is_fine(self):
        """The check is anchored — only a slug that *starts* `ransient-` can escape.
        A tenant called `transient-media-co` is a legitimate name."""
        collection_id = _build("transient-media-co")
        assert is_tenant_collection_id(collection_id, PREFIX, ENV)
        assert not is_transient_collection_id(collection_id, PREFIX, ENV)


class TestSanitizer:
    def test_lowercases_and_strips_disallowed_characters(self):
        assert sanitize_tenant_slug("Acme Corp/Media!") == "acmecorpmedia"

    def test_keeps_the_characters_rekognition_permits(self):
        assert sanitize_tenant_slug("a_b.c-d") == "a_b.c-d"

    def test_truncates_to_the_slug_limit(self):
        assert len(sanitize_tenant_slug("x" * 200)) == MAX_TENANT_SLUG_LENGTH

    def test_strips_leading_and_trailing_separators(self):
        assert sanitize_tenant_slug("--acme--") == "acme"

    @pytest.mark.parametrize("tenant_id", ["", "   ", "!!!", "///", "@@@ ###"])
    def test_a_tenant_id_with_nothing_usable_is_refused(self, tenant_id):
        """An empty slug would be shared by every such tenant — the collision this
        module exists to prevent, arrived at from the other direction."""
        with pytest.raises(CollectionIdError):
            sanitize_tenant_slug(tenant_id)


class TestDeploymentInputs:
    @pytest.mark.parametrize(
        ("prefix", "env", "match"),
        [
            ("", ENV, "resource_prefix"),
            ("   ", ENV, "resource_prefix"),
            (PREFIX, "", "environment"),
        ],
    )
    def test_missing_deployment_context_is_refused(self, prefix, env, match):
        with pytest.raises(CollectionIdError, match=match):
            build_tenant_collection_id(prefix, env, "t-abc123")

    def test_an_over_long_id_names_the_prefix_as_the_remedy(self):
        """Fails here with an actionable message rather than as a ValidationException
        from CreateCollection at the first face attachment."""
        with pytest.raises(CollectionIdError, match="Shorten the deployment"):
            build_tenant_collection_id("p" * MAX_COLLECTION_ID_LENGTH, ENV, "t-abc")

    def test_an_illegal_prefix_is_refused(self):
        with pytest.raises(CollectionIdError, match="not \\[a-zA-Z0-9_\\.-\\]"):
            build_tenant_collection_id("my prefix", ENV, "t-abc")


class TestTransientIds:
    def test_the_id_carries_the_run(self):
        assert build_transient_collection_id(PREFIX, ENV, "nr-run-42") == (
            "mlake-dev-transient-nr-run-42"
        )

    def test_the_run_is_sanitized(self):
        assert build_transient_collection_id(PREFIX, ENV, "NR/Run 42") == (
            "mlake-dev-transient-nrrun42"
        )

    @pytest.mark.parametrize("run_id", ["", "   ", "///"])
    def test_a_run_id_with_nothing_usable_is_refused(self, run_id):
        """Two concurrent runs sharing a transient collection would cluster into each
        other's vectors, silently merging two assets' people."""
        with pytest.raises(CollectionIdError):
            build_transient_collection_id(PREFIX, ENV, run_id)


# ---------------------------------------------------------------------------
# Custom indexes
# ---------------------------------------------------------------------------

from domain.face_collection import (  # noqa: E402
    DEFAULT_INDEX_SLUG,
    MAX_CUSTOM_FACE_INDEXES,
    MAX_INDEX_SLUG_LENGTH,
    build_custom_collection_id,
    index_slug_of,
    sanitize_index_slug,
)


class TestDefaultIdIsUnchanged:
    def test_the_default_id_is_byte_identical_to_the_pre_feature_derivation(self):
        """Every existing collection and every ``EFACE#`` row's ``collection_id`` was
        derived by this formula. Changing it would orphan all of them."""
        raw = "Tenant/Alpha"
        expected = f"{PREFIX}-{ENV}-t-tenantalpha-" + hashlib.sha256(raw.encode()).hexdigest()[:8]
        assert build_tenant_collection_id(PREFIX, ENV, raw) == expected


class TestSanitizeIndexSlug:
    def test_lowercases_strips_and_truncates(self):
        assert sanitize_index_slug("  News Room!  ") == "newsroom"
        assert len(sanitize_index_slug("a" * 100)) == MAX_INDEX_SLUG_LENGTH

    @pytest.mark.parametrize("bad", ["", "   ", "!!!", "#", "---"])
    def test_refuses_an_empty_result(self, bad):
        with pytest.raises(CollectionIdError):
            sanitize_index_slug(bad)

    @pytest.mark.parametrize("reserved", ["default", "DEFAULT", " default "])
    def test_refuses_the_reserved_slug(self, reserved):
        with pytest.raises(CollectionIdError, match="reserved"):
            sanitize_index_slug(reserved)

    def test_two_raw_slugs_can_sanitize_identically(self):
        """Documented, not prevented here: the create path refuses the second one as a
        conflict, because the slug — unlike the tenant slug — has no hash behind it."""
        assert sanitize_index_slug("News Room") == sanitize_index_slug("news-room".replace("-", ""))


class TestBuildCustomCollectionId:
    def test_appends_after_the_tenant_hash(self):
        custom = build_custom_collection_id(PREFIX, ENV, "tenant-1", "newsroom")
        assert custom == f"{_build('tenant-1')}-newsroom"

    def test_stays_in_the_tenant_namespace_and_out_of_the_transient_one(self):
        custom = build_custom_collection_id(PREFIX, ENV, "tenant-1", "ransient-x")
        assert is_tenant_collection_id(custom, PREFIX, ENV)
        assert not is_transient_collection_id(custom, PREFIX, ENV)

    def test_respects_the_length_ceiling(self):
        # Long enough that the default id fits but the 32-char suffix does not.
        long_prefix = "p" * (MAX_COLLECTION_ID_LENGTH - 40)
        build_tenant_collection_id(long_prefix, ENV, "t1")  # the default still fits
        with pytest.raises(CollectionIdError, match="over"):
            build_custom_collection_id(long_prefix, ENV, "t1", "x" * 32)

    def test_two_tenants_never_share_a_custom_id(self):
        a = build_custom_collection_id(PREFIX, ENV, "tenant/A", "archive")
        b = build_custom_collection_id(PREFIX, ENV, "tenant?A", "archive")
        assert a != b


class TestIndexSlugOf:
    def test_round_trips_default_and_custom(self):
        assert index_slug_of(_build("tenant-1"), PREFIX, ENV, "tenant-1") == DEFAULT_INDEX_SLUG
        custom = build_custom_collection_id(PREFIX, ENV, "tenant-1", "archive")
        assert index_slug_of(custom, PREFIX, ENV, "tenant-1") == "archive"

    def test_refuses_another_tenants_id(self):
        other = _build("tenant-2")
        with pytest.raises(CollectionIdError, match="does not belong"):
            index_slug_of(other, PREFIX, ENV, "tenant-1")

    def test_refuses_a_bare_trailing_dash(self):
        with pytest.raises(CollectionIdError):
            index_slug_of(_build("tenant-1") + "-", PREFIX, ENV, "tenant-1")


def test_the_cap_is_a_small_positive_number():
    """Bounds ``identify``'s fan-out, not storage. If this grows past what one API
    invocation can search in parallel inside the gateway's 29 s, revisit."""
    assert 1 <= MAX_CUSTOM_FACE_INDEXES <= 20
