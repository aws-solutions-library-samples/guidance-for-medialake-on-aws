"""The V2 axis, profile and mount routes.

Eleven operations, and this is the family `If-Match` was built for. A lost update on a mount
table is not a merge conflict anyone notices: two admins editing one profile concurrently both
succeed, the second silently discards the first's mount, and the only symptom is a **compiled
artifact missing a block** — which reads as a schema modelling mistake and gets diagnosed as
one.

Three things carry most of the weight here:

**`revision` is why an edit takes effect at all**. The original compilation cache key
was `hash(sorted(profileIds) + sorted(blockId@major))`, which a new mount, a moved path, a
narrowed enum, a new `required` and a changed cardinality *all leave completely unchanged* — so
a correct edit would pass every check and still compile to the pre-edit artifact. Every
mutation bumps it, including mount changes, even though a mount is a separate record.

**Two validation layers, and the second is why the first is not enough.**
`validate_mount_authoring` checks one mount against the block it targets;
`validate_profile_set` re-checks the whole profile for the conflict taxonomy. A mount can be
individually valid and still make the set incoherent, so validating only the addition would
accept every such pair one at a time.

**What is *not* editable is the interesting part.** A profile's `axisId`/`axisValue` and a
mount's `path` are both absent from their update requests, and for the same reason: they are
what *selects* and *addresses* the thing. Changing an axis binding re-points every instance
that resolved through it; moving a mount's path leaves every instance's stored data at the old
path with nothing recording that it moved.
"""

from __future__ import annotations

import ast
import json
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from api.app import app
from api.preconditions import compute_etag
from domain.records import Block, BlockFieldReference, BlockVersion, Mount, SchemaProfile
from domain.vocabulary import (
    Assignment,
    BlockStatus,
    Cardinality,
    MountKind,
    Origin,
    Plane,
    VersionStatus,
)

_PROFILE = "prf-3f2504e0-4f89-41d3-9a0c-0305e82c3301"
_MOUNT = "mnt-9f2504e0-4f89-41d3-9a0c-0305e82c3302"
_MOUNT_TWO = "mnt-af2504e0-4f89-41d3-9a0c-0305e82c3303"
_BLOCK = "blk-bf2504e0-4f89-41d3-9a0c-0305e82c3304"
_BLOCK_TWO = "blk-cf2504e0-4f89-41d3-9a0c-0305e82c3305"
_AXIS = "axs-df2504e0-4f89-41d3-9a0c-0305e82c3306"

_MODULE = Path(__file__).resolve().parents[3] / "src" / "schema" / "api" / "routes" / "profiles.py"


def _event(
    method: str,
    path: str,
    body: dict | None = None,
    headers: dict | None = None,
    query: dict | None = None,
) -> dict[str, Any]:
    hdrs = {"Content-Type": "application/json"}
    if headers:
        hdrs.update(headers)
    return {
        "httpMethod": method.upper(),
        "path": path,
        "resource": path,
        "headers": hdrs,
        "queryStringParameters": query or {},
        "pathParameters": None,
        "body": json.dumps(body) if body is not None else None,
        "isBase64Encoded": False,
        "requestContext": {
            "stage": "test",
            "requestId": "req-1",
            "identity": {"sourceIp": "127.0.0.1"},
            "httpMethod": method.upper(),
            "path": path,
            "resourcePath": path,
        },
        "stageVariables": None,
    }


def _resolve(event: dict) -> tuple[int, dict, dict]:
    """Reads ``multiValueHeaders`` — see ``test_blocks_routes.py`` for why ``headers`` is
    ``None`` and every header assertion would otherwise pass vacuously."""
    result = app.resolve(event, MagicMock())
    raw = result.get("body") or "{}"
    multi = result.get("multiValueHeaders") or {}
    headers = {k: v[0] for k, v in multi.items() if v}
    headers.update(result.get("headers") or {})
    return result.get("statusCode", 200), (json.loads(raw) if raw else {}), headers


def _executable(source: str) -> str:
    tree = ast.parse(source)
    for node in ast.walk(tree):
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant):
            if isinstance(node.value.value, str):
                node.value.value = ""
    return ast.unparse(tree)


@pytest.fixture
def context():
    ctx = MagicMock()
    ctx.tenant_id = "t-acme"
    ctx.user_id = "u-1"
    with patch("api.routes.profiles.get_current_context", return_value=ctx):
        yield ctx


