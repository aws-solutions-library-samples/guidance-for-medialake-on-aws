"""Property-based test: API responses use uniform camelCase business keys + preserved envelope.

**API response contract preservation**

For any Pydantic ``BaseResponse`` model (at any nesting depth), calling the
end-to-end ``json_response`` / ``paginated_response`` code paths in
``shared_utilities.api_helpers`` MUST:

1. Emit every **business field key** in camelCase — no underscores on any
   dict key produced from a model field.
2. Preserve the **HTTP response envelope keys** exactly, without snake_case
   renaming: ``data``, ``meta``, ``meta.timestamp``, ``meta.requestId``
   (optional), ``meta.correlationId`` (optional), ``pagination.nextCursor``,
   ``pagination.hasMore``, ``pagination.pageSize`` — and ``data.items`` for
   paginated responses.

This complements ``test_alias_generator_properties.py`` (which exercises
``BaseResponse.model_dump(by_alias=True)`` in isolation) by hitting the
actual serialization surface handlers use in production.

The refactor does NOT touch ``json_response`` or ``paginated_response``
themselves — this test should be GREEN today and remain GREEN throughout
the refactor. It exists to catch any future regression that would break the
frontend contract.
"""

from __future__ import annotations

import json
import re

from hypothesis import given, settings
from hypothesis import strategies as st
from pydantic import Field

from shared_utilities.api_helpers import json_response, paginated_response
from shared_utilities.models import BaseResponse

# ---------------------------------------------------------------------------
# Validators
# ---------------------------------------------------------------------------

# camelCase: starts lowercase, then letters/digits only. No underscore anywhere.
_CAMEL_CASE_RE = re.compile(r"^[a-z][a-zA-Z0-9]*$")

# Envelope keys emitted by json_response / paginated_response. These camelCase
# keys are part of the frontend contract and MUST NOT be
# renamed or snake_cased.
_JSON_RESPONSE_ENVELOPE_KEYS: frozenset[str] = frozenset({"data", "meta"})
_PAGINATED_DATA_KEYS: frozenset[str] = frozenset({"items", "pagination"})
_PAGINATION_REQUIRED_KEYS: frozenset[str] = frozenset({"nextCursor", "hasMore", "pageSize"})
# meta always contains "timestamp"; "requestId" and "correlationId" are only
# populated when RequestContext has been set.
_META_REQUIRED_KEYS: frozenset[str] = frozenset({"timestamp"})
_META_OPTIONAL_KEYS: frozenset[str] = frozenset({"requestId", "correlationId"})


def _assert_all_business_keys_are_camel_case(value: object, *, path: str = "data") -> None:
    """Recursively walk ``value`` and fail on any non-camelCase dict key.

    Enum *values* may contain underscores — only keys are inspected.
    Lists are traversed element by element; dicts are traversed key-by-key.
    Primitive values (str, int, float, bool, None) are leaves and
    contribute nothing to the check.
    """
    if isinstance(value, dict):
        for key, inner in value.items():
            assert isinstance(key, str), (
                f"[{path}] expected string key, got {type(key).__name__}: {key!r}"
            )
            assert _CAMEL_CASE_RE.match(key), (
                f"[{path}] business-field key {key!r} is not camelCase "
                f"(must match ^[a-z][a-zA-Z0-9]*$)"
            )
            _assert_all_business_keys_are_camel_case(inner, path=f"{path}.{key}")
    elif isinstance(value, list):
        for idx, elem in enumerate(value):
            _assert_all_business_keys_are_camel_case(elem, path=f"{path}[{idx}]")
    # Primitive scalars — nothing to check.


def _assert_meta_shape(meta: dict[str, object]) -> None:
    """Validate the envelope ``meta`` block preserves its camelCase keys."""
    assert isinstance(meta, dict), f"meta must be a dict, got {type(meta).__name__}"
    # "timestamp" is always present.
    assert "timestamp" in meta, f"meta missing required 'timestamp' key; got {sorted(meta)!r}"
    # Only allowed keys may appear (req + optional + any extras the caller
    # merged in). Strictly forbid snake_case variants of request/correlation.
    forbidden = {"request_id", "correlation_id"}
    offending = forbidden.intersection(meta.keys())
    assert not offending, (
        f"meta contains snake_case envelope keys {sorted(offending)!r} — "
        f"frontend contract requires camelCase "
        f"'requestId' / 'correlationId'"
    )


