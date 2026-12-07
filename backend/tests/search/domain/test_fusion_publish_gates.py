"""Publish gates for the fusion settings.

Every fault here publishes cleanly without a gate, and every one of them produces a
**plausible ordering**. That is what makes them worth blocking rather than degrading:
relevance has no visible ground truth, so an operator cannot look at a result page and
tell that RRF ran instead of the convex combination they selected, or that the weight
they set on ``segments`` is spelled ``segmnets`` and did nothing.

The one that is not merely "untuned" is ``rrfK <= 0``. It does not fail and it does not
no-op — it inverts the ordering, so the worst matches come first and the page still looks
like search results.

Exercised against the SEARCH twin, where both domains' modules are importable in one
process. That is not a shortcut: ``test_search_profile_mirror`` runs the SAME profiles
through both sides in separate interpreters and compares the verdicts, so a gate that
decided differently on the authoring side would fail there rather than go unnoticed
here.
"""

from __future__ import annotations

import pytest
from domain.field_binding import BindingProjection, BindingSet, FieldBinding, Operation
from domain.profile import (
    DEFAULT_FUSION_DEPTH,
    MAX_FUSION_DEPTH,
    ChannelKind,
    Combination,
    FacetBinding,
    FusionSettings,
    FusionStrategy,
    KeywordFieldBinding,
    Normalization,
    ProfileStatus,
    RerankSettings,
    ScopeFilter,
    SearchChannel,
    SearchProfile,
    validate_profile,
)

TITLE = "fld-system-asset-title"
STATUS = "fld-system-asset-status"


def _bindings(*, include_status: bool = True) -> BindingProjection:
    entries = {
        TITLE: FieldBinding(
            field_id=TITLE,
            projection="asset",
            projection_revision=1,
            mapping_type="text",
            operation_fields={Operation.KEYWORD: "title", Operation.FILTER: "title_kw"},
            logical_name="Title",
        )
    }
    if include_status:
        entries[STATUS] = FieldBinding(
            field_id=STATUS,
            projection="asset",
            projection_revision=1,
            mapping_type="keyword",
            operation_fields={Operation.FILTER: "status"},
            logical_name="Status",
        )
    # A BindingSet, because a channel's keyword fields now resolve in ITS OWN projection.
    return BindingSet(
        {
            "asset": BindingProjection(
                projection="asset", revision=1, manifest_hash="h", bindings=entries
            )
        }
    )


def _profile(**kw) -> SearchProfile:
    base: dict = {
        "profile_id": "sp-1",
        "tenant_id": "t-1",
        "name": "Everything",
        "status": ProfileStatus.DRAFT,
        "targets": ("assets",),
        "channels": (
            SearchChannel(
                channel_id="assets",
                projection="asset",
                kind=ChannelKind.LEXICAL,
                keyword_fields=(KeywordFieldBinding(field_id=TITLE, boost=3.0),),
            ),
        ),
    }
    base.update(kw)
    return SearchProfile(**base)


def _verdict(profile: SearchProfile, **kw):
    return validate_profile(profile, bindings=_bindings(**kw))


def _reasons(degradations) -> set[str]:
    return {d.reason for d in degradations}


class TestTheDefaultProfilePublishes:
    def test_defaults_are_publishable(self):
        """A gate that blocks the default configuration is a gate nobody can satisfy."""
        status, degradations = _verdict(_profile())
        assert status is ProfileStatus.PUBLISHED
        assert degradations == ()

    def test_the_default_settings_are_rrf_at_sixty(self):
        settings = FusionSettings()
        assert settings.strategy is FusionStrategy.RRF
        assert settings.rrf_k == 60
        assert settings.depth == DEFAULT_FUSION_DEPTH


