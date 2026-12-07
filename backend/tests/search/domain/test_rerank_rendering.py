"""Canonical document rendering for the rerank pass.

What a row PRESENTS decides what the cross-encoder scores, so every property here is about
the text being a faithful account of the row rather than an artefact of the renderer. Two
rows equally relevant but rendered unequally score unequally, and nothing downstream can
tell that the difference came from here.

"""

from __future__ import annotations

import pytest
from domain.field_binding import BindingProjection, BindingSet, FieldBinding, Operation
from domain.profile import ChannelKind, KeywordFieldBinding, SearchChannel
from domain.rerank_rendering import (
    MAX_RENDERED_CHARS,
    RENDERED_FIELD_SEPARATOR,
    RenderingPlan,
    render_row,
    render_rows,
    rendering_plan,
)

SEP = RENDERED_FIELD_SEPARATOR


def _asset(**kw) -> dict:
    return {"document_kind": "asset", "asset_id": "a1", **kw}


def _entity(**kw) -> dict:
    return {"document_kind": "entity", "entity_id": "e1", **kw}


def _segment(**kw) -> dict:
    return {"document_kind": "segment", "asset_id": "a1", "segment_id": "s1", **kw}


def _contributor(label: str, *, start: int | None) -> dict:
    contributor = {"segment_id": f"c-{label}", "label": label, "namespace": "audio.transcript"}
    if start is not None:
        contributor["start_ms"] = start
    return contributor


class TestAnAssetRendersItsTitleThenItsTags:
    def test_title_and_tags(self):
        rendered = render_row(_asset(title="Autumn Concert", tags=["music", "live"]))
        assert rendered == f"Autumn Concert{SEP}music{SEP}live"

    def test_the_title_comes_first(self):
        """Truncation cuts from the end, so the ordering decides what survives a long row. A
        title that survives and a tag list that does not is usable; the reverse is a row
        identified only by its tags."""
        rendered = render_row(_asset(title="Autumn Concert", tags=["music"]))
        assert rendered.startswith("Autumn Concert")

    def test_an_asset_with_no_tags_renders_its_title_alone(self):
        assert render_row(_asset(title="Autumn Concert")) == "Autumn Concert"

    def test_no_separator_is_emitted_for_an_absent_field(self):
        """A rendering full of empty components reads as a document about punctuation."""
        assert render_row(_asset(title="Concert", tags=[])) == "Concert"

    def test_a_description_is_NOT_rendered_even_when_present_on_the_row(self):
        """The rerank design names a description excerpt; `asset` carries no such
        field and no producer writes one. Rendering a path that is not mapped would read
        whatever a tenant happened to put in the metadata residual — untyped, per-tenant, and
        silently empty for everyone else."""
        rendered = render_row(_asset(title="Concert", description="A long prose description"))
        assert "prose" not in rendered


class TestAnEntityRendersItsNameThenItsAliases:
    def test_name_and_aliases(self):
        rendered = render_row(_entity(name="Ada Lovelace", aliases=["Ada Byron"]))
        assert rendered == f"Ada Lovelace{SEP}Ada Byron"

    def test_the_type_id_is_NOT_rendered(self):
        """`entity` carries `entity_type_id` and no type NAME. An opaque token is
        noise to a language model: it cannot match a query term and it dilutes the fields
        that can."""
        rendered = render_row(_entity(name="Ada Lovelace", entity_type_id="et-person"))
        assert "et-person" not in rendered

    def test_external_ids_are_not_rendered(self):
        """Same argument, and the reason they are excluded from the entity spine too: id
        tokens skew a text comparison without ever matching a query."""
        rendered = render_row(_entity(name="Ada", external_id_values=["imdb:nm0000123"]))
        assert "nm0000123" not in rendered


