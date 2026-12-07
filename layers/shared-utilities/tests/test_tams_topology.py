"""Tests for the TAMS topology resolver against all fixture scenarios."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime

import pytest
from shared_utilities.tams.models import (
    FlowRole,
    ResolvedTopology,
    TopologyError,
    TopologyErrorKind,
    TopologyType,
)
from shared_utilities.tams.topology import resolve_topology
from shared_utilities.tams.topology_fixtures import (
    ambiguous_muxed,
    ambiguous_split_video,
    cycle_in_collection,
    limit_exceeded_flows,
    muxed_single_flow,
    split_canonical,
    split_tagged_video,
    split_with_optional,
    unsupported_audio_only,
    unsupported_video_only,
    waiting_for_media,
)

# Any instant will do; only "this Flow has carried media" is significant.
_A_MEDIA_TIME = datetime(2026, 9, 1, 12, 0, 0, tzinfo=UTC)

# ---------------------------------------------------------------------------
# Happy-path topologies
# ---------------------------------------------------------------------------


class TestMuxedSingleFlow:
    def test_resolves_to_muxed(self):
        sources, flows, _segments = muxed_single_flow()
        result = resolve_topology(sources[0], sources, flows)
        assert isinstance(result, ResolvedTopology)
        assert result.topology_type == TopologyType.MUXED

    def test_has_one_required_flow(self):
        sources, flows, _ = muxed_single_flow()
        result = resolve_topology(sources[0], sources, flows)
        assert isinstance(result, ResolvedTopology)
        assert len(result.required_flows) == 1
        assert result.required_flows[0].has_media is True

    def test_revision_is_deterministic(self):
        sources, flows, _ = muxed_single_flow()
        r1 = resolve_topology(sources[0], sources, flows)
        r2 = resolve_topology(sources[0], sources, flows)
        assert isinstance(r1, ResolvedTopology)
        assert isinstance(r2, ResolvedTopology)
        assert r1.revision == r2.revision

    def test_revision_is_hex_string(self):
        sources, flows, _ = muxed_single_flow()
        result = resolve_topology(sources[0], sources, flows)
        assert isinstance(result, ResolvedTopology)
        assert len(result.revision) == 16
        int(result.revision, 16)  # must be valid hex


class TestCollectionLinkageDoesNotDecideTopology:
    """Content presence decides split versus muxed, never collection linkage.

    The deployed store emits flow_collection and collected_by on BOTH topologies:
    the muxed multi Flow lists descriptive video and audio members that carry no
    media. Treating that linkage as the split signal classifies the live muxed
    ingest as split and then reports it as waiting for media, because none of the
    members has media. That is a stall on the customer's live path.
    """

    def test_muxed_constituents_are_linked_to_the_collector(self):
        """Guard the fixture itself: unlinking these members hides the bug."""
        _sources, flows, _ = muxed_single_flow()
        root = next(flow for flow in flows if flow.segments_updated is not None)
        members = [flow for flow in flows if root.id in flow.collected_by]
        assert len(members) == 2
        assert all(member.segments_updated is None for member in members)

    def test_media_bearing_root_stays_muxed_despite_collection_members(self):
        sources, flows, _ = muxed_single_flow()
        result = resolve_topology(sources[0], sources, flows)
        assert isinstance(result, ResolvedTopology), getattr(result, "message", result)
        assert result.topology_type == TopologyType.MUXED
        # The media-bearing multi Flow is the single required Flow; the two
        # descriptive members never become required video and audio roles.
        assert len(result.required_flows) == 1
        assert result.required_flows[0].has_media is True

    def test_collector_without_media_still_resolves_to_split(self):
        """The inverse case must keep working: a medialess collector IS split."""
        sources, flows, _ = split_canonical()
        result = resolve_topology(sources[0], sources, flows)
        assert isinstance(result, ResolvedTopology), getattr(result, "message", result)
        assert result.topology_type == TopologyType.SPLIT
        assert {flow.role for flow in result.required_flows} == {
            FlowRole.PRIMARY_VIDEO,
            FlowRole.DEFAULT_AUDIO,
        }
        assert all(flow.has_media for flow in result.required_flows)

    def test_a_cycle_between_media_bearing_flows_resolves_as_muxed(self):
        """Pin the boundary this rule creates, so it is deliberate not accidental.

        Cycle detection lives in the split branch, which media-bearing roots no
        longer enter. That is safe rather than a lost guard: nothing walks the
        collection graph of a media-bearing root, so there is no unbounded walk
        to protect against, and muxed selection is deterministic. The cycle
        fixture covers the shape that IS walked — a medialess collector.
        """
        sources, flows, _ = cycle_in_collection()
        cyclic_with_media = tuple(replace(flow, segments_updated=_A_MEDIA_TIME) for flow in flows)

        result = resolve_topology(sources[0], sources, cyclic_with_media)

        assert isinstance(result, ResolvedTopology), getattr(result, "message", result)
        assert result.topology_type == TopologyType.MUXED
        assert len(result.required_flows) == 1


class TestSplitCanonical:
    def test_resolves_to_split(self):
        sources, flows, _ = split_canonical()
        result = resolve_topology(sources[0], sources, flows)
        assert isinstance(result, ResolvedTopology)
        assert result.topology_type == TopologyType.SPLIT

    def test_has_primary_video_and_default_audio(self):
        sources, flows, _ = split_canonical()
        result = resolve_topology(sources[0], sources, flows)
        assert isinstance(result, ResolvedTopology)
        roles = {f.role for f in result.required_flows}
        assert roles == {FlowRole.PRIMARY_VIDEO, FlowRole.DEFAULT_AUDIO}

    def test_collector_flow_has_no_media(self):
        sources, flows, _ = split_canonical()
        result = resolve_topology(sources[0], sources, flows)
        assert isinstance(result, ResolvedTopology)
        collector = result.collector_flow
        assert collector is not None
        assert collector.has_media is False

    def test_required_flows_have_media(self):
        sources, flows, _ = split_canonical()
        result = resolve_topology(sources[0], sources, flows)
        assert isinstance(result, ResolvedTopology)
        for f in result.required_flows:
            assert f.has_media is True

    def test_revision_differs_from_muxed(self):
        s_mux, f_mux, _ = muxed_single_flow()
        s_spl, f_spl, _ = split_canonical()
        r_mux = resolve_topology(s_mux[0], s_mux, f_mux)
        r_spl = resolve_topology(s_spl[0], s_spl, f_spl)
        assert isinstance(r_mux, ResolvedTopology)
        assert isinstance(r_spl, ResolvedTopology)
        assert r_mux.revision != r_spl.revision


class TestSplitWithOptional:
    def test_resolves_to_split(self):
        sources, flows, _ = split_with_optional()
        result = resolve_topology(sources[0], sources, flows)
        assert isinstance(result, ResolvedTopology)
        assert result.topology_type == TopologyType.SPLIT

    def test_optional_flows_present(self):
        sources, flows, _ = split_with_optional()
        result = resolve_topology(sources[0], sources, flows)
        assert isinstance(result, ResolvedTopology)
        optional_roles = {f.role for f in result.optional_flows}
        assert FlowRole.OPTIONAL_IMAGE in optional_roles
        assert FlowRole.OPTIONAL_DATA in optional_roles

    def test_optional_flows_do_not_appear_in_required(self):
        sources, flows, _ = split_with_optional()
        result = resolve_topology(sources[0], sources, flows)
        assert isinstance(result, ResolvedTopology)
        required_ids = {f.flow_id for f in result.required_flows}
        for opt in result.optional_flows:
            assert opt.flow_id not in required_ids

    def test_image_flow_has_media_data_does_not(self):
        sources, flows, _ = split_with_optional()
        result = resolve_topology(sources[0], sources, flows)
        assert isinstance(result, ResolvedTopology)
        by_role = {f.role: f for f in result.optional_flows}
        assert by_role[FlowRole.OPTIONAL_IMAGE].has_media is True
        assert by_role[FlowRole.OPTIONAL_DATA].has_media is False


class TestSplitTaggedVideo:
    def test_tag_resolves_ambiguity(self):
        sources, flows, _ = split_tagged_video()
        result = resolve_topology(sources[0], sources, flows)
        assert isinstance(result, ResolvedTopology)
        assert result.topology_type == TopologyType.SPLIT

    def test_primary_video_is_the_tagged_one(self):
        sources, flows, _ = split_tagged_video()
        result = resolve_topology(sources[0], sources, flows)
        assert isinstance(result, ResolvedTopology)
        pv = [f for f in result.flows if f.role == FlowRole.PRIMARY_VIDEO]
        assert len(pv) == 1
        assert pv[0].tags.get("medialake_primary") == "true"

    def test_untagged_video_is_optional(self):
        sources, flows, _ = split_tagged_video()
        result = resolve_topology(sources[0], sources, flows)
        assert isinstance(result, ResolvedTopology)
        opt_video = [f for f in result.flows if f.role == FlowRole.OPTIONAL_VIDEO]
        assert len(opt_video) == 1
        assert "medialake_primary" not in opt_video[0].tags


# ---------------------------------------------------------------------------
# Error cases
# ---------------------------------------------------------------------------


class TestAmbiguousMuxed:
    def test_two_same_timestamp_flows_selects_lexicographic_smallest(self):
        """Per Q26: initial equal-resolution tie → lexicographically smallest Flow ID."""
        sources, flows, _ = ambiguous_muxed()
        result = resolve_topology(sources[0], sources, flows)
        # With identical timestamps and no tags, the resolver picks the lex-smallest
        # The connector persists this as the sticky selection
        assert isinstance(result, ResolvedTopology)
        assert result.topology_type == TopologyType.MUXED
        assert result.required_flows[0].flow_id == min(
            f.id for f in flows if f.segments_updated is not None
        )

    def test_prefers_configured_resolution_over_a_newer_lower_resolution(self):
        sources, flows, _ = ambiguous_muxed()
        preferred = replace(
            flows[0],
            essence_parameters={"width": 1920, "height": 1080},
        )
        lower = replace(
            flows[1],
            essence_parameters={"width": 1280, "height": 720},
        )

        result = resolve_topology(sources[0], sources, (preferred, lower))

        assert isinstance(result, ResolvedTopology)
        assert result.collector_flow is not None
        assert result.collector_flow.flow_id == preferred.id

    def test_configured_tag_override_selects_a_muxed_flow(self):
        sources, flows, _ = ambiguous_muxed()
        higher_resolution = replace(
            flows[0],
            essence_parameters={"height": 1080},
        )
        selected_by_tag = replace(
            flows[1],
            essence_parameters={"height": 720},
            tags={"choose_this": "yes"},
        )

        result = resolve_topology(
            sources[0],
            sources,
            (higher_resolution, selected_by_tag),
            primary_video_flow_tag={"key": "choose_this", "value": "yes"},
        )

        assert isinstance(result, ResolvedTopology)
        assert result.collector_flow is not None
        assert result.collector_flow.flow_id == selected_by_tag.id


class TestAmbiguousSplitVideo:
    def test_returns_ambiguous_error(self):
        sources, flows, _ = ambiguous_split_video()
        result = resolve_topology(sources[0], sources, flows)
        assert isinstance(result, TopologyError)
        assert result.kind == TopologyErrorKind.AMBIGUOUS

    def test_preferred_video_height_resolves_two_video_flows(self):
        sources, flows, _ = ambiguous_split_video()
        video_1080 = replace(
            flows[1],
            essence_parameters={"width": 1920, "height": 1080},
        )
        video_720 = replace(
            flows[2],
            essence_parameters={"width": 1280, "height": 720},
        )

        result = resolve_topology(
            sources[0],
            sources,
            (flows[0], video_1080, video_720, flows[3]),
            preferred_video_heights=(720, 1080),
        )

        assert isinstance(result, ResolvedTopology)
        primary = next(flow for flow in result.flows if flow.role == FlowRole.PRIMARY_VIDEO)
        assert primary.flow_id == video_720.id

    def test_configured_tag_override_wins_over_resolution_preference(self):
        sources, flows, _ = ambiguous_split_video()
        video_1080 = replace(
            flows[1],
            essence_parameters={"width": 1920, "height": 1080},
        )
        video_720 = replace(
            flows[2],
            essence_parameters={"width": 1280, "height": 720},
            tags={"select_me": "yes"},
        )

        result = resolve_topology(
            sources[0],
            sources,
            (flows[0], video_1080, video_720, flows[3]),
            primary_video_flow_tag={"key": "select_me", "value": "yes"},
        )

        assert isinstance(result, ResolvedTopology)
        primary = next(flow for flow in result.flows if flow.role == FlowRole.PRIMARY_VIDEO)
        assert primary.flow_id == video_720.id


class TestUnsupportedVideoOnly:
    def test_standalone_video_resolves_as_muxed(self):
        """A standalone video Source with media resolves as muxed — UNSUPPORTED
        applies only inside a split collection missing a required essence."""
        sources, flows, _ = unsupported_video_only()
        result = resolve_topology(sources[0], sources, flows)
        assert isinstance(result, ResolvedTopology)
        assert result.topology_type == TopologyType.MUXED


class TestUnsupportedAudioOnly:
    def test_standalone_audio_resolves_as_muxed(self):
        """A standalone audio Source with media resolves as muxed."""
        sources, flows, _ = unsupported_audio_only()
        result = resolve_topology(sources[0], sources, flows)
        assert isinstance(result, ResolvedTopology)
        assert result.topology_type == TopologyType.MUXED


class TestWaitingForMedia:
    def test_returns_waiting_error(self):
        sources, flows, _ = waiting_for_media()
        result = resolve_topology(sources[0], sources, flows)
        assert isinstance(result, TopologyError)
        assert result.kind == TopologyErrorKind.WAITING_FOR_MEDIA


class TestLimitExceededFlows:
    def test_returns_limit_exceeded(self):
        sources, flows, _ = limit_exceeded_flows()
        result = resolve_topology(sources[0], sources, flows)
        assert isinstance(result, TopologyError)
        assert result.kind == TopologyErrorKind.LIMIT_EXCEEDED
        assert result.limit_name == "TOPOLOGY_MAX_FLOWS"

    def test_reports_actual_count(self):
        sources, flows, _ = limit_exceeded_flows()
        result = resolve_topology(sources[0], sources, flows)
        assert isinstance(result, TopologyError)
        assert result.actual_value == 33


class TestCycleInCollection:
    def test_returns_limit_exceeded_cycle(self):
        sources, flows, _ = cycle_in_collection()
        result = resolve_topology(sources[0], sources, flows)
        assert isinstance(result, TopologyError)
        assert result.kind == TopologyErrorKind.LIMIT_EXCEEDED
        assert "cycle" in (result.limit_name or "").lower() or "cycle" in result.message.lower()


# ---------------------------------------------------------------------------
# Revision hash properties
# ---------------------------------------------------------------------------


class TestRevisionProperties:
    def test_same_graph_same_revision(self):
        sources, flows, _ = split_canonical()
        r1 = resolve_topology(sources[0], sources, flows)
        r2 = resolve_topology(sources[0], sources, flows)
        assert isinstance(r1, ResolvedTopology)
        assert isinstance(r2, ResolvedTopology)
        assert r1.revision == r2.revision

    def test_different_graph_different_revision(self):
        s1, f1, _ = muxed_single_flow()
        s2, f2, _ = split_canonical()
        r1 = resolve_topology(s1[0], s1, f1)
        r2 = resolve_topology(s2[0], s2, f2)
        assert isinstance(r1, ResolvedTopology)
        assert isinstance(r2, ResolvedTopology)
        assert r1.revision != r2.revision

    def test_revision_length(self):
        sources, flows, _ = split_with_optional()
        result = resolve_topology(sources[0], sources, flows)
        assert isinstance(result, ResolvedTopology)
        assert len(result.revision) == 16


# ---------------------------------------------------------------------------
# Error diagnostics safety
# ---------------------------------------------------------------------------


class TestErrorSafety:
    """Topology errors must never contain URLs, credentials, or endpoints."""

    @pytest.mark.parametrize(
        "fixture_fn",
        [
            ambiguous_split_video,
            waiting_for_media,
            limit_exceeded_flows,
            cycle_in_collection,
        ],
    )
    def test_error_message_has_no_urls(self, fixture_fn):
        sources, flows, _ = fixture_fn()
        result = resolve_topology(sources[0], sources, flows)
        assert isinstance(result, TopologyError)
        assert "http" not in result.message.lower()
        assert "://" not in result.message