# ---------------------------------------------------------------------------
# Representative BaseResponse models — cover the nesting shapes that real
# handlers emit (flat, nested, list-of-models, optional fields, deeply nested).
# ---------------------------------------------------------------------------


class _FlatItemResponse(BaseResponse):
    """Flat model — simple scalar fields with multi-word snake_case names."""

    item_id: str = ""
    display_name: str = ""
    is_active: bool = True
    created_at: str = ""
    total_count: int = 0


class _NestedChildResponse(BaseResponse):
    """Nested child model used inside ``_NestedParentResponse``."""

    child_id: str = ""
    label_text: str = ""
    page_size: int = 0


class _NestedParentResponse(BaseResponse):
    """Parent model with a single nested child."""

    parent_id: str = ""
    parent_name: str = ""
    nested_child: _NestedChildResponse = Field(default_factory=_NestedChildResponse)


class _ListOfModelsResponse(BaseResponse):
    """Model containing a list of nested models."""

    group_id: str = ""
    member_items: list[_FlatItemResponse] = Field(default_factory=list)


class _OptionalFieldsResponse(BaseResponse):
    """Model with several optional fields that may be ``None``."""

    user_id: str = ""
    avatar_url: str | None = None
    last_login_at: str | None = None
    setting_values: dict[str, bool] | None = None


class _DeeplyNestedResponse(BaseResponse):
    """Three-level nesting with a list at the bottom."""

    root_id: str = ""
    outer_parent: _NestedParentResponse = Field(default_factory=_NestedParentResponse)
    sibling_list: list[_NestedChildResponse] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Hypothesis strategies
# ---------------------------------------------------------------------------

_safe_text = st.text(
    min_size=0,
    max_size=40,
    alphabet=st.characters(categories=("L", "N", "Z")),
)
_safe_id = st.text(
    alphabet=st.characters(whitelist_categories=("Ll", "Nd"), whitelist_characters="-_"),
    min_size=0,
    max_size=20,
)
_safe_int = st.integers(min_value=0, max_value=10_000)
_opt_text = st.one_of(st.none(), _safe_text)

_flat_items = st.builds(
    _FlatItemResponse,
    item_id=_safe_id,
    display_name=_safe_text,
    is_active=st.booleans(),
    created_at=_safe_text,
    total_count=_safe_int,
)

_nested_children = st.builds(
    _NestedChildResponse,
    child_id=_safe_id,
    label_text=_safe_text,
    page_size=_safe_int,
)

_nested_parents = st.builds(
    _NestedParentResponse,
    parent_id=_safe_id,
    parent_name=_safe_text,
    nested_child=_nested_children,
)

_list_of_models = st.builds(
    _ListOfModelsResponse,
    group_id=_safe_id,
    member_items=st.lists(_flat_items, min_size=0, max_size=5),
)

# Dict keys for arbitrary ``setting_values`` maps are user-supplied payload —
# Pydantic does NOT run alias conversion on dict[str, ...] keys, so whatever
# the caller put in is what ships on the wire. Constrain the generator to
# realistic camelCase ASCII identifiers (that's what handlers actually
# construct) so this test focuses on Pydantic-sourced keys, not on arbitrary
# Unicode user input.
_camel_ascii_key = st.from_regex(r"^[a-z][a-zA-Z0-9]{0,15}$", fullmatch=True)

_optional_fields = st.builds(
    _OptionalFieldsResponse,
    user_id=_safe_id,
    avatar_url=_opt_text,
    last_login_at=_opt_text,
    setting_values=st.one_of(
        st.none(),
        st.dictionaries(
            keys=_camel_ascii_key,
            values=st.booleans(),
            max_size=4,
        ),
    ),
)

_deeply_nested = st.builds(
    _DeeplyNestedResponse,
    root_id=_safe_id,
    outer_parent=_nested_parents,
    sibling_list=st.lists(_nested_children, min_size=0, max_size=4),
)

