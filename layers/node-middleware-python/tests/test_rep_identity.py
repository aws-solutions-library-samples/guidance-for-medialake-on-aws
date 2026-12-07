"""Tests for deterministic (asset, role)-addressed representation ids.

The bug these guard against was measured, not theorised: producers minted
``f"rep-{uuid.uuid4().hex[:8]}"`` per run, so one 2-minute asset accumulated 21
``audio_analysis_master`` representations and 15 of each stem — 262 representation rows
and 1.22 GB of byte-identical duplicates out of 1.86 GB — with nothing ever reaching
version 2, because nothing was ever recognised as the same thing twice.
"""

from __future__ import annotations

import pytest
from medialake_node_core.rep_identity import (
    ROLE_AUDIO_ANALYSIS_MASTER,
    ROLE_AUDIO_ASR_DERIVATIVE,
    content_segment,
    role_representation_id,
    stem_role,
)

TENANT = "default"
ASSET = "01a02186262e_3635ec71aea4"


class TestTheIdIsStable:
    def test_the_same_inputs_give_the_same_id(self) -> None:
        # The whole point: a re-run addresses the SAME representation, so the register
        # becomes an update rather than a twenty-first duplicate.
        first = role_representation_id(TENANT, ASSET, ROLE_AUDIO_ANALYSIS_MASTER)
        second = role_representation_id(TENANT, ASSET, ROLE_AUDIO_ANALYSIS_MASTER)

        assert first == second

    def test_it_keeps_the_incumbent_id_shape(self) -> None:
        # `rep-` plus 8 hex, so these are structurally interchangeable with the uuid4 ids
        # already in the table and nothing downstream has to learn a second format.
        rep = role_representation_id(TENANT, ASSET, ROLE_AUDIO_ANALYSIS_MASTER)

        assert rep.startswith("rep-")
        assert len(rep) == len("rep-") + 8
        int(rep.removeprefix("rep-"), 16)


class TestDifferentThingsGetDifferentIds:
    def test_roles_differ(self) -> None:
        master = role_representation_id(TENANT, ASSET, ROLE_AUDIO_ANALYSIS_MASTER)
        asr = role_representation_id(TENANT, ASSET, ROLE_AUDIO_ASR_DERIVATIVE)

        assert master != asr

    def test_assets_differ(self) -> None:
        a = role_representation_id(TENANT, ASSET, ROLE_AUDIO_ANALYSIS_MASTER)
        b = role_representation_id(TENANT, "other-asset", ROLE_AUDIO_ANALYSIS_MASTER)

        assert a != b

    def test_tenants_differ(self) -> None:
        a = role_representation_id(TENANT, ASSET, ROLE_AUDIO_ANALYSIS_MASTER)
        b = role_representation_id("other-tenant", ASSET, ROLE_AUDIO_ANALYSIS_MASTER)

        assert a != b

    def test_field_boundaries_cannot_be_smeared(self) -> None:
        # NUL-separated, not concatenated. Without a separator ("a","bc") and ("ab","c")
        # hash alike, so an asset id ending in a role-like suffix could collide with
        # another asset's role.
        assert role_representation_id("a", "bc", "role") != role_representation_id(
            "ab", "c", "role"
        )
        assert role_representation_id(TENANT, ASSET + "x", "y") != role_representation_id(
            TENANT, ASSET, "xy"
        )


class TestStemRolesCarryTheRegion:
    def test_regions_do_not_collide(self) -> None:
        # A multi-region separation emits one vocal stem PER REGION and they are different
        # audio. Sharing an id would have region 1 overwrite region 0 under a
        # representation describing the first — the real half of the hazard the original
        # uuid4 comment named.
        r0 = role_representation_id(TENANT, ASSET, stem_role("vocals", 0))
        r1 = role_representation_id(TENANT, ASSET, stem_role("vocals", 1))

        assert r0 != r1

    def test_a_missing_region_means_region_zero(self) -> None:
        # Single-region separation is the ordinary case and must be stable across runs.
        assert stem_role("vocals") == stem_role("vocals", 0)

    def test_stems_do_not_collide(self) -> None:
        ids = {
            role_representation_id(TENANT, ASSET, stem_role(name))
            for name in ("vocals", "drums", "bass", "other")
        }

        assert len(ids) == 4

    def test_case_and_whitespace_do_not_change_identity(self) -> None:
        assert stem_role(" Vocals ") == stem_role("vocals")

    def test_a_negative_region_is_refused(self) -> None:
        with pytest.raises(ValueError, match="region_index"):
            stem_role("vocals", -1)


class TestBlankFieldsAreRefused:
    @pytest.mark.parametrize(
        ("tenant", "asset", "role"),
        [("", ASSET, "r"), (TENANT, "", "r"), (TENANT, ASSET, "")],
    )
    def test_a_blank_field_raises(self, tenant: str, asset: str, role: str) -> None:
        # An id derived from a blank field is not identity-addressed — it silently becomes
        # a shared id across everything missing that field, which is worse than a crash.
        with pytest.raises(ValueError, match="non-empty"):
            role_representation_id(tenant, asset, role)