class TestASegmentRendersItsContributorsInTimeOrder:
    def test_contributors_are_concatenated_in_time_order_not_score_order(self):
        """The property that matters most. Concatenated by score the text reads as a shuffled
        transcript, and a cross-encoder over natural language is sensitive to order —
        "the market fell. good news arrived." is not the same sentence reversed."""
        rendered = render_row(
            _segment(
                label="middle",
                contributors=[
                    _contributor("last", start=9000),
                    _contributor("first", start=1000),
                    _contributor("middle", start=5000),
                ],
            )
        )
        assert rendered.index("first") < rendered.index("middle") < rendered.index("last")

    def test_the_namespace_and_asset_title_follow_the_text(self):
        rendered = render_row(
            _segment(
                namespace="audio.transcript",
                asset_title="Autumn Concert",
                contributors=[_contributor("hello", start=0)],
            )
        )
        assert rendered == f"hello{SEP}audio.transcript{SEP}Autumn Concert"

    def test_an_unmerged_segment_renders_its_own_label(self):
        """Most rows. An unmerged segment IS its own single contributor, so there is nothing
        to concatenate and the row's `label` is the text."""
        rendered = render_row(_segment(label="a single line", namespace="audio.transcript"))
        assert rendered == f"a single line{SEP}audio.transcript"

    def test_phrase_text_is_never_rendered(self):
        """The phrase surface carries FORWARD PADDING from the following segments — right for
        retrieval, because it makes a phrase spanning a boundary findable, and wrong here: it
        would present the row as containing text belonging to the row after it, and the model
        would score it for words it does not claim."""
        rendered = render_row(
            _segment(label="mine", phrase_text="mine plus the next segment's words")
        )
        assert "next segment" not in rendered
        assert rendered == "mine"

    def test_a_contributor_with_no_interval_sorts_last(self):
        """Not at zero. Sorting it first would put a timeless fact at the head of a transcript
        it has no place in, and `0` is a real timestamp a real first segment may hold."""
        rendered = render_row(
            _segment(
                contributors=[
                    _contributor("timeless", start=None),
                    _contributor("at-zero", start=0),
                ]
            )
        )
        assert rendered.index("at-zero") < rendered.index("timeless")

    def test_a_contributor_with_no_text_is_skipped_without_leaving_a_separator(self):
        rendered = render_row(
            _segment(
                contributors=[
                    _contributor("spoken", start=0),
                    {"segment_id": "c-x", "start_ms": 1000},
                ]
            )
        )
        assert rendered == "spoken"

    def test_an_unknown_timed_kind_still_renders_as_a_moment(self):
        """Keyed on "not asset and not entity" rather than `== "segment"`, so a second timed
        kind renders the day it exists. Falling through to an empty string would exclude it
        from the rerank — a silent quality regression rather than a failure."""
        rendered = render_row(
            {"document_kind": "utterance", "label": "spoken", "namespace": "audio.transcript"}
        )
        assert rendered == f"spoken{SEP}audio.transcript"


class TestTheRenderingIsBounded:
    def test_a_pathological_row_is_truncated(self):
        """Cross-encoder cost grows with the SQUARE of sequence length, so one row with two
        hundred contributors would dominate the batch and push the stage past its budget —
        degrading the rerank for every other row in the request. Truncation loses tail text;
        a blown budget loses the whole stage."""
        contributors = [_contributor("word " * 20, start=i * 100) for i in range(500)]
        rendered = render_row(_segment(contributors=contributors))
        assert len(rendered) == MAX_RENDERED_CHARS

    def test_the_head_of_a_truncated_rendering_is_the_earliest_text(self):
        """Truncation must not silently reorder: what survives is the start of the moment,
        which is what a human reading a snippet sees."""
        contributors = [_contributor(f"seg{i:04d} " + "x" * 40, start=i * 100) for i in range(200)]
        rendered = render_row(_segment(contributors=contributors))
        assert rendered.startswith("seg0000")


class TestARowWithNoTextIsNotSentToTheModel:
    def test_an_empty_rendering_is_an_empty_string(self):
        assert render_row(_segment()) == ""
        assert render_row(_asset()) == ""

    def test_a_dict_valued_field_renders_as_nothing(self):
        """`str({...})` would put Python repr punctuation into text a language model reads as
        content."""
        assert render_row(_asset(title={"nested": "object"})) == ""

    def test_a_boolean_renders_as_nothing(self):
        """`True` is not a word. Rendering it would put the token "True" into a document."""
        assert render_row(_asset(title=True)) == ""

    def test_render_rows_drops_untextual_rows_and_keeps_their_indices(self):
        """Indices against the INPUT list, so the model's scores map back onto the rows that
        were actually sent. Positional mapping over a filtered list is how a score lands on
        the wrong row — and a rerank that reorders by mismatched scores is worse than none,
        because the result looks deliberately ordered."""
        rows = [_asset(title="first"), _segment(), _asset(title="third")]
        assert render_rows(rows) == [(0, "first"), (2, "third")]

    def test_render_rows_on_an_empty_list_is_an_empty_list(self):
        assert render_rows([]) == []


