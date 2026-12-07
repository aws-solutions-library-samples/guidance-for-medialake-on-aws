"""The handle contract: kinds, shapes, output fields, compatibility and reasons.

Until now this was only enforced by G15 over the shipped manifests, which proves
the AUTHORED data is consistent but never exercises the rules themselves — the
refusal reasons, the validation that stops a bad handle being authored in the
first place, or the derived ``types`` mirror. A gate over today's manifests also
cannot fail for a rule nothing happens to violate yet.
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from nodes.domain.handles import (
    EXCLUSIVE_KINDS,
    KIND_BLURBS,
    Handle,
    HandleKind,
    OutputField,
    derived_types,
    explain,
    handles_compatible,
    kinds_compatible,
)
from nodes.domain.models import NodeConnection, NodeConnections


class TestKindVocabulary:
    """The vocabulary is closed, and every member is explainable to a user."""

    def test_every_kind_has_a_blurb(self) -> None:
        for kind in HandleKind:
            assert KIND_BLURBS[kind], f"{kind} has no blurb"

    def test_an_unknown_kind_is_refused(self) -> None:
        with pytest.raises(ValidationError):
            Handle(name="x", kinds=["s3_uri"])  # type: ignore[list-item]

    def test_a_handle_must_carry_at_least_one_kind(self) -> None:
        with pytest.raises(ValidationError):
            Handle(name="x", kinds=[])


class TestCompatibility:
    def test_identical_kinds_connect(self) -> None:
        assert kinds_compatible(HandleKind.DATA, HandleKind.DATA)

    def test_media_is_a_supertype_in_both_directions(self) -> None:
        assert kinds_compatible(HandleKind.MEDIA, HandleKind.IMAGE)
        assert kinds_compatible(HandleKind.IMAGE, HandleKind.MEDIA)
        assert not kinds_compatible(HandleKind.IMAGE, HandleKind.AUDIO)

    def test_any_absorbs_every_non_exclusive_kind(self) -> None:
        # The deliberate loosening: replaying all 1,918 shipped edges, treating
        # `any` as absorbing breaks 0 of them while strict matching breaks 109
        # real pipelines. See the module docstring of the migration script.
        for kind in HandleKind:
            if kind in EXCLUSIVE_KINDS or kind is HandleKind.ANY:
                continue
            assert kinds_compatible(HandleKind.ANY, kind)
            assert kinds_compatible(kind, HandleKind.ANY)

    @pytest.mark.parametrize("exclusive", sorted(EXCLUSIVE_KINDS, key=str))
    def test_an_exclusive_kind_connects_only_to_itself(self, exclusive: HandleKind) -> None:
        assert kinds_compatible(exclusive, exclusive)
        assert not kinds_compatible(exclusive, HandleKind.ANY)
        assert not kinds_compatible(HandleKind.ANY, exclusive)

    def test_a_shape_is_compared_only_when_both_sides_declare_one(self) -> None:
        source = Handle(name="o", kinds=[HandleKind.DATA], shape="face_clusters")
        # An unshaped handle means "unspecified", not "no shape" — a documented
        # loosening, without which 109 shipped edges break.
        assert handles_compatible(source, Handle(name="i", kinds=[HandleKind.DATA]))
        assert handles_compatible(
            source, Handle(name="i", kinds=[HandleKind.DATA], shape="face_clusters")
        )
        assert not handles_compatible(
            source, Handle(name="i", kinds=[HandleKind.DATA], shape="face_tracks")
        )

    def test_a_multi_kind_port_connects_when_any_pair_connects(self) -> None:
        # "the source audio, or a video to take the audio from"
        target = Handle(name="source", kinds=[HandleKind.AUDIO, HandleKind.VIDEO])
        assert handles_compatible(Handle(name="o", kinds=[HandleKind.VIDEO]), target)
        assert not handles_compatible(Handle(name="o", kinds=[HandleKind.TEXT]), target)


class TestRefusalReasons:
    """A refusal has to say WHY — the message is the feature."""

    def test_a_kind_mismatch_names_both_sides(self) -> None:
        rejection = explain(
            Handle(name="transcript", kinds=[HandleKind.TEXT], label="Transcript"),
            Handle(name="source", kinds=[HandleKind.AUDIO], label="Source Audio"),
        )
        assert rejection is not None
        assert "audio" in rejection.message
        assert "text" in rejection.message

    def test_an_exclusive_kind_says_so(self) -> None:
        rejection = explain(
            Handle(name="t", kinds=[HandleKind.TRIGGER], label="Trigger"),
            Handle(name="i", kinds=[HandleKind.DATA], label="Input"),
        )
        assert rejection is not None
        assert "trigger" in rejection.message

    def test_a_shape_mismatch_is_distinguished_from_a_kind_mismatch(self) -> None:
        kind_rejection = explain(
            Handle(name="o", kinds=[HandleKind.TEXT]), Handle(name="i", kinds=[HandleKind.AUDIO])
        )
        shape_rejection = explain(
            Handle(name="o", kinds=[HandleKind.DATA], shape="face_tracks"),
            Handle(name="i", kinds=[HandleKind.DATA], shape="face_clusters"),
        )
        assert kind_rejection is not None and shape_rejection is not None
        assert kind_rejection.code != shape_rejection.code
        assert "face_clusters" in shape_rejection.message

    def test_an_allowed_connection_has_no_reason(self) -> None:
        assert (
            explain(
                Handle(name="o", kinds=[HandleKind.IMAGE]),
                Handle(name="i", kinds=[HandleKind.MEDIA]),
            )
            is None
        )


class TestOutputFields:
    def test_a_path_may_not_repeat_the_output_prefix(self) -> None:
        with pytest.raises(ValidationError):
            OutputField(path="output.asset_id", type="string", description="d")

    def test_a_path_may_not_contain_spaces(self) -> None:
        with pytest.raises(ValidationError):
            OutputField(path="asset id", type="string", description="d")

    def test_duplicate_paths_are_refused(self) -> None:
        field = {"path": "asset_id", "type": "string", "description": "d"}
        with pytest.raises(ValidationError):
            Handle(name="o", kinds=[HandleKind.DATA], output_schema=[field, field])

    @pytest.mark.parametrize("kind", [HandleKind.TRIGGER, HandleKind.ERROR])
    def test_a_trigger_or_error_handle_declares_no_fields(self, kind: HandleKind) -> None:
        # A failure path and a run signal carry no payload to reference.
        with pytest.raises(ValidationError):
            Handle(
                name="o",
                kinds=[kind],
                output_schema=[{"path": "x", "type": "string", "description": "d"}],
            )


class TestTheLabelDefault:
    def test_a_label_defaults_to_the_name(self) -> None:
        assert Handle(name="normalized", kinds=[HandleKind.AUDIO]).label == "normalized"

    def test_an_authored_label_wins(self) -> None:
        handle = Handle(name="normalized", kinds=[HandleKind.AUDIO], label="Normalized")
        assert handle.label == "Normalized"


class TestTheDerivedTypesMirror:
    """``types`` is derived, and it has to SURVIVE serialization.

    It was a plain property plus a ``model_dump`` override, which pydantic never
    calls for a NESTED model — so every handle reaching the catalog row or the API
    (all of them, inside ``NodeConnections``) silently lost the mirror that 62
    backend modules and 1,919 shipped edge ``dataType`` values read.
    """

    def test_the_mirror_is_kinds_then_shape(self) -> None:
        handle = NodeConnection(name="o", kinds=[HandleKind.DATA], shape="face_clusters")
        assert derived_types(handle) == ["data", "face_clusters"]
        # Element 0 is what an edge's dataType and the canvas colour read.
        assert handle.types[0] == "data"

    def test_a_directly_dumped_handle_carries_it(self) -> None:
        handle = NodeConnection(name="normalized", kinds=[HandleKind.AUDIO])
        assert handle.model_dump()["types"] == ["audio"]

    def test_a_NESTED_handle_carries_it_too(self) -> None:
        conns = NodeConnections(
            outputs=[NodeConnection(name="normalized", kinds=[HandleKind.AUDIO])]
        )
        assert conns.model_dump()["outputs"][0]["types"] == ["audio"]
        assert conns.model_dump(mode="json")["outputs"][0]["types"] == ["audio"]

    def test_the_model_can_parse_what_it_emits(self) -> None:
        """The round trip the deploy worker depends on.

        ``types`` is serialized, so a stored row contains it. With ``extra`` still
        forbidden and no before-validator, re-validating that row raised — and
        ``_parse_connections`` in the deploy worker catches everything and returns
        ``None``, which would have silently skipped connection validation for every
        node in every pipeline deploy.
        """
        conns = NodeConnections(
            inputs=[NodeConnection(name="source", kinds=[HandleKind.AUDIO])],
            outputs=[NodeConnection(name="o", kinds=[HandleKind.DATA], shape="face_clusters")],
        )
        row = conns.model_dump()
        assert row["outputs"][0]["types"] == ["data", "face_clusters"]

        reparsed = NodeConnections.model_validate(row)
        assert reparsed == conns
        assert reparsed.model_dump() == row

    def test_an_incoming_mirror_never_overrides_the_derivation(self) -> None:
        handle = NodeConnection.model_validate(
            {"name": "o", "kinds": ["audio"], "types": ["video"]}
        )
        assert handle.types == ["audio"]
