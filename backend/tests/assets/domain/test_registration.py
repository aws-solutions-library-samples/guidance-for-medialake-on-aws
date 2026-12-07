import pytest
from domain.register_request import RegisterAssetRequest
from domain.registration import Decision, registration_decision
from pydantic import ValidationError

from tests.assets.location_helpers import wire_loc


def test_register_request_camelcase_wire_to_snake_fields():
    req = RegisterAssetRequest.model_validate(
        {
            "source": "connector",
            "storageLocation": wire_loc("s3://b/k.mp4"),
            "classification": {"mediaType": "video", "format": "mp4", "grouping": "standalone"},
            "checksum": {"algorithm": "CRC64NVME", "value": "deadbeef"},
            "connectorId": "conn-1",
        }
    )
    assert req.source == "connector"
    assert req.storage_location.uri == "s3://b/k.mp4"
    assert req.classification.media_type == "video"
    assert req.connector_id == "conn-1"


def test_register_request_requires_storage_location():
    with pytest.raises(ValidationError):
        RegisterAssetRequest.model_validate(
            {
                "source": "connector",
                "classification": {"mediaType": "video", "format": "mp4", "grouping": "standalone"},
            }
        )


def test_register_request_media_type_is_case_normalized():
    req = RegisterAssetRequest.model_validate(
        {
            "source": "connector",
            "storageLocation": wire_loc("s3://b/k.mp4"),
            "classification": {"mediaType": "Video", "format": "mp4", "grouping": "standalone"},
            "checksum": {"algorithm": "CRC64NVME", "value": "deadbeef"},
            "connectorId": "conn-1",
        }
    )
    assert req.classification.media_type == "video"


def test_unknown_uri_is_new_asset():
    d = registration_decision(
        location_hit=None, hash_hits=[], object_tags={}, grouping="standalone"
    )
    assert d.decision == Decision.NEW_ASSET


def test_known_uri_unchanged_is_touched():
    """Same bytes at a known uri: no new version, the last-seen fields move."""
    hit = {"SK": "REP#r1#COMP#c1#LOC#l1", "content_hash": "abc"}
    d = registration_decision(
        location_hit=hit, hash_hits=[], object_tags={}, grouping="standalone", incoming_hash="abc"
    )
    assert d.decision == Decision.TOUCHED


def test_known_uri_changed_is_new_version():
    hit = {"SK": "REP#r1#COMP#c1#LOC#l1", "content_hash": "abc"}
    d = registration_decision(
        location_hit=hit, hash_hits=[], object_tags={}, grouping="standalone", incoming_hash="xyz"
    )
    assert d.decision == Decision.NEW_VERSION


class TestAHashlessLocationMeetsAHash:
    """Rule 4a. A location registered without a hash had nothing to compare against, so
    every later re-ingest was a no_op and an overwritten object kept its old bytes in the
    catalog. Observed live: a 651-byte EDL overwritten with 530 bytes stayed 651 bytes,
    version count 0, after every re-ingest."""

    HASHLESS = {"SK": "REP#r1#COMP#c1#LOC#l1"}

    def test_a_different_size_is_a_new_version(self):
        d = registration_decision(
            location_hit=self.HASHLESS,
            hash_hits=[],
            object_tags={},
            incoming_hash="xyz",
            incoming_size=530,
            prior_size=651,
        )
        assert d.decision == Decision.NEW_VERSION

    def test_the_same_size_attaches_the_hash(self):
        d = registration_decision(
            location_hit=self.HASHLESS,
            hash_hits=[],
            object_tags={},
            incoming_hash="xyz",
            incoming_size=651,
            prior_size=651,
        )
        assert d.decision == Decision.NO_OP
        assert d.context["attach_hash"] is True

    @pytest.mark.parametrize(
        ("incoming_size", "prior_size"), [(None, 651), (651, None), (None, None)]
    )
    def test_an_unknown_size_attaches_rather_than_guessing_a_version(
        self, incoming_size, prior_size
    ):
        """No evidence the bytes changed, so the hash describes the registered bytes —
        attaching never mints a version nothing asked for."""
        d = registration_decision(
            location_hit=self.HASHLESS,
            hash_hits=[],
            object_tags={},
            incoming_hash="xyz",
            incoming_size=incoming_size,
            prior_size=prior_size,
        )
        assert d.decision == Decision.NO_OP
        assert d.context["attach_hash"] is True

    def test_no_incoming_hash_with_a_different_size_is_a_new_version(self):
        """A size change is changed bytes with or without a hash. This used to be a
        no_op, and the checksum compute's re-register found the new version later,
        where nothing publishes ObjectIngested: the version ran no pipelines."""
        d = registration_decision(
            location_hit=self.HASHLESS,
            hash_hits=[],
            object_tags={},
            incoming_hash=None,
            incoming_size=530,
            prior_size=651,
        )
        assert d.decision == Decision.NEW_VERSION
        assert d.context["prior_restorable"] is False

    def test_no_incoming_hash_at_the_same_size_is_a_plain_no_op(self):
        d = registration_decision(
            location_hit=self.HASHLESS,
            hash_hits=[],
            object_tags={},
            incoming_hash=None,
            incoming_size=651,
            prior_size=651,
        )
        assert d.decision == Decision.NO_OP
        assert "attach_hash" not in d.context

    def test_a_stored_hash_never_asks_for_an_attach(self):
        d = registration_decision(
            location_hit={"SK": "REP#r1#COMP#c1#LOC#l1", "content_hash": "abc"},
            hash_hits=[],
            object_tags={},
            incoming_hash="abc",
            incoming_size=530,
            prior_size=651,
        )
        assert d.decision == Decision.TOUCHED
        assert "attach_hash" not in d.context


