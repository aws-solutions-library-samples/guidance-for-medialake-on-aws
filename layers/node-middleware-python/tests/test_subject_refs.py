"""Tests for ``{{subject.*}}`` config references.

The subject is declared once in the manifest's ``consumes`` block, so a template only
references the resolved result. Every unresolvable reference raises — a template that
silently became ``None`` is how a node hands an empty string to ffmpeg and reports
success.
"""

from __future__ import annotations

import pytest
from medialake_node_core.assets import (
    ResolvedComponent,
    ResolvedSubject,
    SubjectAmbiguousError,
)
from medialake_node_core.subject_refs import (
    SubjectRefError,
    collect_subject_refs,
    resolve_subject_refs,
)


def _component(component_id, role, uri, signed=None, kind="video", fmt="mp4"):
    return ResolvedComponent(
        component_id=component_id,
        role=role,
        kind=kind,
        format=fmt,
        uri=uri,
        signed_url=signed,
    )


def _single_file(signed="https://signed/k.mp4"):
    return ResolvedSubject(
        asset_id="a-1",
        representation_id="rep-1",
        purpose="proxy/viewing",
        purpose_requested=["proxy/viewing"],
        structure="single_file",
        primary_component_id="comp-1",
        components=[_component("comp-1", "primary", "s3://b/k.mp4", signed)],
        _signed=True,
    )


def _package():
    return ResolvedSubject(
        asset_id="a-2",
        representation_id="rep-2",
        purpose="master/mezzanine",
        purpose_requested=["master/mezzanine"],
        structure="multi_track_package",
        primary_component_id="comp-m",
        components=[
            _component(
                "comp-m", "manifest", "s3://b/i.m3u8", "https://signed/i", "manifest", "m3u8"
            ),
            _component("comp-v", "video", "s3://b/v.mp4", "https://signed/v"),
            _component(
                "comp-a", "audio.dialogue", "s3://b/d.wav", "https://signed/d", "audio", "wav"
            ),
            _component("comp-b", "audio.music", "s3://b/m.wav", "https://signed/m", "audio", "wav"),
        ],
        _signed=True,
    )


# ---------------------------------------------------------------------------
# Detection
# ---------------------------------------------------------------------------


def test_a_config_without_references_is_returned_unchanged():
    config = {"quality": "high", "nested": {"n": 1}}
    assert resolve_subject_refs(config, None) is config


def test_references_are_detected_at_any_depth():
    assert collect_subject_refs({"a": {"b": ["{{subject.url}}"]}}) is True
    assert collect_subject_refs({"a": {"b": ["nope"]}}) is False


# ---------------------------------------------------------------------------
# Subject-level accessors
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("ref", "expected"),
    [
        ("{{subject.assetId}}", "a-1"),
        ("{{subject.representationId}}", "rep-1"),
        ("{{subject.purpose}}", "proxy/viewing"),
        ("{{subject.structure}}", "single_file"),
        ("{{subject.componentCount}}", 1),
    ],
)
def test_subject_accessors(ref, expected):
    assert resolve_subject_refs({"v": ref}, _single_file())["v"] == expected


def test_a_whole_string_reference_keeps_its_type():
    # componentCount must stay an int: a node doing arithmetic on "1" fails later and
    # somewhere else.
    assert resolve_subject_refs({"n": "{{subject.componentCount}}"}, _package())["n"] == 4


def test_an_embedded_reference_interpolates_as_text():
    out = resolve_subject_refs({"label": "asset {{subject.assetId}} ready"}, _single_file())
    assert out["label"] == "asset a-1 ready"


# ---------------------------------------------------------------------------
# Component accessors fall through to the primary
# ---------------------------------------------------------------------------


def test_url_reads_the_primary_component():
    assert resolve_subject_refs({"u": "{{subject.url}}"}, _single_file())["u"] == (
        "https://signed/k.mp4"
    )


def test_uri_reads_the_primary_component():
    assert resolve_subject_refs({"u": "{{subject.uri}}"}, _single_file())["u"] == "s3://b/k.mp4"


def test_a_package_primary_is_its_manifest():
    # The same template works on a single file and on a package — which is the whole
    # point of having a declared primary.
    assert resolve_subject_refs({"u": "{{subject.uri}}"}, _package())["u"] == "s3://b/i.m3u8"


def test_a_package_with_no_entry_point_refuses_a_primary_reference():
    subject = _package()
    subject.primary_component_id = None
    with pytest.raises(SubjectAmbiguousError):
        resolve_subject_refs({"u": "{{subject.url}}"}, subject)


# ---------------------------------------------------------------------------
# Addressing one component by role
# ---------------------------------------------------------------------------


def test_a_component_can_be_addressed_by_its_exact_role():
    out = resolve_subject_refs({"u": "{{subject.component(role=audio.dialogue).uri}}"}, _package())
    assert out["u"] == "s3://b/d.wav"


def test_a_component_role_reference_can_be_signed():
    out = resolve_subject_refs({"u": "{{subject.component(role=audio.dialogue).url}}"}, _package())
    assert out["u"] == "https://signed/d"


def test_a_bare_slot_matching_exactly_one_component_resolves():
    assert (
        resolve_subject_refs({"u": "{{subject.component(role=video).uri}}"}, _package())["u"]
        == "s3://b/v.mp4"
    )


