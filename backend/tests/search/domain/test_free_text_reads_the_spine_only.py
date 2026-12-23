"""Free-text search reads the one spine field, so a loose word is found only through ``copy_to``.

An open block's loose words reach the spine through a text field the mapping copies into it (only
with the loose-blob switch on). The query never lists a ``_loose`` path: a flat object cannot be
searched by word, and listing one would also make the blob look filterable.
"""

from __future__ import annotations

import json

from domain.field_binding import BindingProjection, FieldBinding, Operation
from domain.grammar import parse
from domain.profile import ChannelKind, KeywordFieldBinding, SearchChannel, SearchProfile
from domain.query_builder import SPINE_FIELD_ID, build_query


def _bindings() -> BindingProjection:
    return BindingProjection(
        projection="asset",
        revision=1,
        manifest_hash="h",
        bindings={
            SPINE_FIELD_ID: FieldBinding(
                field_id=SPINE_FIELD_ID,
                projection="asset",
                projection_revision=1,
                mapping_type="text",
                operation_fields={Operation.KEYWORD: "search_text"},
            )
        },
    )


def _profile() -> SearchProfile:
    return SearchProfile(
        profile_id="sp-1",
        tenant_id="t-1",
        name="Assets",
        channels=(
            SearchChannel(
                channel_id="assets",
                projection="asset",
                kind=ChannelKind.LEXICAL,
                keyword_fields=(KeywordFieldBinding(field_id=SPINE_FIELD_ID, boost=1.0),),
            ),
        ),
    )


def test_a_loose_word_is_searched_through_the_spine_and_no_loose_path_is_queried() -> None:
    built = build_query(
        tenant_id="t-1", parsed=parse("melancholy"), profile=_profile(), bindings=_bindings()
    )
    body = json.dumps(built.body)
    assert "melancholy" in body
    assert "search_text" in body
    assert "_loose" not in body