def _profile(*, revision: int = 1, axis_id: str | None = None) -> SchemaProfile:
    return SchemaProfile(
        profile_id=_PROFILE,
        display_name="Video",
        axis_id=axis_id,
        axis_value="video" if axis_id else None,
        assignment=Assignment.ASSERTED,
        origin=Origin.TENANT,
        owner_tenant_id="t-acme",
        revision=revision,
    )


def _mount(
    mount_id: str = _MOUNT,
    *,
    block_id: str = _BLOCK,
    major: int = 1,
    path: str = "technical.video",
    cardinality: Cardinality = Cardinality.ONE,
    revision: int = 1,
) -> Mount:
    return Mount(
        mount_id=mount_id,
        block_id=block_id,
        major=major,
        kind=MountKind.PATH,
        path=path,
        cardinality=cardinality,
        revision=revision,
    )


def _block(block_id: str = _BLOCK, *, plane: Plane = Plane.ASSET) -> Block:
    return Block(
        block_id=block_id,
        namespace=f"acme.{block_id[-4:]}",
        plane=plane,
        origin=Origin.TENANT,
        owner_tenant_id="t-acme",
        status=BlockStatus.ACTIVE,
        latest_major=1,
    )


def _version(block_id: str = _BLOCK, major: int = 1) -> BlockVersion:
    return BlockVersion(
        block_id=block_id,
        major=major,
        status=VersionStatus.ACTIVE,
        fields=[BlockFieldReference(field_id="fld-x", name="duration")],
    )


def _etag(profile: SchemaProfile, mounts: list[Mount]) -> str:
    from api.routes.profiles import _serialize_mount

    return compute_etag(
        {"revision": profile.revision, "mounts": [_serialize_mount(m) for m in mounts]}
    )


def _repo(**overrides):
    """Patch the repository methods a mount write touches, with sane defaults.

    ``list_mounts`` is still how a test declares the profile's existing mount set, but it is now
    wired the way the real repository wires it: :meth:`RecordRepository.get_profile` ATTACHES the
    mounts from the profile's own partition, and the routes read ``profile.mounts`` rather than
    re-querying. They used to re-query under the request tenant, which returned nothing for a
    system profile — every seeded catalog profile reported ``"mounts": []`` on a fresh deployment,
    and the ETag was computed over that empty set too, so read-then-write on one could never
    satisfy ``If-Match``.

    Attaching here rather than dropping the override keeps every existing test expressing its
    intent the same way, while making the fake agree with the thing it stands in for — a fake that
    answered ``list_mounts`` but returned a mountless profile is what let the bug through.
    """
    defaults = {
        "get_profile": None,  # filled in below, once the mount set is known
        "list_mounts": lambda t, p: [],
        "get_block": lambda t, b: _block(b),
        "get_block_version": lambda t, b, m: _version(b, m),
        "get_axis": lambda t, a: None,
        "put_mount": lambda t, p, m: m,
        "put_profile": lambda t, p: p,
        "delete_mount": lambda t, p, m: None,
        # The co-occurrence check (SCHEMA-051) and the path-removal plan read every other
        # visible profile and the axes. None by default: no co-occurring profile.
        "list_profiles": lambda t: [],
        "list_axes": lambda t: [],
    }
    defaults.update(overrides)

    base_get_profile = defaults["get_profile"] or (lambda t, p: _profile())
    list_mounts = defaults["list_mounts"]

    def _get_profile_with_mounts(tenant_id, profile_id, **_kwargs):
        profile = base_get_profile(tenant_id, profile_id)
        if profile is not None:
            object.__setattr__(profile, "mounts", list(list_mounts(tenant_id, profile_id)))
        return profile

    defaults["get_profile"] = _get_profile_with_mounts

    # The routes now commit every profile/mount edit through ONE conditional transaction.
    # The fake replays it onto the per-row fakes above, looked up at call time, so a test that
    # overrides `put_profile` to capture the revision, or patches `put_mount` to assert it was
    # never reached, keeps expressing its intent. The transaction itself, and its 412 on a
    # stale revision, is tested against moto in `test_conditional_profile_writes.py`.
    def _commit(tenant_id, profile, *, expected_revision, **changes):
        from api.routes import profiles as routes

        for mount in [*changes.get("create_mounts", ()), *changes.get("update_mounts", ())]:
            routes._repository.put_mount(tenant_id, profile.profile_id, mount)
        for mount in changes.get("delete_mounts", ()):
            routes._repository.delete_mount(tenant_id, profile.profile_id, mount)
        return routes._repository.put_profile(tenant_id, profile)

    defaults.setdefault("commit_profile_change", _commit)
    return [
        patch(f"api.routes.profiles._repository.{name}", side_effect=fn)
        for name, fn in defaults.items()
    ]