def test_representation_id_tag_is_reconcile_with_rep_id():
    """medialake-representation-id → RECONCILE with representation_id in context (most specific)."""
    d = registration_decision(
        location_hit=None,
        hash_hits=[],
        object_tags={"medialake-asset-id": "asset-9", "medialake-representation-id": "rep-abc"},
        grouping="standalone",
    )
    assert d.decision == Decision.RECONCILE
    assert d.context["asset_id"] == "asset-9"
    assert d.context["representation_id"] == "rep-abc"
    assert "additive" not in d.context


def test_derived_from_tag_is_derivative_with_target_asset():
    """medialake-derived-from='{assetId}/{repId}' → DERIVATIVE with asset_id extracted from path."""
    d = registration_decision(
        location_hit=None,
        hash_hits=[],
        object_tags={"medialake-derived-from": "a-src/rep-src"},
        grouping="standalone",
    )
    assert d.decision == Decision.DERIVATIVE
    assert d.context["asset_id"] == "a-src"
    assert d.context["derived_from"] == "a-src/rep-src"


def test_derived_from_with_explicit_asset_id_uses_asset_id_tag():
    """When both derived-from and asset-id tags are present → DERIVATIVE (derived-from beats asset-id-alone)."""
    d = registration_decision(
        location_hit=None,
        hash_hits=[],
        object_tags={"medialake-derived-from": "a-src/rep-src", "medialake-asset-id": "a-explicit"},
        grouping="standalone",
    )
    assert d.decision == Decision.DERIVATIVE
    assert d.context["asset_id"] == "a-explicit"  # explicit tag wins over parsed
    assert d.context["derived_from"] == "a-src/rep-src"


def test_asset_id_alone_is_reconcile_additive():
    """medialake-asset-id alone (no rep-id, no derived-from) → RECONCILE with additive=True."""
    d = registration_decision(
        location_hit=None,
        hash_hits=[],
        object_tags={"medialake-asset-id": "asset-9"},
        grouping="standalone",
    )
    assert d.decision == Decision.RECONCILE
    assert d.context["asset_id"] == "asset-9"
    assert d.context.get("additive") is True
    assert "representation_id" not in d.context


def test_grouping_is_advisory_not_a_withhold():
    """Any grouping value still mints its own standalone asset — the groupKey is
    advisory (recorded for later validate-and-merge), never a GROUPING_CANDIDATE withhold."""
    for grouping in (
        "companion",
        "package_member",
        "package_root",
        "sequence_member",
        "stream_manifest",
        "stream_segment",
    ):
        d = registration_decision(
            location_hit=None, hash_hits=[], object_tags={}, grouping=grouping
        )
        assert d.decision == Decision.NEW_ASSET
    # the withhold decision no longer exists
    assert not hasattr(Decision, "GROUPING_CANDIDATE")


# ---------------------------------------------------------------------------
# Deterministic canonical selection + dedup scope
# ---------------------------------------------------------------------------


def _hit(asset_id: str, connector_id: str | None):
    return {
        "PK": f"TENANT#t1#ASSET#{asset_id}",
        "SK": f"REP#rep-{asset_id}#COMP#comp-{asset_id}",
        "connector_id": connector_id,
        "content_hash": "h1",
    }