class TestRrfKMustBePositive:
    @pytest.mark.parametrize("rrf_k", [0, -1, -60])
    def test_a_non_positive_k_blocks(self, rrf_k):
        """It does not fail and it does not no-op: at rank 1 the denominator is zero or
        negative, which INVERTS the ordering. The page still looks like results."""
        status, degradations = _verdict(_profile(fusion=FusionSettings(rrf_k=rrf_k)))
        assert status is ProfileStatus.BLOCKED
        assert "rrfKNotPositive" in _reasons(degradations)

    def test_the_degradation_is_user_visible(self):
        _status, degradations = _verdict(_profile(fusion=FusionSettings(rrf_k=0)))
        gate = next(d for d in degradations if d.reason == "rrfKNotPositive")
        assert gate.user_visible is True
        assert gate.feature == "fusion"

    def test_k_is_not_gated_when_the_strategy_does_not_read_it(self):
        """Blocking a convex-combination profile over a number no query path consumes
        would refuse a profile for a value that cannot affect it — the same reasoning that
        leaves an unused merge span alone. Switching strategy back to `rrf` goes through
        publish, so a bad k still cannot reach retrieval."""
        _status, degradations = _verdict(
            _profile(fusion=FusionSettings(strategy=FusionStrategy.CONVEX_COMBINATION, rrf_k=0))
        )
        assert "rrfKNotPositive" not in _reasons(degradations)

    def test_one_is_acceptable(self):
        status, _degradations = _verdict(_profile(fusion=FusionSettings(rrf_k=1)))
        assert status is ProfileStatus.PUBLISHED


class TestFusionDepthIsBounded:
    def test_zero_depth_blocks(self):
        """Zero materializes nothing, so every query returns an empty page while the
        profile reports a retrieval bound — indistinguishable from an empty index."""
        status, degradations = _verdict(_profile(fusion=FusionSettings(depth=0)))
        assert status is ProfileStatus.BLOCKED
        assert "fusionDepthNotPositive" in _reasons(degradations)

    def test_a_depth_past_the_ceiling_blocks(self):
        """Under a relevance sort the fused set is MATERIALIZED, so depth bounds what one
        query writes and stores — not just how long it takes."""
        status, degradations = _verdict(_profile(fusion=FusionSettings(depth=MAX_FUSION_DEPTH + 1)))
        assert status is ProfileStatus.BLOCKED
        assert "fusionDepthExceedsCeiling" in _reasons(degradations)

    def test_the_ceiling_itself_is_acceptable(self):
        """An off-by-one here would refuse the largest legal value, and the operator would
        have no way to tell the boundary was misplaced rather than the value wrong."""
        status, _degradations = _verdict(_profile(fusion=FusionSettings(depth=MAX_FUSION_DEPTH)))
        assert status is ProfileStatus.PUBLISHED

    def test_depth_is_gated_under_every_strategy(self):
        """Unlike `rrf_k`, depth bounds the materialized set whichever strategy produced
        it, so there is no strategy under which it goes unread."""
        status, degradations = _verdict(
            _profile(fusion=FusionSettings(strategy=FusionStrategy.CONVEX_COMBINATION, depth=0))
        )
        assert status is ProfileStatus.BLOCKED
        assert "fusionDepthNotPositive" in _reasons(degradations)


class TestChannelWeightsMustNameDeclaredChannels:
    def test_a_weight_on_an_undeclared_channel_blocks(self):
        """Inert, which reads as a tuned value that did nothing: the profile fuses evenly
        while the operator believes one lane dominates, and no other signal exists."""
        status, degradations = _verdict(
            _profile(fusion=FusionSettings(channel_weights={"segmnets": 3.0}))
        )
        assert status is ProfileStatus.BLOCKED
        assert "channelWeightUnknownChannel" in _reasons(degradations)

    def test_it_names_the_channel_not_a_field(self):
        _status, degradations = _verdict(
            _profile(fusion=FusionSettings(channel_weights={"segmnets": 3.0}))
        )
        gate = next(d for d in degradations if d.reason == "channelWeightUnknownChannel")
        assert gate.channel_id == "segmnets"
        assert gate.field_id is None

    def test_a_weight_on_a_declared_channel_publishes(self):
        status, _degradations = _verdict(
            _profile(fusion=FusionSettings(channel_weights={"assets": 2.5}))
        )
        assert status is ProfileStatus.PUBLISHED

    def test_every_unknown_channel_is_reported_not_just_the_first(self):
        """An operator who fixes the one name in the message and republishes should not
        discover a second the same way."""
        _status, degradations = _verdict(
            _profile(fusion=FusionSettings(channel_weights={"a": 1.0, "b": 2.0}))
        )
        named = {d.channel_id for d in degradations if d.reason == "channelWeightUnknownChannel"}
        assert named == {"a", "b"}

    def test_an_absent_weight_means_one_point_zero_not_exclusion(self):
        """Absence must not silently drop a declared lane out of retrieval."""
        assert FusionSettings().weight_for("assets") == 1.0
        assert FusionSettings(channel_weights={"segments": 3.0}).weight_for("assets") == 1.0