def _with(patches):
    from contextlib import ExitStack

    stack = ExitStack()
    for p in patches:
        stack.enter_context(p)
    return stack


# ---------------------------------------------------------------------------
# Axes
# ---------------------------------------------------------------------------


class TestAxes:
    def test_exclusive_is_required_with_no_default(self, context):
        """An exclusive axis must resolve for EVERY instance — failing to resolve blocks
        ingestion, which is why `mediaType` carries `other`. Defaulting the flag either way
        silently commits an author to a guarantee they did not make, or drops one they
        assumed."""
        status, _, _ = _resolve(_event("POST", "/schemas/axes", {"displayName": "Media Type"}))
        assert status in (400, 422)

    def test_an_axis_is_created_with_its_exclusivity(self, context):
        with patch("api.routes.profiles._repository.put_axis", side_effect=lambda t, a: a):
            status, body, _ = _resolve(
                _event("POST", "/schemas/axes", {"exclusive": True, "displayName": "Media"})
            )
        assert status == 201
        assert body["data"]["exclusive"] is True

    def test_a_non_exclusive_axis_is_equally_valid(self, context):
        with patch("api.routes.profiles._repository.put_axis", side_effect=lambda t, a: a):
            _status, body, _ = _resolve(_event("POST", "/schemas/axes", {"exclusive": False}))
        assert body["data"]["exclusive"] is False

    def test_a_missing_axis_is_404(self, context):
        with patch("api.routes.profiles._repository.get_axis", return_value=None):
            status, _, _ = _resolve(_event("GET", f"/schemas/axes/{_AXIS}"))
        assert status == 404


# ---------------------------------------------------------------------------
# Profiles
# ---------------------------------------------------------------------------