class TestTheSeparatorIsNotPunctuationTheModelWillReadAsMeaning:
    def test_components_are_joined_by_a_middle_dot(self):
        """A period would assert sentence boundaries that are not in the data — "Concert" is
        not a sentence — and a model attending over punctuation reads the assertion."""
        assert "." not in SEP
        assert SEP.strip() == "·"

    @pytest.mark.parametrize("bad", ["\n", "\t", ""])
    def test_the_separator_is_visible_to_a_tokenizer(self, bad):
        """Whitespace-only separators are invisible in most tokenizers, so two components
        would run together into one word at the seam."""
        assert bad != SEP


# ---------------------------------------------------------------------------
# Custom fields — the profile's own bound free-text fields extend the rendering
# ---------------------------------------------------------------------------


def _binding(field_id: str, physical: str, *, projection: str = "asset") -> FieldBinding:
    return FieldBinding(
        field_id=field_id,
        projection=projection,
        projection_revision=1,
        mapping_type="text",
        operation_fields={Operation.KEYWORD: physical},
    )


def _channel(*keyword_fields, projection: str = "asset", channel_id: str = "assets"):
    return SearchChannel(
        channel_id=channel_id,
        projection=projection,
        kind=ChannelKind.LEXICAL,
        keyword_fields=tuple(keyword_fields),
    )


def _kw(field_id: str, boost: float = 1.0) -> KeywordFieldBinding:
    return KeywordFieldBinding(field_id=field_id, boost=boost)


def _bindings(*bindings: FieldBinding, projection: str = "asset") -> BindingSet:
    return BindingSet.single(
        BindingProjection(
            projection=projection,
            revision=1,
            manifest_hash="h",
            bindings={b.field_id: b for b in bindings},
        )
    )


_KIND_TO_PROJECTION = {"asset": "asset", "segment": "segment"}