def test_select_canonical_single_hit():
    from domain.registration import select_canonical

    hit = _hit("a1", "conn-1")
    canonical, scope = select_canonical([hit], "conn-1")
    assert canonical is hit
    assert scope == "same_connector"


def test_select_canonical_prefers_same_connector_over_older_cross():
    from domain.registration import select_canonical

    # Older (lower assetId) cross-connector hit vs a newer same-connector hit.
    older_cross = _hit("a1", "conn-OTHER")
    newer_same = _hit("a9", "conn-1")
    canonical, scope = select_canonical([older_cross, newer_same], "conn-1")
    assert canonical is newer_same  # same-connector wins even though it is newer
    assert scope == "same_connector"


def test_select_canonical_cross_connector_picks_lowest_asset_id():
    from domain.registration import select_canonical

    h_b = _hit("a5", "conn-B")
    h_a = _hit("a2", "conn-A")
    h_c = _hit("a8", "conn-C")
    canonical, scope = select_canonical([h_b, h_a, h_c], "conn-INCOMING")
    assert canonical is h_a  # lowest/oldest assetId
    assert scope == "cross_connector"


def test_select_canonical_is_order_independent():
    from domain.registration import select_canonical

    hits = [_hit("a3", "conn-B"), _hit("a1", "conn-A"), _hit("a2", "conn-A")]
    c1, s1 = select_canonical(list(hits), "conn-A")
    c2, s2 = select_canonical(list(reversed(hits)), "conn-A")
    assert c1["PK"] == c2["PK"] == "TENANT#t1#ASSET#a1"  # same-connector, lowest
    assert s1 == s2 == "same_connector"


def test_select_canonical_none_incoming_connector_is_cross():
    from domain.registration import select_canonical

    hits = [_hit("a2", "conn-A"), _hit("a1", "conn-B")]
    canonical, scope = select_canonical(hits, None)
    assert canonical["PK"] == "TENANT#t1#ASSET#a1"
    assert scope == "cross_connector"


def test_dedup_strategy_never_changes_identity_new_version():
    """AC #3: a known uri with changed bytes resolves NEW_VERSION regardless of a hash hit
    or a dedup strategy — dedupStrategy never influences identity resolution."""
    hit = {"SK": "REP#r1#COMP#c1#LOC#l1", "content_hash": "old"}
    d = registration_decision(
        location_hit=hit,
        hash_hits=[],
        object_tags={},
        grouping="standalone",
        incoming_hash="new",
    )
    assert d.decision == Decision.NEW_VERSION


# ---------------------------------------------------------------------------
# Two-scope dedup strategy resolution + cross-connector merge guardrail
# ---------------------------------------------------------------------------


def test_resolve_dedup_same_connector_passthrough():
    from domain.registration import resolve_dedup_strategy

    for s in ("merge", "link_auto_accept", "link_and_review", "independent_copy", "prevent"):
        assert resolve_dedup_strategy("same_connector", same_connector=s) == s


def test_resolve_dedup_cross_connector_merge_is_downgraded():
    from domain.registration import resolve_dedup_strategy

    # Cross-connector merge is NEVER allowed — always downgraded (defense-in-depth).
    assert resolve_dedup_strategy("cross_connector", cross_connector="merge") == "link_and_review"
    # even if supplied via the legacy single field
    assert resolve_dedup_strategy("cross_connector", single="merge") == "link_and_review"


def test_resolve_dedup_cross_connector_non_merge_passthrough():
    from domain.registration import resolve_dedup_strategy

    for s in ("link_auto_accept", "link_and_review", "independent_copy", "prevent"):
        assert resolve_dedup_strategy("cross_connector", cross_connector=s) == s


def test_resolve_dedup_absent_or_unknown_defaults_to_review():
    from domain.registration import resolve_dedup_strategy

    assert resolve_dedup_strategy("same_connector") == "link_and_review"
    assert resolve_dedup_strategy("cross_connector") == "link_and_review"
    assert resolve_dedup_strategy("same_connector", same_connector="bogus") == "link_and_review"


def test_resolve_dedup_two_scope_precedes_single():
    from domain.registration import resolve_dedup_strategy

    # scope-specific config wins over the legacy single strategy
    assert (
        resolve_dedup_strategy(
            "same_connector", same_connector="independent_copy", single="prevent"
        )
        == "independent_copy"
    )
    # single is the fallback when the scope-specific value is absent
    assert resolve_dedup_strategy("same_connector", single="merge") == "merge"
    # the OTHER scope's config does not leak
    assert (
        resolve_dedup_strategy(
            "cross_connector", same_connector="prevent", single="link_auto_accept"
        )
        == "link_auto_accept"
    )