# Combined strategy for single-entity ``json_response`` exercises.
_any_response_model = st.one_of(
    _flat_items,
    _nested_parents,
    _list_of_models,
    _optional_fields,
    _deeply_nested,
)

# Page sizes are positive integers per the pagination contract.
_page_sizes = st.integers(min_value=1, max_value=100)
# next_cursor: string or None (both are valid wire-format values).
_next_cursors = st.one_of(st.none(), _safe_text)


# ---------------------------------------------------------------------------
# Property tests
# ---------------------------------------------------------------------------


class TestJsonResponseUniformCamelCase:
    """``json_response()`` emits camelCase business fields + preserved envelope."""

    @settings(max_examples=150, deadline=None)
    @given(model=_any_response_model)
    def test_json_response_business_keys_are_camel_case(self, model: BaseResponse) -> None:
        """

        Every dict key inside ``body["data"]`` is camelCase, at every
        nesting depth (flat, nested, list-of-models, optional, deep).
        """
        resp = json_response(model)
        body = json.loads(resp.body)
        _assert_all_business_keys_are_camel_case(body["data"], path="data")

    @settings(max_examples=150, deadline=None)
    @given(model=_any_response_model)
    def test_json_response_envelope_is_preserved(self, model: BaseResponse) -> None:
        """

        The response body contains exactly the envelope keys ``data`` and
        ``meta`` at the top level, and ``meta`` carries its camelCase
        contract keys (``timestamp`` always, ``requestId`` and
        ``correlationId`` never snake_cased).
        """
        resp = json_response(model)
        body = json.loads(resp.body)

        # Top-level envelope: exactly {"data", "meta"} — no snake_case
        # renaming, no accidental "items"/"Data" substitution at the top.
        assert set(body.keys()) == _JSON_RESPONSE_ENVELOPE_KEYS, (
            f"json_response envelope must be exactly {sorted(_JSON_RESPONSE_ENVELOPE_KEYS)!r}, "
            f"got {sorted(body)!r}"
        )
        assert isinstance(body["data"], dict), (
            f"body['data'] must be a dict, got {type(body['data']).__name__}"
        )

        _assert_meta_shape(body["meta"])