class TestBothImportPathsResolve:
    def test_the_node_facing_alias_works(self) -> None:
        import medialake_node_core.rep_identity as core
        from node_middleware import rep_identity as aliased

        assert aliased is core


class TestContentSegment:
    """The key segment that lets two versions of one representation coexist.

    A hardcoded `/v1/` puts every render of a representation on one object, so the moment
    anything versions, v1's record describes bytes v2 overwrote and a restore hands back the
    wrong content while reporting success.
    """

    def test_the_segment_names_the_algorithm_and_the_digest(self):
        assert content_segment("3f9a2b1c8d4e6f70ff") == "sha256-3f9a2b1c8d4e6f70"

    def test_the_digest_is_truncated_to_a_readable_width(self):
        # 64 bits. Two DIFFERENT renders of one representation would have to collide, and a
        # representation accumulates versions at human speed, so the birthday bound is ~1e-16.
        segment = content_segment("a" * 64)

        assert segment == "sha256-" + "a" * 16

    def test_identical_content_always_yields_the_same_segment(self):
        # This is what makes the producer's write idempotent without reading the catalog.
        assert content_segment("abc123def456789a") == content_segment("abc123def456789a")

    def test_different_content_never_shares_a_segment(self):
        assert content_segment("a" * 64) != content_segment("b" * 64)

    def test_no_hash_keeps_the_incumbent_v1_segment(self):
        # A producer that cannot hash keeps the exact keys it writes today: such a
        # representation cannot be versioned anyway, because without a hash a re-render is
        # indistinguishable from a re-registration.
        assert content_segment(None) == "v1"
        assert content_segment("") == "v1"

    def test_the_algorithm_label_follows_what_was_actually_computed(self):
        # An unlabelled hex run invites the assumption it is a SHA-256 when it might be the
        # CRC64NVME that S3 reports.
        assert content_segment("deadbeef", algorithm="CRC64NVME") == "crc64nvme-deadbeef"

    def test_two_algorithms_over_the_same_value_do_not_share_a_segment(self):
        sha = content_segment("deadbeefdeadbeef", algorithm="sha256")
        crc = content_segment("deadbeefdeadbeef", algorithm="crc64nvme")

        assert sha != crc

    def test_a_blank_algorithm_is_labelled_rather_than_left_bare(self):
        # A segment starting with a hyphen, or a bare digest, would be ambiguous to read and
        # to grep for.
        assert content_segment("abc123", algorithm="") == "hash-abc123"

    def test_the_segment_cannot_be_mistaken_for_a_version_directory(self):
        # Anything that ever grew a `v(\d+)` reader must not match a content segment.
        import re

        assert not re.fullmatch(r"v\d+", content_segment("a" * 64))


class TestTheRegisterOutcomeReachesTheNode:
    """A node has to be able to tell what the Asset Service actually did.

    Identity-addressed producers re-register the same representation every run, so "it
    registered" is no longer the interesting fact. Which of three things happened is:
    created, already current, or superseded because the bytes changed. Without this a node's
    log cannot report what the run changed, and nothing in the pipeline can observe
    versioning at all.
    """

    @staticmethod
    def _accessor(response: dict):
        from unittest.mock import MagicMock

        from medialake_node_core.assets import AssetAccessor

        http = MagicMock()
        # status_code must be a real int: register_representation gates on
        # `200 <= response.status_code < 300` before reading the body, and an
        # auto-MagicMock attribute is not orderable against an int. These tests are
        # about what the body reports (created / version / supersededFrom), so a
        # successful status is their standing precondition.
        http.post.return_value = MagicMock(status_code=200, json=lambda: {"data": response})
        return AssetAccessor(
            content_bucket="content-bucket",
            tenant_id=TENANT,
            http_client=http,
            asset_service_url="https://assets.test",
        )

    def _register(self, response: dict) -> dict:
        return self._accessor(response).register_representation(
            "a-1",
            purposes=["editing_proxy"],
            structure="single_file",
            technical={},
            derived_from=None,
            components=[{"kind": "audio"}],
        )

    def test_a_supersede_is_reported_with_both_versions(self):
        result = self._register(
            {
                "assetId": "a-1",
                "representationId": "rep-1",
                "versionId": "v2",
                "supersededFrom": "v1",
            }
        )

        assert result["version_id"] == "v2"
        assert result["superseded_from"] == "v1"

    def test_a_fresh_registration_reports_no_supersede(self):
        result = self._register(
            {"assetId": "a-1", "representationId": "rep-1", "versionId": "v1", "created": True}
        )

        assert result["superseded_from"] is None
        assert result["created"] is True

    def test_an_unchanged_re_registration_is_not_reported_as_created(self):
        result = self._register(
            {"assetId": "a-1", "representationId": "rep-1", "versionId": "v3", "created": False}
        )

        assert result["created"] is False
        assert result["superseded_from"] is None
        assert result["version_id"] == "v3"

    def test_an_older_service_without_these_fields_still_works(self):
        # The layer and the Asset Service deploy independently, so a node running against a
        # service that predates the outcome fields must not KeyError.
        result = self._register({"assetId": "a-1", "representationId": "rep-1"})

        assert result["version_id"] is None
        assert result["created"] is True
        assert result["superseded_from"] is None