class TestAnUnexecutedStrategyIsRefused:
    def test_convex_combination_blocks_until_it_is_wired(self):
        """It is implemented in `fusion.convex_combination` but nothing SELECTS it, so
        publishing it would run RRF while the profile claims otherwise — and both
        orderings look plausible, so the operator cannot detect which ran."""
        status, degradations = _verdict(
            _profile(fusion=FusionSettings(strategy=FusionStrategy.CONVEX_COMBINATION))
        )
        assert status is ProfileStatus.BLOCKED
        assert "fusionStrategyNotExecutable" in _reasons(degradations)

    def test_rrf_is_executable(self):
        status, _degradations = _verdict(
            _profile(fusion=FusionSettings(strategy=FusionStrategy.RRF))
        )
        assert status is ProfileStatus.PUBLISHED

    def test_the_normalization_vocabulary_survives_for_the_convex_path(self):
        """The settings exist so the swap is a profile edit rather than a rewrite; only
        the SELECTION is gated."""
        settings = FusionSettings(normalization=Normalization.L2, combination=Combination.HARMONIC)
        assert settings.as_dict()["normalization"] == "l2"
        assert settings.as_dict()["combination"] == "harmonic"


class TestTheDiversityCapMustBePositive:
    """Zero does not disable the cap — it suppresses every row."""

    @pytest.mark.parametrize("cap", [0, -1])
    def test_a_cap_below_one_blocks(self, cap):
        status, degradations = _verdict(_profile(max_rows_per_asset=cap))
        assert status is ProfileStatus.BLOCKED
        assert "maxRowsPerAssetNotPositive" in _reasons(degradations)

    def test_the_degradation_names_the_diversity_feature(self):
        """Not "fusion": an operator reading the report has to know which control to
        change, and the two are configured in different places."""
        _status, degradations = _verdict(_profile(max_rows_per_asset=0))
        gate = next(d for d in degradations if d.reason == "maxRowsPerAssetNotPositive")
        assert gate.feature == "diversity"
        assert gate.user_visible is True

    def test_one_is_acceptable(self):
        """A cap of one is a legitimate choice — one row per asset is the most diverse
        page possible — so the boundary must not be off by one."""
        status, _degradations = _verdict(_profile(max_rows_per_asset=1))
        assert status is ProfileStatus.PUBLISHED

    def test_the_default_publishes(self):
        status, _degradations = _verdict(_profile())
        assert status is ProfileStatus.PUBLISHED

    def test_there_is_no_upper_bound(self):
        """Unlike `fusion.depth`, a high cap writes nothing extra — it only declines to
        suppress — and it is bounded in effect by `fusion.depth` anyway. Inventing a
        ceiling would refuse a profile for a value that cannot hurt."""
        status, _degradations = _verdict(_profile(max_rows_per_asset=100_000))
        assert status is ProfileStatus.PUBLISHED


class TestScopeFiltersMustBeBound:
    """Every other unbound binding NARROWS what a profile can do;
    an unbound scope filter WIDENS what it returns."""

    def test_an_unbound_scope_filter_blocks(self):
        status, degradations = _verdict(
            _profile(
                scope_filters=(
                    ScopeFilter(filter_id="sf-1", field_id=STATUS, operator="equals", value="a"),
                )
            ),
            include_status=False,
        )
        assert status is ProfileStatus.BLOCKED
        assert "projectionBindingMissing" in _reasons(degradations)

    def test_the_degradation_names_the_scope_filter_feature(self):
        """Not "filter" and not "facet": an operator reading the report needs to know it
        is the profile's own definition that broke, not a control a user could re-pick."""
        _status, degradations = _verdict(
            _profile(
                scope_filters=(
                    ScopeFilter(filter_id="sf-1", field_id=STATUS, operator="equals", value="a"),
                )
            ),
            include_status=False,
        )
        assert any(d.feature == "scopeFilter" for d in degradations)

    def test_a_bound_scope_filter_publishes(self):
        status, _degradations = _verdict(
            _profile(
                scope_filters=(
                    ScopeFilter(filter_id="sf-1", field_id=STATUS, operator="equals", value="a"),
                )
            )
        )
        assert status is ProfileStatus.PUBLISHED

    def test_it_blocks_rather_than_degrades(self):
        """A degraded profile still executes. Executing this one reads wider than the
        operator declared, so it must not be selectable at all."""
        status, _degradations = _verdict(
            _profile(
                scope_filters=(
                    ScopeFilter(filter_id="sf-1", field_id=STATUS, operator="equals", value="a"),
                )
            ),
            include_status=False,
        )
        assert status is not ProfileStatus.PUBLISHED_DEGRADED


