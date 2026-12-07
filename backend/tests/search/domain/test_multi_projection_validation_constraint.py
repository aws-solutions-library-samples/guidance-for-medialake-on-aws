"""Each channel is validated against the projection IT reads.

This file previously characterized the opposite — that `validate_profile` took ONE
`BindingProjection` and therefore condemned every channel except the one whose projection
happened to be loaded. That was a real defect with a silent, asymmetric symptom: a healthy
blended profile was reported `blocked` with `noUsableKeywordField`, while whichever channel
matched the loaded projection looked perfectly fine.

It is now a `BindingSet`, and the two resolution rules differ on purpose:

* **A channel's keyword fields resolve in that channel's projection ONLY.** A clause compiled
  against the wrong index resolves to a physical field the index does not have, so it either
  matches nothing or fails the request outright. Borrowing another projection's binding would
  be worse than reporting the field missing.
* **A profile-level field resolves if ANY projection binds it.** Facets, sorts, suggestions
  and scope filters are dispatched per channel and their results merged, so a facet bound in
  one projection works there and contributes no buckets elsewhere.

The consequence worth stating: **one dead lane degrades, every dead lane blocks.** A profile
that can still answer through one channel must not be taken offline because a second lane
lost its bindings — and the fan-out already reports the dead lane as unavailable.

"""

from __future__ import annotations

from domain.field_binding import BindingProjection, BindingSet, FieldBinding, Operation
from domain.profile import (
    ChannelKind,
    KeywordFieldBinding,
    ProfileStatus,
    SearchChannel,
    SearchProfile,
    executable_view,
    validate_profile,
)

ASSET_TITLE = "fld-system-asset-title"
SEGMENT_LABEL = "fld-system-transcript-label"
TAGS = "fld-system-asset-tags"


def _projection(name: str, fields: dict[str, str], *, operation=Operation.KEYWORD):
    return BindingProjection(
        projection=name,
        revision=1,
        manifest_hash="h",
        bindings={
            field_id: FieldBinding(
                field_id=field_id,
                projection=name,
                projection_revision=1,
                mapping_type="text",
                operation_fields={operation: physical},
                logical_name=field_id,
            )
            for field_id, physical in fields.items()
        },
    )


def _both_projections() -> BindingSet:
    """What the route actually loads: every projection the profile's channels read."""
    return BindingSet(
        {
            "asset": _projection("asset", {ASSET_TITLE: "title"}),
            "segment": _projection("segment", {SEGMENT_LABEL: "label"}),
        }
    )


def _asset_only() -> BindingSet:
    return BindingSet({"asset": _projection("asset", {ASSET_TITLE: "title"})})


def _two_channel_profile(**kw) -> SearchProfile:
    base: dict = {
        "profile_id": "sp-blended",
        "tenant_id": "t-1",
        "name": "Everything",
        "status": ProfileStatus.DRAFT,
        "targets": ("assets", "segments"),
        "channels": (
            SearchChannel(
                channel_id="assets",
                projection="asset",
                kind=ChannelKind.LEXICAL,
                keyword_fields=(KeywordFieldBinding(field_id=ASSET_TITLE, boost=3.0),),
            ),
            SearchChannel(
                channel_id="segments",
                projection="segment",
                kind=ChannelKind.LEXICAL,
                keyword_fields=(KeywordFieldBinding(field_id=SEGMENT_LABEL, boost=2.0),),
            ),
        ),
    }
    base.update(kw)
    return SearchProfile(**base)


class TestABlendedProfilePublishes:
    def test_it_publishes_against_the_full_binding_set(self):
        """The defect this replaced: every field is bound in its own projection and the
        profile was refused anyway."""
        status, degradations = validate_profile(
            _two_channel_profile(), bindings=_both_projections()
        )
        assert status is ProfileStatus.PUBLISHED
        assert degradations == ()

    def test_both_channels_keep_their_fields(self):
        runnable, _degradations = executable_view(_two_channel_profile(), _both_projections())
        assert [b.field_id for b in runnable.channel("assets").keyword_fields] == [ASSET_TITLE]
        assert [b.field_id for b in runnable.channel("segments").keyword_fields] == [SEGMENT_LABEL]