def test_an_ambiguous_bare_slot_is_refused_and_names_the_candidates():
    # "audio" matches audio.dialogue AND audio.music. Picking one would be a coin flip
    # that reads as a successful run against the wrong track.
    with pytest.raises(SubjectRefError, match="audio.dialogue, audio.music"):
        resolve_subject_refs({"u": "{{subject.component(role=audio).uri}}"}, _package())


def test_an_absent_role_is_refused_and_lists_what_exists():
    with pytest.raises(SubjectRefError, match="available roles"):
        resolve_subject_refs({"u": "{{subject.component(role=subtitle).uri}}"}, _package())


# ---------------------------------------------------------------------------
# Refusals
# ---------------------------------------------------------------------------


def test_an_unknown_accessor_is_refused_and_lists_the_valid_ones():
    with pytest.raises(SubjectRefError, match="unknown subject accessor"):
        resolve_subject_refs({"u": "{{subject.bucket}}"}, _single_file())


def test_referencing_a_subject_on_a_subjectless_run_is_refused():
    # The alternative is handing a node the literal string "{{subject.url}}", which
    # fails deeper, later, and with a message about something else.
    with pytest.raises(SubjectRefError, match="no subject asset"):
        resolve_subject_refs({"u": "{{subject.url}}"}, None)


def test_a_template_cannot_restate_accepts():
    # Two places to declare one requirement is two places to disagree. `accepts` lives
    # in the manifest, which a deploy-time check and an authoring UI can both read; a
    # config string is neither, so this is left unrecognised rather than honoured.
    config = {"u": "{{subject.resolve(accepts=[proxy/viewing]).url}}"}
    assert collect_subject_refs(config) is False


# ---------------------------------------------------------------------------
# Structure preservation
# ---------------------------------------------------------------------------


def test_nested_structures_are_walked_and_the_input_is_not_mutated():
    config = {"a": {"b": ["{{subject.uri}}", 1, None]}, "c": True}
    out = resolve_subject_refs(config, _single_file())
    assert out == {"a": {"b": ["s3://b/k.mp4", 1, None]}, "c": True}
    assert config["a"]["b"][0] == "{{subject.uri}}"


# ---------------------------------------------------------------------------
# Asset-segment subjects
# ---------------------------------------------------------------------------


def _segment_subject(extent=None, versions=None):
    subject = _single_file()
    subject.segment = extent
    subject.pinned_versions = dict(versions or {})
    return subject


_TIME_RANGE = {
    "kind": "time_range",
    "timeRange": {
        "start_time": {"value": 1500, "rate": 1000},
        "duration": {"value": 2500, "rate": 1000},
    },
}


class TestSegmentRefs:
    def test_a_time_range_extent_resolves_the_window_in_ms(self):
        subject = _segment_subject(_TIME_RANGE)
        out = resolve_subject_refs(
            {
                "start": "{{subject.segment.startMs}}",
                "end": "{{subject.segment.endMs}}",
                "dur": "{{subject.segment.durationMs}}",
                "ffmpeg": "-ss {{subject.segment.startMs}}ms -to {{subject.segment.endMs}}ms",
            },
            subject,
        )
        assert out == {"start": 1500, "end": 4000, "dur": 2500, "ffmpeg": "-ss 1500ms -to 4000ms"}

    def test_a_time_point_is_a_zero_length_window(self):
        subject = _segment_subject({"kind": "time_point", "time": {"value": 3, "rate": 2}})
        out = resolve_subject_refs(
            {"s": "{{subject.segment.startMs}}", "d": "{{subject.segment.durationMs}}"}, subject
        )
        assert out == {"s": 1500, "d": 0}

    def test_extent_is_returned_as_declared(self):
        subject = _segment_subject(_TIME_RANGE)
        assert (
            resolve_subject_refs({"x": "{{subject.segment.extent}}"}, subject)["x"] == _TIME_RANGE
        )

    def test_a_whole_asset_subject_refuses_segment_references(self):
        with pytest.raises(SubjectRefError, match="whole asset 'a-1', not a segment"):
            resolve_subject_refs({"s": "{{subject.segment.startMs}}"}, _single_file())

    def test_a_page_range_has_no_time_window(self):
        subject = _segment_subject({"kind": "page_range", "pageStart": 2, "pageEnd": 5})
        with pytest.raises(SubjectRefError, match="needs a time-based extent"):
            resolve_subject_refs({"s": "{{subject.segment.startMs}}"}, subject)
        assert resolve_subject_refs({"e": "{{subject.segment.extent}}"}, subject)["e"] == {
            "kind": "page_range",
            "pageStart": 2,
            "pageEnd": 5,
        }

    def test_an_unknown_segment_accessor_names_the_valid_ones(self):
        with pytest.raises(SubjectRefError, match="startMs"):
            resolve_subject_refs({"s": "{{subject.segment.frames}}"}, _segment_subject(_TIME_RANGE))

    def test_pinned_versions_are_the_start_snapshot(self):
        subject = _segment_subject(_TIME_RANGE, {"transcript": 4, "shots": 2})
        assert resolve_subject_refs({"v": "{{subject.pinnedVersions}}"}, subject)["v"] == {
            "transcript": 4,
            "shots": 2,
        }
        assert resolve_subject_refs({"v": "{{subject.pinnedVersions}}"}, _single_file())["v"] == {}

    def test_collect_sees_a_segment_only_reference(self):
        assert collect_subject_refs({"s": "{{subject.segment.startMs}}"}) is True