class TestTheCapabilityCeilingDoesNotGovernScopeFilters:
    """A scope filter EXPOSES nothing, so there is nothing for the ceiling to refuse.

    Found by review. `_CAPABILITY_FOR_FEATURE` had no `scopeFilter` entry, and
    `_capability_allows` read that absence as "no capability declares this" and returned
    False — so any profile carrying a scope filter was BLOCKED the moment capabilities were
    supplied, with `capabilityNotDeclared` naming a capability that does not exist.

    Every test above passes `capabilities=None`, which is exactly why nothing caught it: the
    ceiling is only consulted when the caller supplies one, and the route always does.
    """

    #: `status` is filterable and nothing else — no facet, no sort, no inline command. The
    #: narrowest capability entry a scope-filter field can have.
    CAPS = {
        STATUS: {
            "keyword_eligible": "none",
            "facet_eligible": False,
            "sortable": False,
            "value_suggest_eligible": False,
            "inline_filter_eligible": False,
        },
        TITLE: {
            "keyword_eligible": "fullText",
            "facet_eligible": False,
            "sortable": False,
            "value_suggest_eligible": False,
            "inline_filter_eligible": False,
        },
    }

    def _scoped(self, **kw):
        return _profile(
            scope_filters=(
                ScopeFilter(filter_id="sf-1", field_id=STATUS, operator="equals", value="a"),
            ),
            **kw,
        )

    def test_a_bound_scope_filter_publishes_even_with_capabilities_supplied(self):
        status, degradations = validate_profile(
            self._scoped(), bindings=_bindings(), capabilities=self.CAPS
        )
        assert status is ProfileStatus.PUBLISHED
        assert "capabilityNotDeclared" not in _reasons(degradations)

    def test_the_field_needs_no_inline_or_facet_eligibility(self):
        """Gating on either would refuse a legitimate configuration: an admin scoping a
        profile to `status = active` is narrowing it, not offering `status` as a control."""
        _status, degradations = validate_profile(
            self._scoped(), bindings=_bindings(), capabilities=self.CAPS
        )
        assert not [d for d in degradations if d.feature == "scopeFilter"]

    def test_an_unbound_scope_filter_still_blocks_with_capabilities_supplied(self):
        """The exemption is from the CEILING, not from coverage. An unbound scope filter
        WIDENS the profile to its whole lane, which is the direction that matters."""
        status, degradations = validate_profile(
            self._scoped(), bindings=_bindings(include_status=False), capabilities=self.CAPS
        )
        assert status is ProfileStatus.BLOCKED
        assert "projectionBindingMissing" in _reasons(degradations)

    def test_the_ceiling_still_governs_every_other_feature(self):
        """Guards the exemption's scope. If it leaked, a profile could elevate any field
        into a facet or a sort the schema never sanctioned."""
        status, degradations = validate_profile(
            _profile(facets=(FacetBinding(field_id=STATUS, required=True),)),
            bindings=_bindings(),
            capabilities=self.CAPS,
        )
        assert status is ProfileStatus.BLOCKED
        assert "capabilityNotDeclared" in _reasons(degradations)