class TestProfiles:
    def test_a_new_profile_starts_at_revision_one_with_no_mounts(self, context):
        """No mounts is a legitimate state, not an incomplete one: mounts are added
        individually so each addition can be validated against the set it joins."""
        with patch("api.routes.profiles._repository.put_profile", side_effect=lambda t, p: p):
            status, body, _ = _resolve(
                _event("POST", "/schemas/profiles", {"displayName": "Video"})
            )
        assert status == 201
        assert body["data"]["revision"] == 1
        assert body["data"]["mounts"] == []

    def test_create_does_not_require_if_match(self, context):
        """There is nothing to have changed underneath the caller. Requiring a precondition on
        a create makes it a ritual rather than a guard, which is how callers learn to send
        `*`."""
        with patch("api.routes.profiles._repository.put_profile", side_effect=lambda t, p: p):
            status, _, _ = _resolve(_event("POST", "/schemas/profiles", {}))
        assert status == 201

    def test_get_carries_the_etag_a_later_edit_must_present(self, context):
        """So the read-then-write cycle the guard depends on is possible without a second
        call."""
        with _with(_repo()):
            status, _, headers = _resolve(_event("GET", f"/schemas/profiles/{_PROFILE}"))
        assert status == 200
        assert "ETag" in headers

    def test_a_patch_bumps_the_revision(self, context):
        """`revision` is part of the compilation cache key. Without the bump a correct
        edit passes every check and still compiles to the pre-edit artifact."""
        profile = _profile(revision=4)
        with _with(_repo(get_profile=lambda t, p: profile)):
            status, body, _ = _resolve(
                _event(
                    "PATCH",
                    f"/schemas/profiles/{_PROFILE}",
                    {"displayName": "Video v2"},
                    headers={"If-Match": _etag(profile, [])},
                )
            )
        assert status == 200
        assert body["data"]["revision"] == 5

    def test_a_patch_without_if_match_is_428(self, context):
        with _with(_repo()), patch("api.routes.profiles._repository.put_profile") as put:
            status, body, _ = _resolve(
                _event("PATCH", f"/schemas/profiles/{_PROFILE}", {"displayName": "X"})
            )
        assert status == 428
        assert "SCHEMA-061" in json.dumps(body)
        put.assert_not_called()

    def test_a_patch_with_a_stale_if_match_is_412(self, context):
        with _with(_repo()), patch("api.routes.profiles._repository.put_profile") as put:
            status, body, _ = _resolve(
                _event(
                    "PATCH",
                    f"/schemas/profiles/{_PROFILE}",
                    {"displayName": "X"},
                    headers={"If-Match": '"stale0000000000000000000000000"'},
                )
            )
        assert status == 412
        assert "SCHEMA-060" in json.dumps(body)
        put.assert_not_called()

    @pytest.mark.parametrize("attribute", ["axisId", "axisValue", "profileId", "revision"])
    def test_the_axis_binding_is_not_editable(self, context, attribute):
        """The axis binding is what SELECTS the profile, so changing it re-points every
        instance that resolved through it — a different binding is a different profile, and
        expressing it as an edit would silently reclassify stored data."""
        profile = _profile()
        with _with(_repo(get_profile=lambda t, p: profile)):
            status, _, _ = _resolve(
                _event(
                    "PATCH",
                    f"/schemas/profiles/{_PROFILE}",
                    {attribute: "something"},
                    headers={"If-Match": _etag(profile, [])},
                )
            )
        assert status in (400, 422)

    def test_the_etag_moves_after_an_edit(self, context):
        """Otherwise a client re-submitting against a validator that no longer describes the
        resource gets a spurious 412 on its next legitimate edit."""
        profile = _profile(revision=2)
        before = _etag(profile, [])
        with _with(_repo(get_profile=lambda t, p: profile)):
            _status, _, headers = _resolve(
                _event(
                    "PATCH",
                    f"/schemas/profiles/{_PROFILE}",
                    {"displayName": "X"},
                    headers={"If-Match": before},
                )
            )
        assert headers["ETag"] != before

    def test_list_filters_by_axis(self, context):
        profiles = [_profile(axis_id=_AXIS), _profile(axis_id="axs-other")]
        with (
            patch("api.routes.profiles._repository.list_profiles", return_value=profiles),
            patch("api.routes.profiles._repository.list_mounts", return_value=[]),
        ):
            _status, body, _ = _resolve(_event("GET", "/schemas/profiles", query={"axisId": _AXIS}))
        assert [p["axisId"] for p in body["data"]["items"]] == [_AXIS]

    def test_list_includes_mounts(self, context):
        """A profile without its mounts is not a useful answer — every caller listing profiles
        is deciding which to compile, and that decision is made from the mounts.

        Reads the mounts off the LISTED profile rather than patching ``list_mounts``, because
        that is now where they come from: the repository attaches mounts from each profile's own
        partition. The route used to re-query them under the request tenant, which returned
        nothing for a system profile and reported ``"mounts": []`` for all nine seeded catalog
        profiles on a fresh deployment. Patching ``list_mounts`` here would pass while the route
        did that, so the patch was part of what hid the bug.
        """
        listed = _profile()
        object.__setattr__(listed, "mounts", [_mount()])
        with patch("api.routes.profiles._repository.list_profiles", return_value=[listed]):
            _status, body, _ = _resolve(_event("GET", "/schemas/profiles"))
        assert len(body["data"]["items"][0]["mounts"]) == 1

    def test_the_listing_does_not_requery_mounts_under_the_request_tenant(self, context):
        """The regression guard for the above: a system profile's mounts live in the SYSTEM
        partition, so any ``list_mounts(context.tenant_id, …)`` on this path yields none."""
        listed = _profile()
        object.__setattr__(listed, "mounts", [_mount()])
        with (
            patch("api.routes.profiles._repository.list_profiles", return_value=[listed]),
            patch("api.routes.profiles._repository.list_mounts") as requery,
        ):
            _status, body, _ = _resolve(_event("GET", "/schemas/profiles"))
        requery.assert_not_called()
        assert len(body["data"]["items"][0]["mounts"]) == 1


# ---------------------------------------------------------------------------
# Mounts
# ---------------------------------------------------------------------------