class TestAChannelIsCheckedAgainstItsOwnProjection:
    def test_a_field_bound_only_elsewhere_is_missing_in_this_channel(self):
        """Borrowing another projection's binding would compile a clause against a physical
        field the index does not have."""
        profile = _two_channel_profile(
            channels=(
                SearchChannel(
                    channel_id="assets",
                    projection="asset",
                    kind=ChannelKind.LEXICAL,
                    # Bound in segment-search, not here.
                    keyword_fields=(KeywordFieldBinding(field_id=SEGMENT_LABEL, boost=1.0),),
                ),
            )
        )
        _status, degradations = validate_profile(profile, bindings=_both_projections())
        missing = [d for d in degradations if d.reason == "projectionBindingMissing"]
        assert [d.field_id for d in missing] == [SEGMENT_LABEL]
        assert missing[0].channel_id == "assets"

    def test_the_degradation_names_the_channel_and_its_projection(self):
        profile = _two_channel_profile(
            channels=(
                SearchChannel(
                    channel_id="assets",
                    projection="asset",
                    kind=ChannelKind.LEXICAL,
                    keyword_fields=(KeywordFieldBinding(field_id=SEGMENT_LABEL, boost=1.0),),
                ),
            )
        )
        _status, degradations = validate_profile(profile, bindings=_both_projections())
        detail = next(d.detail for d in degradations if d.reason == "projectionBindingMissing")
        assert "asset" in detail
        assert "assets" in detail

    def test_only_the_affected_channel_is_trimmed(self):
        """The bug's signature was collateral: one channel's missing field emptied the
        others."""
        runnable, _degradations = executable_view(_two_channel_profile(), _asset_only())
        assert [b.field_id for b in runnable.channel("assets").keyword_fields] == [ASSET_TITLE]
        assert runnable.channel("segments").keyword_fields == ()


class TestOneDeadLaneDegradesEveryDeadLaneBlocks:
    def test_one_starved_channel_does_not_block(self):
        """The profile still answers through the other channel, and the fan-out reports the
        dead lane. Blocking would take working search offline for a lane the administrator
        may not have noticed adding."""
        status, degradations = validate_profile(_two_channel_profile(), bindings=_asset_only())
        assert status is ProfileStatus.PUBLISHED_DEGRADED
        starved = [d for d in degradations if d.reason == "noUsableKeywordField"]
        assert [d.channel_id for d in starved] == ["segments"]

    def test_every_starved_channel_blocks(self):
        """Then every query returns nothing, which is indistinguishable from an empty
        index."""
        status, degradations = validate_profile(_two_channel_profile(), bindings=BindingSet({}))
        assert status is ProfileStatus.BLOCKED
        starved = {d.channel_id for d in degradations if d.reason == "noUsableKeywordField"}
        assert starved == {"assets", "segments"}

    def test_the_starvation_report_names_the_channel(self):
        _status, degradations = validate_profile(_two_channel_profile(), bindings=_asset_only())
        starved = next(d for d in degradations if d.reason == "noUsableKeywordField")
        assert starved.channel_id == "segments"
        assert starved.user_visible is True


class TestProfileLevelFieldsResolveInAnyProjection:
    def test_a_facet_bound_in_one_projection_is_enough(self):
        """Facets are dispatched per channel and merged, so a facet bound in one projection
        works there and contributes no buckets elsewhere. Requiring every projection to bind
        it would refuse legitimate controls."""
        from domain.profile import FacetBinding

        bindings = BindingSet(
            {
                "asset": _projection("asset", {ASSET_TITLE: "title"}),
                "segment": _projection("segment", {SEGMENT_LABEL: "label"}),
            }
        )
        bindings.by_projection["asset"].bindings[TAGS] = FieldBinding(
            field_id=TAGS,
            projection="asset",
            projection_revision=1,
            mapping_type="keyword",
            operation_fields={Operation.FACET: "tags_kw"},
        )
        status, degradations = validate_profile(
            _two_channel_profile(facets=(FacetBinding(field_id=TAGS),)), bindings=bindings
        )
        assert status is ProfileStatus.PUBLISHED
        assert degradations == ()

    def test_a_facet_bound_nowhere_is_reported(self):
        from domain.profile import FacetBinding

        _status, degradations = validate_profile(
            _two_channel_profile(facets=(FacetBinding(field_id="fld-nowhere"),)),
            bindings=_both_projections(),
        )
        missing = [d for d in degradations if d.field_id == "fld-nowhere"]
        assert missing
        # Profile-level, so no channel is named — there is no one channel it belongs to.
        assert missing[0].channel_id is None

    def test_the_detail_names_the_projections_that_were_searched(self):
        from domain.profile import FacetBinding

        _status, degradations = validate_profile(
            _two_channel_profile(facets=(FacetBinding(field_id="fld-nowhere"),)),
            bindings=_both_projections(),
        )
        detail = next(d.detail for d in degradations if d.field_id == "fld-nowhere")
        assert "asset" in detail
        assert "segment" in detail


