"""Mount ``DELETE`` returns ``202`` with the path-removal plan and announces it.

The mount is gone from the profile when the route returns; the paths it alone held leave
the search plane asynchronously. So the route plans the removal against every profile that
can still share an instance with this one, returns the plan, and publishes
``PathRemovalRequested`` for the recorder.

"""

from __future__ import annotations

from unittest.mock import patch

import pytest
from domain.records import SchemaProfile
from domain.vocabulary import Assignment, Origin

from .test_profiles_routes import (
    _BLOCK,
    _MOUNT,
    _MOUNT_TWO,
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

_OTHER = "prf-1f2504e0-4f89-41d3-9a0c-0305e82c3399"


def _sharing_profile(path: str) -> SchemaProfile:
    profile = SchemaProfile(
        profile_id=_OTHER,
        display_name="News",
        assignment=Assignment.ASSERTED,
        origin=Origin.TENANT,
        owner_tenant_id="t-acme",
        revision=1,
    )
    object.__setattr__(
        profile, "mounts", [_mount("mnt-1f2504e0-4f89-41d3-9a0c-0305e82c3398", path=path)]
    )
    return profile


def _delete(others: list[SchemaProfile]):
    profile = _profile(revision=4)
    existing = [_mount(_MOUNT, path="technical.video"), _mount(_MOUNT_TWO, path="other")]
    with (
        _with(
            _repo(
                get_profile=lambda t, p: profile,
                list_mounts=lambda t, p: existing,
                list_profiles=lambda t: [profile, *others],
            )
        ),
        patch("api.routes.profiles.record_event") as publish,
    ):
        status, body, headers = _resolve(
            _event(
                "DELETE",
                f"/schemas/profiles/{_PROFILE}/mounts/{_MOUNT}",
                headers={"If-Match": _etag(profile, existing)},
            )
        )
    return status, body, headers, publish


class TestTheRoute:
    def test_it_is_202_with_the_profile_and_the_plan(self):
        status, body, headers, _ = _delete([])
        assert status == 202, body
        data = body["data"]
        assert data["revision"] == 5
        assert [m["mountId"] for m in data["mounts"]] == [_MOUNT_TWO]
        plan = data["pathRemoval"]
        assert plan["paths"] == [
            {"path": "technical.video", "disposition": "removed", "retainedBy": []}
        ]
        assert plan["storedValuesRetained"] is True
        assert plan["mappingReclaimed"] is False
        assert plan["reindexRequired"] is False
        assert "ETag" in headers

    def test_a_path_a_co_occurring_profile_still_mounts_is_retained(self):
        _status, body, _, _ = _delete([_sharing_profile("technical.video")])
        [path] = body["data"]["pathRemoval"]["paths"]
        assert path["disposition"] == "retained_shared"
        assert path["retainedBy"] == [_OTHER]


class TestTheAnnouncement:
    def test_path_removal_requested_carries_the_plan_and_the_idempotency_key(self):
        _status, _body, _, publish = _delete([])
        [call] = publish.call_args_list
        event = call.args[0]
        assert event.detail_type == "PathRemovalRequested"
        assert event.tenant_id == "t-acme"
        assert event.profile_id == _PROFILE
        assert event.mount_id == _MOUNT
        assert event.block_id == _BLOCK
        assert event.major == 1
        assert event.profile_revision == 5
        assert event.removed_paths == [{"path": "technical.video", "disposition": "removed"}]
        assert event.reindex_required is False

    def test_a_refused_delete_announces_nothing(self):
        profile = _profile()
        with (
            _with(_repo(get_profile=lambda t, p: profile, list_mounts=lambda t, p: [])),
            patch("api.routes.profiles.record_event") as publish,
        ):
            status, _, _ = _resolve(
                _event(
                    "DELETE",
                    f"/schemas/profiles/{_PROFILE}/mounts/{_MOUNT}",
                    headers={"If-Match": _etag(profile, [])},
                )
            )
        assert status == 404
        publish.assert_not_called()