class TestABoundCustomFieldIsRendered:
    """A field the retrieval stage searches and the rerank stage cannot read is scored as if
    empty — the row wins the query and then loses the ordering, for no visible reason."""

    def test_a_custom_field_is_appended_after_the_spine(self):
        plan = rendering_plan(
            [_channel(_kw("fld-marketing-region"))],
            _bindings(_binding("fld-marketing-region", "metadata.marketing.region")),
        )
        rendered = render_row(
            _asset(
                title="Autumn Concert",
                tags=["music"],
                metadata={"marketing": {"region": "NIGHTHAWK"}},
            ),
            extra_paths=plan.paths_for("asset"),
        )
        assert rendered == f"Autumn Concert{SEP}music{SEP}NIGHTHAWK"

    def test_a_flat_dotted_key_resolves_too(self):
        """OpenSearch expands dots in a field NAME into object structure, but a producer
        writing the dotted key verbatim into `_source` leaves it flat. Both are live, so
        reading only one form renders nothing for half the fields and reports no error."""
        plan = rendering_plan(
            [_channel(_kw("fld-marketing-region"))],
            _bindings(_binding("fld-marketing-region", "metadata.marketing.region")),
        )
        rendered = render_row(
            _asset(title="Concert", **{"metadata.marketing.region": "NIGHTHAWK"}),
            extra_paths=plan.paths_for("asset"),
        )
        assert rendered == f"Concert{SEP}NIGHTHAWK"

    def test_the_mixed_shape_the_indexer_actually_writes_resolves(self):
        """THE REGRESSION TEST. The shape above and the pure-nested one were both covered and the
        stage still reported `rerankNoRenderableRows` on a live row, because the real document is
        NEITHER: `metadata` is nested, the namespace is ONE FLAT DOTTED KEY inside it, and the leaf
        is nested again. One path crosses three different storage decisions.

        Verified against a live `_source`:
            {"metadata": {"acme.probe1787808311": {"probeCodename": "KESTREL…"}}}
        """
        plan = rendering_plan(
            [_channel(_kw("fld-probe"))],
            _bindings(_binding("fld-probe", "metadata.acme.probe1787808311.probeCodename")),
        )
        rendered = render_row(
            _asset(
                title="",
                tags=[],
                metadata={"acme.probe1787808311": {"probeCodename": "KESTREL1787808311"}},
            ),
            extra_paths=plan.paths_for("asset"),
        )
        assert rendered == "KESTREL1787808311", (
            "the custom field is the row's only renderable text; an empty rendering is what makes "
            "the rerank stage skip the row as unreadable"
        )

    def test_a_row_whose_only_text_is_a_custom_field_is_renderable(self):
        """The property the live probe asserts: an asset with an empty title and no tags renders
        ONLY if the bound custom field is read, so `render_row` returning '' is exactly the
        `rerankNoRenderableRows` skip."""
        plan = rendering_plan(
            [_channel(_kw("fld-probe"))],
            _bindings(_binding("fld-probe", "metadata.ns.code")),
        )
        row = _asset(title="", tags=[], metadata={"ns": {"code": "KESTREL"}})
        assert render_row(row) == "", "spine alone must be empty, or the probe proves nothing"
        assert render_row(row, extra_paths=plan.paths_for("asset")) == "KESTREL"

    @pytest.mark.parametrize(
        "metadata",
        [
            {"a": {"b": {"c": "V"}}},
            {"a.b": {"c": "V"}},
            {"a": {"b.c": "V"}},
            {"a.b.c": "V"},
        ],
    )
    def test_every_mix_of_nested_and_flat_segments_resolves(self, metadata):
        """Four ways to store one path and the renderer must read all of them, because which one
        it is depends on whether OpenSearch or the producer decided that segment."""
        plan = rendering_plan(
            [_channel(_kw("fld-x"))], _bindings(_binding("fld-x", "metadata.a.b.c"))
        )
        rendered = render_row(_asset(metadata=metadata), extra_paths=plan.paths_for("asset"))
        assert rendered == "V"

    def test_the_longest_key_wins_when_both_forms_are_present(self):
        """`a.b` names the flat key unambiguously; a shortest-first walk would silently prefer the
        nested one and report a different value for the same path."""
        plan = rendering_plan(
            [_channel(_kw("fld-x"))], _bindings(_binding("fld-x", "metadata.a.b"))
        )
        rendered = render_row(
            _asset(metadata={"a": {"b": "nested"}, "a.b": "flat"}),
            extra_paths=plan.paths_for("asset"),
        )
        assert rendered == "flat"

    def test_an_unresolvable_path_renders_nothing(self):
        plan = rendering_plan(
            [_channel(_kw("fld-x"))], _bindings(_binding("fld-x", "metadata.a.b.c"))
        )
        rendered = render_row(
            _asset(title="Concert", metadata={"a": {"different": 1}}),
            extra_paths=plan.paths_for("asset"),
        )
        assert rendered == "Concert"

    def test_the_spine_still_comes_first(self):
        """Ordering only decides what survives truncation, and the spine IDENTIFIES the row:
        a rendering that keeps a region and drops the title is a document about a region."""
        plan = rendering_plan(
            [_channel(_kw("fld-region", boost=9.0))],
            _bindings(_binding("fld-region", "region")),
        )
        rendered = render_row(
            _asset(title="Autumn Concert", region="EMEA"),
            extra_paths=plan.paths_for("asset"),
        )
        assert rendered.startswith("Autumn Concert")

    def test_custom_fields_are_ordered_by_descending_boost(self):
        """The author already stated relative significance as a retrieval boost; a separate
        rendering order would be a second opinion on the same question."""
        plan = rendering_plan(
            [_channel(_kw("fld-low", boost=0.5), _kw("fld-high", boost=4.0))],
            _bindings(_binding("fld-low", "low"), _binding("fld-high", "high")),
        )
        assert plan.paths_for("asset") == ("high", "low")

    def test_fields_sharing_a_boost_are_ordered_by_field_id(self):
        """A total order, so two fields sharing a boost render in the same sequence on every
        request rather than in dict order."""
        plan = rendering_plan(
            [_channel(_kw("fld-b"), _kw("fld-a"))],
            _bindings(_binding("fld-a", "a"), _binding("fld-b", "b")),
        )
        assert plan.paths_for("asset") == ("a", "b")

    def test_a_spine_path_is_not_rendered_twice(self):
        """The shipped default binds `title` for keyword search. A duplicated term is a term
        the model reads as emphasis the content does not carry."""
        plan = rendering_plan(
            [_channel(_kw("fld-title"))], _bindings(_binding("fld-title", "title"))
        )
        rendered = render_row(_asset(title="Autumn Concert"), extra_paths=plan.paths_for("asset"))
        assert rendered == "Autumn Concert"

    def test_an_unbound_keyword_field_is_not_rendered(self):
        """An unbound field is not searchable either, so rendering it would present text the
        retrieval stage never matched on."""
        plan = rendering_plan([_channel(_kw("fld-absent"))], _bindings())
        assert plan.paths_for("asset") == ()

    def test_a_vector_channel_contributes_nothing(self):
        """A vector channel has no keyword fields, so there is no author statement about text
        to read."""
        channel = SearchChannel(
            channel_id="semantic",
            projection="asset",
            kind=ChannelKind.VECTOR,
            index_id="idx-1",
        )
        assert rendering_plan([channel], _bindings()).is_empty()

    def test_a_field_bound_in_another_projection_is_not_rendered(self):
        """A path resolved in the wrong projection reads a key that does not exist in these
        documents, and would render nothing while looking configured."""
        plan = rendering_plan(
            [_channel(_kw("fld-mood"), projection="segment", channel_id="segments")],
            _bindings(_binding("fld-mood", "metadata.scenes.mood", projection="asset")),
        )
        assert plan.paths_for("segment") == ()

    def test_two_channels_over_one_projection_merge(self):
        """A profile may declare two channels over one projection with different namespace
        scopes; the plan is their union, not whichever was visited last."""
        plan = rendering_plan(
            [
                _channel(_kw("fld-a"), channel_id="broad"),
                _channel(_kw("fld-b"), channel_id="narrow"),
            ],
            _bindings(_binding("fld-a", "a"), _binding("fld-b", "b")),
        )
        assert plan.paths_for("asset") == ("a", "b")