# ---------------------------------------------------------------------------
# Object-tag claim precedence (AC #2)
# ---------------------------------------------------------------------------


def test_object_tag_precedence_rep_id_beats_derived_from_beats_asset_id():
    """Documented precedence: representation-id (RECONCILE w/ rep) > derived-from (DERIVATIVE)
    > asset-id alone (RECONCILE additive)."""
    # All three tags present -> the most specific (representation-id) wins -> RECONCILE w/ rep.
    d = registration_decision(
        location_hit=None,
        hash_hits=[],
        object_tags={
            "medialake-representation-id": "rep-abc",
            "medialake-derived-from": "a-src/rep-src",
            "medialake-asset-id": "asset-9",
        },
        grouping="standalone",
    )
    assert d.decision == Decision.RECONCILE
    assert d.context["representation_id"] == "rep-abc"

    # derived-from + asset-id (no rep-id) -> DERIVATIVE (derived-from beats asset-id-alone).
    d = registration_decision(
        location_hit=None,
        hash_hits=[],
        object_tags={"medialake-derived-from": "a-src/rep-src", "medialake-asset-id": "asset-9"},
        grouping="standalone",
    )
    assert d.decision == Decision.DERIVATIVE

    # asset-id alone -> RECONCILE additive.
    d = registration_decision(
        location_hit=None,
        hash_hits=[],
        object_tags={"medialake-asset-id": "asset-9"},
        grouping="standalone",
    )
    assert d.decision == Decision.RECONCILE
    assert d.context.get("additive") is True


class TestVersionOfClaim:
    """An explicit ``version_of`` link: a landed object claiming to be the next version.

    The link is passed in as ``{asset_id, representation_id}`` (the ``medialake.version-of``
    annotation or a writer's declared intent); the ``medialake-version-of`` tag
    is no longer read.

    Distinct from ``NEW_VERSION``, which is the same ``storage_uri`` re-ingested with
    changed bytes. Here the bytes are at a NEW uri, so the representation has to be
    pointed at them rather than a known LOCPTR repointed.

    The distinction from ``RECONCILE`` matters just as much: attaching a Location says
    "the same content also lives here", and a version says "this is the content now,
    and here is what it was".
    """

    LINK = {"asset_id": "asset-1", "representation_id": "rep-9"}

    def test_a_version_claim_is_its_own_decision(self):
        d = registration_decision(
            location_hit=None, hash_hits=[], object_tags={}, version_of=self.LINK
        )
        assert d.decision == Decision.VERSION_OF
        assert d.context["asset_id"] == "asset-1"
        assert d.context["representation_id"] == "rep-9"

    def test_it_wins_over_a_representation_id_claim(self):
        # A version claim carries a representation id by nature. If rule 1 saw it
        # first the object would be attached as a second Location and no version
        # would be created: the failure would look like a successful save.
        d = registration_decision(
            location_hit=None,
            hash_hits=[],
            object_tags={"medialake-representation-id": "rep-9"},
            version_of=self.LINK,
        )
        assert d.decision == Decision.VERSION_OF

    def test_it_wins_over_an_asset_id_claim(self):
        d = registration_decision(
            location_hit=None,
            hash_hits=[],
            object_tags={"medialake-asset-id": "asset-1"},
            version_of=self.LINK,
        )
        assert d.decision == Decision.VERSION_OF

    def test_the_version_of_tag_is_not_read(self):
        d = registration_decision(
            location_hit=None,
            hash_hits=[],
            object_tags={"medialake-version-of": "asset-1/rep-9"},
        )
        assert d.decision == Decision.NEW_ASSET

    def test_a_half_formed_claim_leaves_the_representation_absent(self):
        # Absent, not empty. The handler refuses on absence rather than superseding
        # whichever representation a guess landed on.
        d = registration_decision(
            location_hit=None,
            hash_hits=[],
            object_tags={},
            version_of={"asset_id": "asset-1", "representation_id": None},
        )
        assert d.decision == Decision.VERSION_OF
        assert d.context["representation_id"] is None

    def test_a_known_uri_still_takes_the_ordinary_version_path(self):
        # Rule 4 holds the LOCPTR that has to be repointed, so it is the better
        # answer when the uri is already registered to the CLAIMED asset.
        hit = {
            "PK": "TENANT#t1#ASSET#asset-1",
            "SK": "REP#r1#COMP#c1#LOC#l1",
            "content_hash": "abc",
        }
        d = registration_decision(
            location_hit=hit,
            hash_hits=[],
            object_tags={},
            incoming_hash="xyz",
            version_of=self.LINK,
        )
        assert d.decision == Decision.NEW_VERSION

    def test_a_known_uri_of_another_asset_is_linked_into_the_claimed_one(self):
        """The link appeared after registration."""
        hit = {
            "PK": "TENANT#t1#ASSET#standalone",
            "SK": "REP#r1#COMP#c1#LOC#l1",
            "content_hash": "abc",
        }
        d = registration_decision(
            location_hit=hit,
            hash_hits=[],
            object_tags={},
            incoming_hash="abc",
            version_of=self.LINK,
        )
        assert d.decision == Decision.LINK_AS_VERSION
        assert (d.context["asset_id"], d.context["representation_id"]) == ("asset-1", "rep-9")

    def test_no_claim_is_unaffected(self):
        d = registration_decision(location_hit=None, hash_hits=[], object_tags={})
        assert d.decision == Decision.NEW_ASSET