class TestTheClauseBudgetIsPerChannel:
    def test_two_channels_do_not_pool_their_field_counts(self):
        """Each lexical channel compiles its OWN `combined_fields` against its own index, so
        the budget is one channel's `fields x maxTerms`. Counting the flattened total refuses
        profiles that would work."""
        from domain.profile import MAX_CLAUSE_BUDGET, SyntaxPolicy

        # 30 fields per channel, 60 flattened. At maxTerms 20 the flat product (1200) would
        # breach the 1024 budget while each channel's own product (600) is well inside it.
        per_channel = 30
        asset_fields = {f"fld-a-{i}": f"a{i}" for i in range(per_channel)}
        segment_fields = {f"fld-s-{i}": f"s{i}" for i in range(per_channel)}
        bindings = BindingSet(
            {
                "asset": _projection("asset", asset_fields),
                "segment": _projection("segment", segment_fields),
            }
        )
        profile = _two_channel_profile(
            syntax=SyntaxPolicy(max_terms=20),
            channels=(
                SearchChannel(
                    channel_id="assets",
                    projection="asset",
                    kind=ChannelKind.LEXICAL,
                    keyword_fields=tuple(
                        KeywordFieldBinding(field_id=f, boost=1.0) for f in asset_fields
                    ),
                ),
                SearchChannel(
                    channel_id="segments",
                    projection="segment",
                    kind=ChannelKind.LEXICAL,
                    keyword_fields=tuple(
                        KeywordFieldBinding(field_id=f, boost=1.0) for f in segment_fields
                    ),
                ),
            ),
        )
        assert per_channel * 20 < MAX_CLAUSE_BUDGET < per_channel * 2 * 20
        status, degradations = validate_profile(profile, bindings=bindings)
        assert status is ProfileStatus.PUBLISHED, [d.reason for d in degradations]

    def test_one_channel_over_the_budget_is_still_caught(self):
        from domain.profile import SyntaxPolicy

        fields = {f"fld-a-{i}": f"a{i}" for i in range(60)}
        bindings = BindingSet({"asset": _projection("asset", fields)})
        profile = _two_channel_profile(
            syntax=SyntaxPolicy(max_terms=20),
            channels=(
                SearchChannel(
                    channel_id="assets",
                    projection="asset",
                    kind=ChannelKind.LEXICAL,
                    keyword_fields=tuple(
                        KeywordFieldBinding(field_id=f, boost=1.0) for f in fields
                    ),
                ),
            ),
        )
        status, degradations = validate_profile(profile, bindings=bindings)
        assert status is ProfileStatus.BLOCKED
        breach = next(d for d in degradations if d.reason == "clauseBudgetExceeded")
        assert breach.channel_id == "assets"


class TestASingleChannelProfileIsUnaffected:
    def test_it_publishes_against_a_single_entry_set(self):
        single = SearchProfile(
            profile_id="sp-assets",
            tenant_id="t-1",
            name="Assets",
            status=ProfileStatus.DRAFT,
            targets=("assets",),
            channels=(
                SearchChannel(
                    channel_id="assets",
                    projection="asset",
                    kind=ChannelKind.LEXICAL,
                    keyword_fields=(KeywordFieldBinding(field_id=ASSET_TITLE, boost=3.0),),
                ),
            ),
        )
        status, degradations = validate_profile(single, bindings=_asset_only())
        assert status is ProfileStatus.PUBLISHED
        assert degradations == ()

    def test_binding_set_single_is_a_visible_choice(self):
        """Named rather than implicit: the bug this replaced was invisible precisely because
        passing one projection looked like the normal thing to do."""
        projection = _projection("asset", {ASSET_TITLE: "title"})
        assert BindingSet.single(projection).projections() == ("asset",)