class TestMountCreation:
    def test_a_mount_declaring_neither_cardinality_nor_required_is_schema_057(self, context):
        """A block cannot declare its own cardinality — the wrapper differs per mount — so a
        mount declaring neither has not made the shape decision, and defaulting it would pick
        one silently."""
        profile = _profile()
        with _with(_repo(get_profile=lambda t, p: profile)):
            status, body, _ = _resolve(
                _event(
                    "POST",
                    f"/schemas/profiles/{_PROFILE}/mounts",
                    {"blockId": _BLOCK, "major": 1, "path": "technical.video"},
                    headers={"If-Match": _etag(profile, [])},
                )
            )
        assert status == 422
        assert "SCHEMA-057" in json.dumps(body)

    def test_a_valid_mount_is_created(self, context):
        profile = _profile()
        with _with(_repo(get_profile=lambda t, p: profile)):
            status, body, _ = _resolve(
                _event(
                    "POST",
                    f"/schemas/profiles/{_PROFILE}/mounts",
                    {
                        "blockId": _BLOCK,
                        "major": 1,
                        "path": "technical.video",
                        "cardinality": "one",
                    },
                    headers={"If-Match": _etag(profile, [])},
                )
            )
        assert status == 201, body
        assert body["data"]["blockId"] == _BLOCK

    def test_creating_a_mount_bumps_the_profile_revision(self, context):
        """The mount is a separate record, but the REVISION the cache key reads is the
        profile's — so a new mount that left it unchanged would compile to the pre-edit
        artifact."""
        profile = _profile(revision=7)
        captured: list[int] = []
        with _with(
            _repo(
                get_profile=lambda t, p: profile,
                put_profile=lambda t, p: captured.append(p.revision) or p,
            )
        ):
            _resolve(
                _event(
                    "POST",
                    f"/schemas/profiles/{_PROFILE}/mounts",
                    {
                        "blockId": _BLOCK,
                        "major": 1,
                        "path": "a",
                        "cardinality": "one",
                    },
                    headers={"If-Match": _etag(profile, [])},
                )
            )
        assert captured == [8]

    def test_a_mount_without_if_match_is_428(self, context):
        with _with(_repo()), patch("api.routes.profiles._repository.put_mount") as put:
            status, _, _ = _resolve(
                _event(
                    "POST",
                    f"/schemas/profiles/{_PROFILE}/mounts",
                    {"blockId": _BLOCK, "major": 1, "cardinality": "one"},
                )
            )
        assert status == 428
        put.assert_not_called()

    def test_a_mount_targeting_a_missing_block_is_refused(self, context):
        """A mount pointing at nothing compiles to nothing and is indistinguishable from a
        mount nobody added."""
        profile = _profile()
        with _with(_repo(get_profile=lambda t, p: profile, get_block=lambda t, b: None)):
            status, body, _ = _resolve(
                _event(
                    "POST",
                    f"/schemas/profiles/{_PROFILE}/mounts",
                    {"blockId": _BLOCK, "major": 1, "cardinality": "one"},
                    headers={"If-Match": _etag(profile, [])},
                )
            )
        assert status in (400, 422)
        assert _BLOCK in json.dumps(body)

    def test_a_mount_pinning_a_nonexistent_major_is_refused(self, context):
        """A mount pins a major, so pinning one that does not exist resolves to nothing at
        compile time — and nothing at compile time is silent."""
        profile = _profile()
        with _with(_repo(get_profile=lambda t, p: profile, get_block_version=lambda t, b, m: None)):
            status, _, _ = _resolve(
                _event(
                    "POST",
                    f"/schemas/profiles/{_PROFILE}/mounts",
                    {"blockId": _BLOCK, "major": 9, "cardinality": "one"},
                    headers={"If-Match": _etag(profile, [])},
                )
            )
        assert status in (400, 422)

    def test_two_blocks_at_one_path_is_rejected_by_the_SET_check(self, context):
        """The reason the second validation layer exists. Each mount is individually fine;
        together they put two different blocks at one path (conflict class 4). Validating only
        the addition would accept every such pair one at a time."""
        profile = _profile()
        existing = [_mount(_MOUNT, block_id=_BLOCK, path="technical.video")]
        with _with(_repo(get_profile=lambda t, p: profile, list_mounts=lambda t, p: existing)):
            status, body, _ = _resolve(
                _event(
                    "POST",
                    f"/schemas/profiles/{_PROFILE}/mounts",
                    {
                        "blockId": _BLOCK_TWO,
                        "major": 1,
                        "path": "technical.video",
                        "cardinality": "one",
                    },
                    headers={"If-Match": _etag(profile, existing)},
                )
            )
        assert status in (409, 422), body
        assert "SCHEMA-05" in json.dumps(body)

    def test_one_block_at_two_majors_is_rejected(self, context):
        """Conflict class 5. Two majors of one block in one profile means one path resolving
        to two different field sets."""
        profile = _profile()
        existing = [_mount(_MOUNT, block_id=_BLOCK, major=1, path="a")]
        with _with(_repo(get_profile=lambda t, p: profile, list_mounts=lambda t, p: existing)):
            status, body, _ = _resolve(
                _event(
                    "POST",
                    f"/schemas/profiles/{_PROFILE}/mounts",
                    {
                        "blockId": _BLOCK,
                        "major": 2,
                        "path": "b",
                        "cardinality": "one",
                    },
                    headers={"If-Match": _etag(profile, existing)},
                )
            )
        assert status in (409, 422), body