class TestObjectVersionNaming:
    """The provider object version is ``object_version_id`` everywhere."""

    def test_known_object_versions_include_the_current_one(self):
        from domain.registration import known_object_version_ids

        loc = {"object_version_id": "v-2", "known_object_version_ids": ["v-0", "v-1"]}
        assert known_object_version_ids(loc) == {"v-0", "v-1", "v-2"}
        assert known_object_version_ids(None) == set()
        assert known_object_version_ids({"s3_version_id": "legacy"}) == set()

    def test_a_redelivered_object_version_is_a_no_op(self):
        hit = {
            "content_hash": "abc",
            "object_version_id": "v-2",
            "known_object_version_ids": ["v-1"],
        }
        for seen in ("v-1", "v-2"):
            d = registration_decision(
                location_hit=hit,
                hash_hits=[],
                object_tags={},
                incoming_hash="zzz",
                incoming_object_version_id=seen,
            )
            assert d.decision == Decision.NO_OP

    def test_an_older_sequencer_for_an_unseen_version_is_late(self):
        hit = {"content_hash": "abc", "object_version_id": "v-2", "last_sequencer": "00B"}
        d = registration_decision(
            location_hit=hit,
            hash_hits=[],
            object_tags={},
            incoming_hash="zzz",
            incoming_object_version_id="v-1",
            incoming_sequencer="00A",
        )
        assert d.decision == Decision.LATE_VERSION
        assert d.context["location"] is hit

    def test_a_newer_sequencer_with_new_bytes_is_a_restorable_new_version(self):
        hit = {"content_hash": "abc", "object_version_id": "v-2", "last_sequencer": "00B"}
        d = registration_decision(
            location_hit=hit,
            hash_hits=[],
            object_tags={},
            incoming_hash="zzz",
            incoming_object_version_id="v-3",
            incoming_sequencer="00C",
        )
        assert d.decision == Decision.NEW_VERSION
        assert d.context["prior_restorable"] is True

    def test_sequencer_comparison_pads_and_ignores_missing(self):
        from domain.registration import sequencer_is_older

        assert sequencer_is_older("9", "0A") is True
        assert sequencer_is_older("0B", "0A") is False
        assert sequencer_is_older(None, "0A") is False
        assert sequencer_is_older("0A", None) is False

    def test_a_hashless_new_version_waits_for_its_hash_naming_the_prior_object_version(self):
        hit = {"content_hash": "abc", "object_version_id": "v-1"}
        d = registration_decision(
            location_hit=hit,
            hash_hits=[],
            object_tags={},
            incoming_hash=None,
            incoming_object_version_id="v-2",
        )
        assert d.decision == Decision.HASH_PENDING
        assert d.context["prior_object_version_id"] == "v-1"
        assert d.context["prior_hashed"] is True

    def test_registration_decision_has_no_defer_hashless_or_s3_version_inputs(self):
        with pytest.raises(TypeError):
            registration_decision(
                location_hit=None, hash_hits=[], object_tags={}, defer_hashless=True
            )
        with pytest.raises(TypeError):
            registration_decision(
                location_hit=None, hash_hits=[], object_tags={}, incoming_s3_version_id="v"
            )