class TestTheRerankGates:
    """Four arms, all BLOCKING, all gated only when the stage is ENABLED.

    Same split as `rrf_k`: a number no query path reads cannot affect retrieval, so refusing
    an edit over it would block a profile for a value that does nothing. Switching the stage
    on goes through publish, so a bad depth still cannot reach a query.
    """

    MODEL = "mdl-rerank-1"

    def _on(self, **kw):
        settings = {"enabled": True, "model_ref": self.MODEL}
        settings.update(kw)
        return _profile(rerank=RerankSettings(**settings))

    def test_the_default_profile_does_not_rerank(self):
        """Shipping it on would put a per-query model call on every tenant that
        never asked for one, before anyone has measured what it costs."""
        status, degradations = _verdict(_profile())
        assert status is ProfileStatus.PUBLISHED
        assert not [d for d in degradations if d.feature == "rerank"]

    def test_enabled_with_a_model_publishes(self):
        assert _verdict(self._on())[0] is ProfileStatus.PUBLISHED

    def test_enabled_with_no_model_blocks(self):
        """A stage switched on with nothing to call would report `requested: true` and
        reorder nothing — indistinguishable in the response from a model that ran and agreed
        with the fused order."""
        status, degradations = _verdict(_profile(rerank=RerankSettings(enabled=True)))
        assert status is ProfileStatus.BLOCKED
        assert "rerankModelNotSet" in _reasons(degradations)

    def test_a_model_without_the_stage_enabled_is_not_a_fault(self):
        """A prepared-but-unused reference is a legitimate half-finished edit. Blocking it
        would make an operator unable to save a model and enable it in two steps."""
        status, _degradations = _verdict(
            _profile(rerank=RerankSettings(enabled=False, model_ref=self.MODEL))
        )
        assert status is ProfileStatus.PUBLISHED

    def test_zero_depth_blocks(self):
        status, degradations = _verdict(self._on(depth=0))
        assert status is ProfileStatus.BLOCKED
        assert "rerankDepthNotPositive" in _reasons(degradations)

    def test_a_depth_deeper_than_the_fused_set_blocks(self):
        """The fused set is the rerank's whole input. The extra depth is not merely inert:
        `rerankedThrough` would report a depth past the end of the ordering, which reads as
        "the top 300 are reranked" when only `fusion.depth` rows were ever ranked."""
        status, degradations = _verdict(
            _profile(
                fusion=FusionSettings(depth=50),
                rerank=RerankSettings(enabled=True, model_ref=self.MODEL, depth=51),
            )
        )
        assert status is ProfileStatus.BLOCKED
        assert "rerankDepthExceedsFusionDepth" in _reasons(degradations)

    def test_a_depth_equal_to_the_fused_depth_publishes(self):
        """The boundary is inclusive: reranking the whole fused set is exactly reranking
        everything that exists."""
        status, _degradations = _verdict(
            _profile(
                fusion=FusionSettings(depth=50),
                rerank=RerankSettings(enabled=True, model_ref=self.MODEL, depth=50),
            )
        )
        assert status is ProfileStatus.PUBLISHED

    def test_zero_timeout_blocks(self):
        """A configuration that guarantees the degradation it exists to avoid: the stage is
        abandoned before its first batch returns, every single time, while the profile
        reports reranking as enabled."""
        status, degradations = _verdict(self._on(timeout_ms=0))
        assert status is ProfileStatus.BLOCKED
        assert "rerankTimeoutNotPositive" in _reasons(degradations)

    def test_a_disabled_stage_is_not_gated_on_its_numbers(self):
        """The `rrf_k` precedent. None of these values is read while the stage is off, and
        refusing the edit would block a profile over something that cannot affect it."""
        status, degradations = _verdict(
            _profile(
                fusion=FusionSettings(depth=50),
                rerank=RerankSettings(enabled=False, depth=9_999, timeout_ms=0),
            )
        )
        assert status is ProfileStatus.PUBLISHED
        assert not [d for d in degradations if d.feature == "rerank"]

    @pytest.mark.parametrize(
        "reason",
        [
            "rerankModelNotSet",
            "rerankDepthNotPositive",
            "rerankDepthExceedsFusionDepth",
            "rerankTimeoutNotPositive",
        ],
    )
    def test_every_arm_names_the_rerank_feature(self, reason):
        """An operator reading the report needs to know WHICH stage refused, and `rerank` is
        the word the profile editor uses."""
        cases = {
            "rerankModelNotSet": _profile(rerank=RerankSettings(enabled=True)),
            "rerankDepthNotPositive": self._on(depth=0),
            "rerankDepthExceedsFusionDepth": _profile(
                fusion=FusionSettings(depth=10),
                rerank=RerankSettings(enabled=True, model_ref=self.MODEL, depth=11),
            ),
            "rerankTimeoutNotPositive": self._on(timeout_ms=0),
        }
        _status, degradations = _verdict(cases[reason])
        named = [d for d in degradations if d.reason == reason]
        assert named and named[0].feature == "rerank"
        assert named[0].user_visible is True


class TestRerankSettingsAnswerWhetherTheyCanRun:
    def test_enabled_with_a_model_is_executable(self):
        assert RerankSettings(enabled=True, model_ref="mdl-1").is_executable is True

    @pytest.mark.parametrize(
        ("enabled", "model_ref"),
        [
            pytest.param(True, None, id="on-without-a-model"),
            pytest.param(False, "mdl-1", id="off-with-a-model"),
            pytest.param(False, None, id="off-without-a-model"),
        ],
    )
    def test_anything_else_is_not(self, enabled, model_ref):
        """Both conditions, because either alone is a state the route must not treat as
        runnable: on-without-a-model has nothing to call, and off-with-a-model is an
        operator's half-finished edit."""
        assert RerankSettings(enabled=enabled, model_ref=model_ref).is_executable is False