class TestMountUpdates:
    def test_a_major_bump_is_allowed(self, context):
        profile = _profile()
        existing = [_mount()]
        with _with(_repo(get_profile=lambda t, p: profile, list_mounts=lambda t, p: existing)):
            status, body, _ = _resolve(
                _event(
                    "PATCH",
                    f"/schemas/profiles/{_PROFILE}/mounts/{_MOUNT}",
                    {"major": 1},
                    headers={"If-Match": _etag(profile, existing)},
                )
            )
        assert status == 200, body

    def test_an_update_bumps_both_revisions(self, context):
        """The mount's own revision AND the profile's. The mount's records that this mount
        changed; the profile's is what the cache key reads."""
        profile = _profile(revision=3)
        existing = [_mount(revision=5)]
        captured: list[int] = []
        with _with(
            _repo(
                get_profile=lambda t, p: profile,
                list_mounts=lambda t, p: existing,
                put_profile=lambda t, p: captured.append(p.revision) or p,
            )
        ):
            _status, body, _ = _resolve(
                _event(
                    "PATCH",
                    f"/schemas/profiles/{_PROFILE}/mounts/{_MOUNT}",
                    {"cardinality": "many"},
                    headers={"If-Match": _etag(profile, existing)},
                )
            )
        assert body["data"]["revision"] == 6
        assert captured == [4]

    @pytest.mark.parametrize(
        "attribute", ["path", "kind", "blockId", "parentBlockId", "slotName", "mountId"]
    )
    def test_the_address_is_not_editable(self, context, attribute):
        """Moving a block to a different path is a new mount plus a removal, not an edit. An
        in-place move leaves every instance's stored data at the old path with nothing
        recording that it moved, and the data simply stops resolving."""
        profile = _profile()
        existing = [_mount()]
        with _with(_repo(get_profile=lambda t, p: profile, list_mounts=lambda t, p: existing)):
            status, _, _ = _resolve(
                _event(
                    "PATCH",
                    f"/schemas/profiles/{_PROFILE}/mounts/{_MOUNT}",
                    {attribute: "elsewhere"},
                    headers={"If-Match": _etag(profile, existing)},
                )
            )
        assert status in (400, 422)

    def test_updating_a_missing_mount_is_404(self, context):
        profile = _profile()
        with _with(_repo(get_profile=lambda t, p: profile, list_mounts=lambda t, p: [])):
            status, _, _ = _resolve(
                _event(
                    "PATCH",
                    f"/schemas/profiles/{_PROFILE}/mounts/{_MOUNT}",
                    {"cardinality": "one"},
                    headers={"If-Match": _etag(profile, [])},
                )
            )
        assert status == 404