class TestTheSegmentSpineIsNeverDuplicatedByABoundField:
    def test_label_namespace_and_asset_title_are_spine_paths(self):
        plan = rendering_plan(
            [
                _channel(
                    _kw("fld-label"),
                    _kw("fld-ns"),
                    _kw("fld-at"),
                    projection="segment",
                    channel_id="segments",
                )
            ],
            _bindings(
                _binding("fld-label", "label", projection="segment"),
                _binding("fld-ns", "namespace", projection="segment"),
                _binding("fld-at", "asset_title", projection="segment"),
                projection="segment",
            ),
        )
        rendered = render_row(
            _segment(label="a line", namespace="audio.transcript", asset_title="Concert"),
            extra_paths=plan.paths_for("segment"),
        )
        assert rendered == f"a line{SEP}audio.transcript{SEP}Concert"

    def test_a_custom_segment_field_is_appended(self):
        plan = rendering_plan(
            [_channel(_kw("fld-mood"), projection="segment", channel_id="segments")],
            _bindings(
                _binding("fld-mood", "metadata.scenes.mood", projection="segment"),
                projection="segment",
            ),
        )
        rendered = render_row(
            _segment(label="a line", metadata={"scenes": {"mood": "brooding"}}),
            extra_paths=plan.paths_for("segment"),
        )
        assert rendered == f"a line{SEP}brooding"


class TestRenderRowsAppliesThePlanPerProjection:
    def test_each_row_reads_its_own_projections_paths(self):
        plan = RenderingPlan({"asset": ("region",), "segment": ("mood",)})
        rows = [_asset(title="Concert", region="EMEA"), _segment(label="a line", mood="calm")]
        assert render_rows(rows, plan=plan, projection_for_kind=_KIND_TO_PROJECTION) == [
            (0, f"Concert{SEP}EMEA"),
            (1, f"a line{SEP}calm"),
        ]

    def test_a_plan_without_a_kind_mapping_renders_the_spine_alone(self):
        """A plan applied under the wrong projection reads paths that belong to a different
        index, so the absent mapping is refused rather than guessed."""
        plan = RenderingPlan({"asset": ("region",)})
        rows = [_asset(title="Concert", region="EMEA")]
        assert render_rows(rows, plan=plan) == [(0, "Concert")]

    def test_no_plan_renders_exactly_the_previous_behaviour(self):
        rows = [_asset(title="Concert", region="EMEA")]
        assert render_rows(rows) == [(0, "Concert")]

    def test_a_kind_absent_from_the_plan_renders_the_spine_alone(self):
        plan = RenderingPlan({"segment": ("mood",)})
        rows = [_asset(title="Concert", region="EMEA")]
        assert render_rows(rows, plan=plan, projection_for_kind=_KIND_TO_PROJECTION) == [
            (0, "Concert")
        ]