class TestPaginatedResponseUniformCamelCase:
    """``paginated_response()`` preserves the pagination envelope."""

    @settings(max_examples=150, deadline=None)
    @given(
        items=st.lists(_flat_items, min_size=0, max_size=5),
        next_cursor=_next_cursors,
        page_size=_page_sizes,
    )
    def test_paginated_business_keys_are_camel_case(
        self,
        items: list[_FlatItemResponse],
        next_cursor: str | None,
        page_size: int,
    ) -> None:
        """

        Every business field key inside each item of
        ``body["data"]["items"]`` is camelCase.
        """
        # BaseResponse instances are not dict-serialized by paginated_response's
        # ``to_camel_case_dict`` converter (it only operates on dicts/lists of
        # primitives) — to exercise the full code path we pre-dump each model
        # by alias, matching what real handlers do when they populate
        # ``items=[resp.model_dump(by_alias=True) for resp in page]``.
        items_dumped = [m.model_dump(by_alias=True, exclude_none=True) for m in items]
        resp = paginated_response(
            items=items_dumped,
            next_cursor=next_cursor,
            page_size=page_size,
        )
        body = json.loads(resp.body)

        for idx, item in enumerate(body["data"]["items"]):
            _assert_all_business_keys_are_camel_case(
                item,
                path=f"data.items[{idx}]",
            )

    @settings(max_examples=150, deadline=None)
    @given(
        items=st.lists(_flat_items, min_size=0, max_size=5),
        next_cursor=_next_cursors,
        page_size=_page_sizes,
    )
    def test_paginated_envelope_is_preserved(
        self,
        items: list[_FlatItemResponse],
        next_cursor: str | None,
        page_size: int,
    ) -> None:
        """

        Top-level envelope = ``{"data", "meta"}``; ``data`` contains exactly
        ``{"items", "pagination"}``; ``pagination`` contains exactly
        ``{"nextCursor", "hasMore", "pageSize"}``; ``pageSize`` round-trips
        the caller-supplied value.
        """
        items_dumped = [m.model_dump(by_alias=True, exclude_none=True) for m in items]
        resp = paginated_response(
            items=items_dumped,
            next_cursor=next_cursor,
            page_size=page_size,
        )
        body = json.loads(resp.body)

        # Top-level envelope shape.
        assert set(body.keys()) == _JSON_RESPONSE_ENVELOPE_KEYS, (
            f"paginated_response envelope must be exactly "
            f"{sorted(_JSON_RESPONSE_ENVELOPE_KEYS)!r}, got {sorted(body)!r}"
        )

        # data must contain exactly {"items", "pagination"}.
        data = body["data"]
        assert set(data.keys()) == _PAGINATED_DATA_KEYS, (
            f"paginated data block must be exactly "
            f"{sorted(_PAGINATED_DATA_KEYS)!r}, got {sorted(data)!r}"
        )
        assert isinstance(data["items"], list), (
            f"data['items'] must be a list, got {type(data['items']).__name__}"
        )

        # pagination must contain exactly {nextCursor, hasMore, pageSize} —
        # all camelCase, no snake_case variants allowed.
        pagination = data["pagination"]
        assert set(pagination.keys()) == _PAGINATION_REQUIRED_KEYS, (
            f"pagination block must be exactly "
            f"{sorted(_PAGINATION_REQUIRED_KEYS)!r}, got {sorted(pagination)!r}"
        )
        assert pagination["pageSize"] == page_size, (
            f"pageSize must round-trip caller value {page_size}, got {pagination['pageSize']}"
        )
        assert isinstance(pagination["hasMore"], bool), (
            f"hasMore must be bool, got {type(pagination['hasMore']).__name__}"
        )
        assert pagination["nextCursor"] is None or isinstance(pagination["nextCursor"], str), (
            f"nextCursor must be string or null, got {type(pagination['nextCursor']).__name__}"
        )

        # meta block preserves camelCase.
        _assert_meta_shape(body["meta"])

    @settings(max_examples=150, deadline=None)
    @given(
        items=st.lists(_flat_items, min_size=0, max_size=5),
        next_cursor=_next_cursors,
        page_size=_page_sizes,
    )
    def test_paginated_never_emits_snake_case_envelope_aliases(
        self,
        items: list[_FlatItemResponse],
        next_cursor: str | None,
        page_size: int,
    ) -> None:
        """

        The envelope structure never contains ``next_cursor``, ``has_more``,
        ``page_size``, ``request_id``, or ``correlation_id`` as *keys* —
        these envelope keys are frozen in camelCase on the wire.

        Note: item field *values* may legitimately contain these substrings
        (they are user-supplied data); the assertion only covers the fixed
        envelope / pagination / meta key names.
        """
        items_dumped = [m.model_dump(by_alias=True, exclude_none=True) for m in items]
        resp = paginated_response(
            items=items_dumped,
            next_cursor=next_cursor,
            page_size=page_size,
        )
        body = json.loads(resp.body)
        forbidden_keys = frozenset(
            {
                "next_cursor",
                "has_more",
                "page_size",
                "request_id",
                "correlation_id",
            }
        )

        # Top-level envelope keys must not contain any forbidden snake_case alias.
        top_level_keys = set(body.keys())
        assert not (top_level_keys & forbidden_keys), (
            f"paginated_response emitted forbidden snake_case envelope key(s) "
            f"{sorted(top_level_keys & forbidden_keys)!r} at the top level — "
            f"violates the camelCase contract"
        )

        # data.pagination keys must be exactly camelCase — no snake_case aliases.
        pagination_keys = set(body.get("data", {}).get("pagination", {}).keys())
        assert not (pagination_keys & forbidden_keys), (
            f"paginated_response emitted forbidden snake_case envelope key(s) "
            f"{sorted(pagination_keys & forbidden_keys)!r} inside "
            f"data.pagination — violates the camelCase contract"
        )

        # meta keys must be exactly camelCase — no snake_case aliases.
        meta_keys = set(body.get("meta", {}).keys())
        assert not (meta_keys & forbidden_keys), (
            f"paginated_response emitted forbidden snake_case envelope key(s) "
            f"{sorted(meta_keys & forbidden_keys)!r} inside meta — "
            f"violates the camelCase contract"
        )