class TestMountDeletion:
    def test_a_mount_is_removed_and_the_profile_returned(self, context):
        """Returns the PROFILE rather than an empty body, because the caller's next action
        depends on the new revision — and a 204 would force a re-read to get it, during which
        someone else can edit."""
        profile = _profile(revision=2)
        existing = [_mount(_MOUNT), _mount(_MOUNT_TWO, path="other")]
        with _with(_repo(get_profile=lambda t, p: profile, list_mounts=lambda t, p: existing)):
            status, body, headers = _resolve(
                _event(
                    "DELETE",
                    f"/schemas/profiles/{_PROFILE}/mounts/{_MOUNT}",
                    headers={"If-Match": _etag(profile, existing)},
                )
            )
        assert status == 202
        assert body["data"]["revision"] == 3
        assert [m["mountId"] for m in body["data"]["mounts"]] == [_MOUNT_TWO]
        assert body["data"]["pathRemoval"]["profileId"] == _PROFILE
        assert "ETag" in headers

    def test_deletion_requires_if_match(self, context):
        with _with(_repo()), patch("api.routes.profiles._repository.delete_mount") as delete:
            status, _, _ = _resolve(
                _event("DELETE", f"/schemas/profiles/{_PROFILE}/mounts/{_MOUNT}")
            )
        assert status == 428
        delete.assert_not_called()

    def test_deleting_a_missing_mount_is_404(self, context):
        profile = _profile()
        with _with(_repo(get_profile=lambda t, p: profile, list_mounts=lambda t, p: [])):
            status, _, _ = _resolve(
                _event(
                    "DELETE",
                    f"/schemas/profiles/{_PROFILE}/mounts/{_MOUNT}",
                    headers={"If-Match": _etag(profile, [])},
                )
            )
        assert status == 404

    def test_deletion_does_not_touch_the_index_inline(self):
        """The removed mount's paths stop resolving, and a later change owns dropping them from the
        index. Deliberately NOT done here: a synchronous index edit inside a mount delete
        would make the delete fail whenever the index is unavailable."""
        code = _executable(_MODULE.read_text(encoding="utf-8"))
        for forbidden in ("opensearch", "put_mapping", "search_gateway", "delete_index"):
            assert forbidden not in code.lower()


# ---------------------------------------------------------------------------
# Structural — the guarantees that must not be re-implemented
# ---------------------------------------------------------------------------


class TestStructuralGuarantees:
    def test_every_mutating_route_delegates_the_precondition(self):
        """Four mutations — profile patch, mount create, mount patch, mount delete. One place
        decides 428-vs-412; a hand-rolled check would be a second and the two would eventually
        disagree about which is which."""
        code = _executable(_MODULE.read_text(encoding="utf-8"))
        # Counted as CALL sites — `code.count("assert_if_match")` also matches the import,
        # which is how the first version asserted 4 and measured 5.
        assert code.count("assert_if_match(") == 4, (
            "expected exactly four If-Match call sites: profile PATCH, mount POST, mount "
            "PATCH, mount DELETE"
        )
        for status in ("428", "412"):
            assert status not in code

    def test_both_validation_layers_are_invoked_on_a_mount_write(self):
        code = _executable(_MODULE.read_text(encoding="utf-8"))
        assert code.count("validate_mount_authoring(") == 2, "mount POST and PATCH"
        assert code.count("_assert_set_is_coherent(") == 3, "two call sites plus the definition"

    def test_the_set_check_resolves_real_axes(self):
        """An empty axis map makes the two-profiles-from-one-exclusive-axis check unable to
        fire — it would pass for the exact reason it exists."""
        code = _executable(_MODULE.read_text(encoding="utf-8"))
        assert "_axes_for" in code
        assert "axes={}" not in code

    def test_the_revision_bump_is_one_helper(self):
        """Four mutations bump it. Four inline `revision + 1` expressions would be four
        chances to forget one, and a forgotten bump is invisible — the edit succeeds and the
        artifact does not change."""
        code = _executable(_MODULE.read_text(encoding="utf-8"))
        assert code.count("_bump(") >= 4

    def test_the_fail_open_validator_is_untouched(self):
        body = _MODULE.read_text(encoding="utf-8").split('"""', 2)[2]
        for forbidden in ("resolve_validate", "instance_validator", "compile_composition"):
            assert forbidden not in body

    def test_profiles_is_registered_and_has_no_wildcard_to_outrank(self):
        """`profiles` used to need importing before `typed_schemas`, whose
        `/schemas/<typed_schema>/<id>` matched any two-segment `schemas` path. That wildcard is
        deleted with V1, so what matters now is only that this module is still registered — a
        route module dropped from the handler 404s its entire surface with no other symptom.
        """
        handler = (
            Path(__file__).resolve().parents[3] / "src" / "schema" / "api" / "handler.py"
        ).read_text(encoding="utf-8")
        block = handler[handler.index("from routes import") :]
        block = block[: block.index(")")]
        assert "profiles" in block
        assert "typed_schemas" not in block
