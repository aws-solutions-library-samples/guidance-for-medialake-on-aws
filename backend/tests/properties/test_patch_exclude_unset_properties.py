"""Property-based tests for PATCH exclude_unset Correctness.

PATCH exclude_unset Correctness — for any PATCH request body and
for any field in the update model: if the field was not present in the request
JSON, it SHALL NOT appear in ``model.model_dump(exclude_unset=True)`` output;
if the field was explicitly sent as ``null``, it SHALL appear in the output
with a ``None`` value.

"""

from __future__ import annotations

from hypothesis import given, settings
from hypothesis import strategies as st

from shared_utilities.models import BaseRequest

# ---------------------------------------------------------------------------
# Sample PATCH request models with multiple optional fields
# ---------------------------------------------------------------------------


class UpdateAssetRequest(BaseRequest):
    """Sample PATCH model for assets with various optional field types."""

    name: str | None = None
    description: str | None = None
    status: str | None = None
    tags: list[str] | None = None
    priority: int | None = None
    is_public: bool | None = None


class UpdateUserRequest(BaseRequest):
    """Sample PATCH model for users with various optional field types."""

    display_name: str | None = None
    email: str | None = None
    role: str | None = None
    age: int | None = None
    score: float | None = None


# ---------------------------------------------------------------------------
# Field metadata
# ---------------------------------------------------------------------------

ASSET_FIELDS: dict[str, st.SearchStrategy] = {
    "name": st.text(min_size=1, max_size=30, alphabet="abcdefghijklmnopqrstuvwxyz"),
    "description": st.text(min_size=0, max_size=50, alphabet="abcdefghijklmnopqrstuvwxyz "),
    "status": st.sampled_from(["draft", "active", "archived"]),
    "tags": st.lists(
        st.text(min_size=1, max_size=10, alphabet="abcdefghijklmnopqrstuvwxyz"), max_size=5
    ),
    "priority": st.integers(min_value=0, max_value=100),
    "is_public": st.booleans(),
}

USER_FIELDS: dict[str, st.SearchStrategy] = {
    "display_name": st.text(min_size=1, max_size=30, alphabet="abcdefghijklmnopqrstuvwxyz"),
    "email": st.text(min_size=5, max_size=30, alphabet="abcdefghijklmnopqrstuvwxyz@."),
    "role": st.sampled_from(["admin", "editor", "viewer"]),
    "age": st.integers(min_value=1, max_value=120),
    "score": st.floats(min_value=0.0, max_value=100.0, allow_nan=False, allow_infinity=False),
}


# ---------------------------------------------------------------------------
# Hypothesis strategies — generate random subsets of fields
# ---------------------------------------------------------------------------


def _patch_body_strategy(
    field_strategies: dict[str, st.SearchStrategy],
) -> st.SearchStrategy[tuple[dict, set[str]]]:
    """Generate a (body_dict, included_fields) pair.

    For each field, randomly decide:
      - omit it entirely (not in dict)
      - include it with a generated value
      - include it explicitly as None (null)

    Returns the dict to pass to model_validate and the set of field names
    that were explicitly included.
    """

    @st.composite
    def strategy(draw: st.DrawFn) -> tuple[dict, set[str]]:
        body: dict = {}
        included: set[str] = set()
        for field_name, value_st in field_strategies.items():
            choice = draw(st.sampled_from(["omit", "value", "null"]))
            if choice == "value":
                body[field_name] = draw(value_st)
                included.add(field_name)
            elif choice == "null":
                body[field_name] = None
                included.add(field_name)
            # "omit" → field not in dict at all
        return body, included

    return strategy()


asset_patch_bodies = _patch_body_strategy(ASSET_FIELDS)
user_patch_bodies = _patch_body_strategy(USER_FIELDS)


# ---------------------------------------------------------------------------
# Property tests
# ---------------------------------------------------------------------------


class TestPatchExcludeUnsetCorrectness:
    """PATCH exclude_unset Correctness."""

    @settings(max_examples=200, deadline=None)
    @given(data=asset_patch_bodies)
    def test_asset_exclude_unset_only_includes_provided_fields(self, data: tuple[dict, set[str]]):
        """

        Fields not present in the request JSON do not appear in
        ``model_dump(exclude_unset=True)`` output.
        """
        body_dict, included_fields = data
        model = UpdateAssetRequest.model_validate(body_dict)
        dumped = model.model_dump(exclude_unset=True)

        assert set(dumped.keys()) == included_fields, (
            f"Expected keys {included_fields}, got {set(dumped.keys())}. Input body: {body_dict}"
        )

    @settings(max_examples=200, deadline=None)
    @given(data=user_patch_bodies)
    def test_user_exclude_unset_only_includes_provided_fields(self, data: tuple[dict, set[str]]):
        """

        Fields not present in the request JSON do not appear in
        ``model_dump(exclude_unset=True)`` output.
        """
        body_dict, included_fields = data
        model = UpdateUserRequest.model_validate(body_dict)
        dumped = model.model_dump(exclude_unset=True)

        assert set(dumped.keys()) == included_fields, (
            f"Expected keys {included_fields}, got {set(dumped.keys())}. Input body: {body_dict}"
        )

    @settings(max_examples=200, deadline=None)
    @given(data=asset_patch_bodies)
    def test_explicit_null_appears_as_none(self, data: tuple[dict, set[str]]):
        """

        Fields explicitly sent as ``null`` appear in the output with ``None`` value.
        """
        body_dict, _included_fields = data
        model = UpdateAssetRequest.model_validate(body_dict)
        dumped = model.model_dump(exclude_unset=True)

        for field_name, value in body_dict.items():
            if value is None:
                assert field_name in dumped, (
                    f"Field '{field_name}' was explicitly set to None but is missing "
                    f"from exclude_unset output. Keys: {list(dumped.keys())}"
                )
                assert dumped[field_name] is None, (
                    f"Field '{field_name}' was explicitly set to None but has value "
                    f"{dumped[field_name]!r} in output"
                )

    @settings(max_examples=200, deadline=None)
    @given(data=user_patch_bodies)
    def test_user_explicit_null_appears_as_none(self, data: tuple[dict, set[str]]):
        """

        Fields explicitly sent as ``null`` appear in the output with ``None`` value
        for user update models.
        """
        body_dict, _included_fields = data
        model = UpdateUserRequest.model_validate(body_dict)
        dumped = model.model_dump(exclude_unset=True)

        for field_name, value in body_dict.items():
            if value is None:
                assert field_name in dumped, (
                    f"Field '{field_name}' was explicitly set to None but is missing "
                    f"from exclude_unset output. Keys: {list(dumped.keys())}"
                )
                assert dumped[field_name] is None, (
                    f"Field '{field_name}' was explicitly set to None but has value "
                    f"{dumped[field_name]!r} in output"
                )

    @settings(max_examples=200, deadline=None)
    @given(data=asset_patch_bodies)
    def test_by_alias_with_exclude_unset(self, data: tuple[dict, set[str]]):
        """

        When using ``by_alias=True`` together with ``exclude_unset=True``
        (the actual PATCH handler pattern), only provided fields appear
        and they use camelCase keys.
        """
        from pydantic.alias_generators import to_camel

        body_dict, included_fields = data
        model = UpdateAssetRequest.model_validate(body_dict)
        dumped = model.model_dump(exclude_unset=True, by_alias=True)

        expected_keys = {to_camel(f) for f in included_fields}
        assert set(dumped.keys()) == expected_keys, (
            f"Expected camelCase keys {expected_keys}, got {set(dumped.keys())}. "
            f"Input body: {body_dict}"
        )
