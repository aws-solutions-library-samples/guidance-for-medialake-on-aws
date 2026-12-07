"""The co-occurrence check runs on the profile and mount write routes (SCHEMA-051).

Each profile can be valid on its own while the two together put two different blocks at
one path on an instance that carries both. ``validate_profile_set`` cannot see that; this
check can, and it must run on every route that adds or changes a path mount: mount create,
mount update and profile update.

"""

from __future__ import annotations

import json

import pytest
from domain.records import Axis, SchemaProfile
from domain.vocabulary import Assignment, Origin

from .test_profiles_routes import (
    _BLOCK,
    _BLOCK_TWO,
    _PROFILE,
    _etag,
    _event,
    _mount,
    _profile,
    _repo,
    _resolve,
    _with,
    context,  # noqa: F401 — pytest fixture, applied by `pytestmark`
)

pytestmark = pytest.mark.usefixtures("context")

_OTHER = "prf-0f2504e0-4f89-41d3-9a0c-0305e82c3399"
_MEDIA_AXIS = "axs-0f2504e0-4f89-41d3-9a0c-0305e82c3398"
_OTHER_MOUNT = "mnt-0f2504e0-4f89-41d3-9a0c-0305e82c3397"


def _other(*, axis_id: str = "", axis_value: str = "", block_id: str = _BLOCK_TWO, major=1):
    profile = SchemaProfile(
        profile_id=_OTHER,
        display_name="News",
        axis_id=axis_id or None,
        axis_value=axis_value or None,
        assignment=Assignment.ASSERTED,
        origin=Origin.TENANT,
        owner_tenant_id="t-acme",
        revision=1,
    )
    object.__setattr__(
        profile,
        "mounts",
        [_mount(_OTHER_MOUNT, block_id=block_id, major=major, path="editorial.dateline")],
    )
    return profile


def _create(profile: SchemaProfile, others: list[SchemaProfile], axes: list[Axis] = ()):
    with _with(
        _repo(
            get_profile=lambda t, p: profile,
            list_profiles=lambda t: [profile, *others],
            list_axes=lambda t: list(axes),
        )
    ):
        return _resolve(
            _event(
                "POST",
                f"/schemas/profiles/{_PROFILE}/mounts",
                {
                    "blockId": _BLOCK,
                    "major": 1,
                    "path": "editorial.dateline",
                    "cardinality": "one",
                },
                headers={"If-Match": _etag(profile, [])},
            )
        )


class TestMountCreate:
    def test_a_different_block_at_a_co_occurring_profiles_path_is_schema_051(self):
        status, body, _ = _create(_profile(), [_other()])
        assert status == 409, body
        assert body["error"]["code"] == "SCHEMA-051"
        message = json.dumps(body)
        assert _OTHER in message and "editorial.dateline" in message

    def test_the_same_block_at_the_same_major_is_the_shared_case(self):
        """Composition unions, so two profiles agreeing on a mount is not a conflict."""
        status, body, _ = _create(_profile(), [_other(block_id=_BLOCK)])
        assert status == 201, body

    def test_two_values_of_one_exclusive_axis_never_meet(self):
        """`video` and `audio` cannot be on one asset, so their paths cannot collide."""
        axis = Axis(axis_id=_MEDIA_AXIS, exclusive=True)
        mine = _profile().model_copy(update={"axis_id": _MEDIA_AXIS, "axis_value": "video"})
        other = _other(axis_id=_MEDIA_AXIS, axis_value="audio")
        status, body, _ = _create(mine, [other], [axis])
        assert status == 201, body

    def test_a_non_exclusive_axis_does_not_separate_them(self):
        axis = Axis(axis_id=_MEDIA_AXIS, exclusive=False)
        mine = _profile().model_copy(update={"axis_id": _MEDIA_AXIS, "axis_value": "video"})
        other = _other(axis_id=_MEDIA_AXIS, axis_value="audio")
        status, body, _ = _create(mine, [other], [axis])
        assert status == 409, body


class TestMountUpdate:
    def test_moving_a_pin_onto_a_conflicting_major_is_schema_051(self):
        profile = _profile()
        mine = _mount(block_id=_BLOCK, major=1, path="editorial.dateline")
        other = _other(block_id=_BLOCK, major=1)
        with _with(
            _repo(
                get_profile=lambda t, p: profile,
                list_mounts=lambda t, p: [mine],
                list_profiles=lambda t: [profile, other],
            )
        ):
            status, body, _ = _resolve(
                _event(
                    "PATCH",
                    f"/schemas/profiles/{_PROFILE}/mounts/{mine.mount_id}",
                    {"major": 2},
                    headers={"If-Match": _etag(profile, [mine])},
                )
            )
        assert status == 409, body
        assert body["error"]["code"] == "SCHEMA-051"


class TestProfileUpdate:
    def test_a_profile_whose_mounts_collide_cannot_be_edited(self):
        profile = _profile()
        mine = _mount(block_id=_BLOCK, path="editorial.dateline")
        with _with(
            _repo(
                get_profile=lambda t, p: profile,
                list_mounts=lambda t, p: [mine],
                list_profiles=lambda t: [profile, _other()],
            )
        ):
            status, body, _ = _resolve(
                _event(
                    "PATCH",
                    f"/schemas/profiles/{_PROFILE}",
                    {"displayName": "Renamed"},
                    headers={"If-Match": _etag(profile, [mine])},
                )
            )
        assert status == 409, body
        assert body["error"]["code"] == "SCHEMA-051"

    def test_an_edit_with_no_collision_passes(self):
        profile = _profile()
        mine = _mount(block_id=_BLOCK, path="technical.video")
        with _with(
            _repo(
                get_profile=lambda t, p: profile,
                list_mounts=lambda t, p: [mine],
                list_profiles=lambda t: [profile, _other()],
            )
        ):
            status, body, _ = _resolve(
                _event(
                    "PATCH",
                    f"/schemas/profiles/{_PROFILE}",
                    {"displayName": "Renamed"},
                    headers={"If-Match": _etag(profile, [mine])},
                )
            )
        assert status == 200, body
