"""List filters, sorting and the paging guard; optional If-Match on PATCH block and field.

Post-deployment QA found the catalog GETs silently ignoring parameters (`sort`, `type`,
multi-value `plane`/`scope`, profile `search`), a decoder message leaking through an invalid
cursor, and `pageSize=0` returning data. This file pins the contract the frontend codes
against:

* ``GET schemas/fields``: ``search``, ``origin``, ``type`` (comma-separated), ``sort`` in
  ``displayName|fieldId|type``, each optionally ``-``-prefixed.
* ``GET schemas/blocks``: ``search``, and ``status``/``origin``/``plane``/``scope`` each
  comma-separated (OR within, AND across); ``sort`` in
  ``namespace|displayName|status|latestMajor``; every item carries ``resolvableMajor``.
* ``GET schemas/profiles``: ``axisId``, ``search`` (displayName/profileId/axisValue,
  case-insensitive), ``sort`` in ``displayName|profileId``.
* An unknown sort key or filter value is 422 naming the parameter and the allowed values.
* The paging guard: a read past the ceiling is 422 ``SCHEMA-066``, never a short page.

And C-8: ``PATCH schemas/blocks/{id}`` and ``PATCH schemas/fields/{id}`` enforce If-Match
when it is sent (412 on mismatch, and a conditional write), and keep last-writer-wins when it
is not, because the templates destination driver PATCHes without one.
"""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from api.app import app
from api.preconditions import compute_etag
from domain.errors import CatalogTooLargeError, StalePreconditionError
from domain.records import Block, Field, SchemaProfile
from domain.vocabulary import BlockStatus, Origin, Plane, Scope, VersionStatus

_FIELD_A = "fld-0a2504e0-4f89-41d3-9a0c-0305e82c3301"
_FIELD_B = "fld-0b2504e0-4f89-41d3-9a0c-0305e82c3301"
_FIELD_C = "fld-0c2504e0-4f89-41d3-9a0c-0305e82c3301"
_BLOCK_A = "blk-0a2504e0-4f89-41d3-9a0c-0305e82c3301"
_BLOCK_B = "blk-0b2504e0-4f89-41d3-9a0c-0305e82c3301"
_BLOCK_C = "blk-0c2504e0-4f89-41d3-9a0c-0305e82c3301"


def _event(
    method: str,
    path: str,
    *,
    body: dict | None = None,
    query: dict | None = None,
    multi: dict | None = None,
    headers: dict | None = None,
) -> dict[str, Any]:
    hdrs = {"Content-Type": "application/json", **(headers or {})}
    return {
        "httpMethod": method,
        "path": path,
        "resource": path,
        "headers": hdrs,
        "queryStringParameters": query or {},
        "multiValueQueryStringParameters": multi or None,
        "pathParameters": None,
        "body": json.dumps(body) if body is not None else None,
        "isBase64Encoded": False,
        "requestContext": {
            "stage": "test",
            "requestId": "req-1",
            "identity": {"sourceIp": "127.0.0.1"},
            "httpMethod": method,
            "path": path,
            "resourcePath": path,
        },
        "stageVariables": None,
    }


def _resolve(event: dict) -> tuple[int, dict, dict]:
    result = app.resolve(event, MagicMock())
    raw = result.get("body") or "{}"
    multi = result.get("multiValueHeaders") or {}
    headers = {k: v[0] for k, v in multi.items() if v}
    headers.update(result.get("headers") or {})
    return result.get("statusCode", 200), (json.loads(raw) if raw else {}), headers


@pytest.fixture
def context():
    ctx = MagicMock()
    ctx.tenant_id = "t-acme"
    ctx.user_id = "u-1"
    with (
        patch("api.routes.fields.get_current_context", return_value=ctx),
        patch("api.routes.blocks.get_current_context", return_value=ctx),
        patch("api.routes.profiles.get_current_context", return_value=ctx),
    ):
        yield ctx


def _field(field_id: str, name: str, field_type: str, origin: Origin = Origin.TENANT) -> Field:
    return Field(
        field_id=field_id,
        type=field_type,
        origin=origin,
        owner_tenant_id="t-acme" if origin is Origin.TENANT else None,
        display_name=name,
        revision=4,
    )


def _block(
    block_id: str,
    namespace: str,
    *,
    plane: Plane = Plane.ASSET,
    scope: Scope = Scope.ASSET,
    status: BlockStatus = BlockStatus.ACTIVE,
    latest_major: int = 1,
    display_name: str = "",
) -> Block:
    return Block(
        block_id=block_id,
        namespace=namespace,
        plane=plane,
        scope=scope,
        status=status,
        origin=Origin.TENANT,
        owner_tenant_id="t-acme",
        latest_major=latest_major,
        display_name=display_name or namespace,
        revision=7,
    )


def _ids(body: dict, key: str) -> list[str]:
    return [item[key] for item in body["data"]["items"]]


# ---------------------------------------------------------------------------
# GET schemas/fields
# ---------------------------------------------------------------------------


class TestFieldList:
    _FIELDS = [
        _field(_FIELD_B, "beta", "integer"),
        _field(_FIELD_A, "Alpha", "string"),
        _field(_FIELD_C, "gamma", "enum", origin=Origin.SYSTEM),
    ]

    def _get(self, query=None, multi=None):
        with patch("api.routes.fields._repository.list_fields", return_value=list(self._FIELDS)):
            return _resolve(_event("GET", "/schemas/fields", query=query, multi=multi))

    def test_default_order_is_the_repository_order(self, context):
        _status, body, _ = self._get()
        assert _ids(body, "fieldId") == [_FIELD_B, _FIELD_A, _FIELD_C]

    @pytest.mark.parametrize(
        ("sort", "expected"),
        [
            ("displayName", [_FIELD_A, _FIELD_B, _FIELD_C]),
            ("-displayName", [_FIELD_C, _FIELD_B, _FIELD_A]),
            ("fieldId", [_FIELD_A, _FIELD_B, _FIELD_C]),
            ("-fieldId", [_FIELD_C, _FIELD_B, _FIELD_A]),
            ("type", [_FIELD_C, _FIELD_B, _FIELD_A]),
            ("-type", [_FIELD_A, _FIELD_B, _FIELD_C]),
        ],
    )
    def test_sort(self, context, sort, expected):
        """displayName sorts case-insensitively: `Alpha` before `beta`."""
        status, body, _ = self._get({"sort": sort})
        assert status == 200
        assert _ids(body, "fieldId") == expected

    def test_type_is_comma_separated_and_ored(self, context):
        _status, body, _ = self._get({"type": "string,enum"})
        assert set(_ids(body, "fieldId")) == {_FIELD_A, _FIELD_C}

    def test_type_and_origin_are_anded(self, context):
        _status, body, _ = self._get({"type": "string,enum", "origin": "system"})
        assert _ids(body, "fieldId") == [_FIELD_C]

    def test_a_repeated_type_parameter_is_also_accepted(self, context):
        _status, body, _ = self._get(multi={"type": ["string", "integer"]})
        assert set(_ids(body, "fieldId")) == {_FIELD_A, _FIELD_B}

    @pytest.mark.parametrize(
        ("query", "parameter"),
        [
            ({"sort": "createdAt"}, "sort"),
            ({"sort": "-nope"}, "sort"),
            ({"type": "string,strnig"}, "type"),
            ({"origin": "platform"}, "origin"),
        ],
    )
    def test_an_unknown_value_is_422_naming_the_parameter(self, context, query, parameter):
        with patch("api.routes.fields._repository.list_fields") as read:
            status, body, _ = _resolve(_event("GET", "/schemas/fields", query=query))
        assert status == 422
        assert body["error"]["code"] == "SCHEMA_VALIDATION_ERROR"
        message = body["error"]["message"]
        assert parameter in message
        assert "Allowed" in message
        read.assert_not_called()

    def test_filtering_and_sorting_happen_before_the_page_is_sliced(self, context):
        """`sort` applies to the whole read, so page 1 of a sorted listing is the first rows
        of the sorted whole, not a sorted first page."""
        status, body, _ = self._get({"sort": "displayName", "pageSize": "1"})
        assert status == 200
        assert _ids(body, "fieldId") == [_FIELD_A]
        assert body["data"]["pagination"]["hasMore"] is True

    def test_a_catalog_past_the_ceiling_is_422_schema_066_not_a_short_page(self, context):
        with patch(
            "api.routes.fields._repository.list_fields",
            side_effect=CatalogTooLargeError("too many (SCHEMA-066)."),
        ):
            status, body, _ = _resolve(_event("GET", "/schemas/fields"))
        assert status == 422
        assert body["error"]["code"] == "SCHEMA-066"


class TestCursorAndPageSize:
    def test_a_garbage_cursor_is_a_clean_400_without_decoder_internals(self, context):
        with patch("api.routes.fields._repository.list_fields", return_value=[]):
            status, body, _ = _resolve(
                _event("GET", "/schemas/fields", query={"cursor": "garbage"})
            )
        assert 400 <= status < 500
        message = json.dumps(body)
        assert "Invalid cursor" in message
        assert "padding" not in message.lower()
        assert "Invalid pagination cursor" not in message

    @pytest.mark.parametrize("path", ["/schemas/fields", "/schemas/blocks", "/schemas/profiles"])
    def test_page_size_zero_is_refused_on_every_catalog_list(self, context, path):
        with (
            patch("api.routes.fields._repository.list_fields", return_value=[]),
            patch("api.routes.blocks._repository.list_blocks", return_value=[]),
            patch("api.routes.profiles._repository.list_profiles", return_value=[]),
        ):
            status, body, _ = _resolve(_event("GET", path, query={"pageSize": "0"}))
        assert status == 422
        assert "pageSize" in body["error"]["message"]


# ---------------------------------------------------------------------------
# GET schemas/blocks
# ---------------------------------------------------------------------------


class TestBlockList:
    _BLOCKS = [
        _block(_BLOCK_B, "b.lane", plane=Plane.SEGMENT, latest_major=3, display_name="Zed"),
        _block(_BLOCK_A, "a.asset", latest_major=1, display_name="mid"),
        _block(
            _BLOCK_C,
            "entity.person",
            scope=Scope.ENTITY,
            status=BlockStatus.DEPRECATED,
            latest_major=2,
            display_name="Alpha",
        ),
    ]
    _MAJORS = {
        _BLOCK_A: [(1, "active"), (2, "draft")],
        _BLOCK_B: [(1, "deprecated"), (2, "deprecated"), (3, "archived")],
        _BLOCK_C: [(1, "draft")],
    }

    def _get(self, query=None):
        with (
            patch("api.routes.blocks._repository.list_blocks", return_value=list(self._BLOCKS)),
            patch(
                "api.routes.blocks._repository.list_block_version_statuses",
                return_value=self._MAJORS,
            ) as majors,
        ):
            status, body, headers = _resolve(_event("GET", "/schemas/blocks", query=query))
        return status, body, majors

    def test_resolvable_major_is_highest_active_else_deprecated_else_null(self, context):
        _status, body, majors = self._get()
        resolvable = {i["blockId"]: i["resolvableMajor"] for i in body["data"]["items"]}
        assert resolvable == {_BLOCK_A: 1, _BLOCK_B: 2, _BLOCK_C: None}
        majors.assert_called_once()  # one read for the listing, not one per block

    @pytest.mark.parametrize(
        ("sort", "expected"),
        [
            ("namespace", [_BLOCK_A, _BLOCK_B, _BLOCK_C]),
            ("-namespace", [_BLOCK_C, _BLOCK_B, _BLOCK_A]),
            ("displayName", [_BLOCK_C, _BLOCK_A, _BLOCK_B]),
            ("status", [_BLOCK_A, _BLOCK_B, _BLOCK_C]),
            ("-status", [_BLOCK_C, _BLOCK_A, _BLOCK_B]),
            ("latestMajor", [_BLOCK_A, _BLOCK_C, _BLOCK_B]),
            ("-latestMajor", [_BLOCK_B, _BLOCK_C, _BLOCK_A]),
        ],
    )
    def test_sort(self, context, sort, expected):
        status, body, _ = self._get({"sort": sort})
        assert status == 200
        assert _ids(body, "blockId") == expected

    def test_plane_and_scope_are_multi_valued_and_anded(self, context):
        _status, body, _ = self._get({"plane": "asset,segment"})
        assert len(body["data"]["items"]) == 3
        _status, body, _ = self._get({"plane": "asset", "scope": "entity,collection"})
        assert _ids(body, "blockId") == [_BLOCK_C]

    def test_several_statuses_are_ored(self, context):
        _status, body, _ = self._get({"status": "deprecated,archived"})
        assert _ids(body, "blockId") == [_BLOCK_C]

    def test_a_single_status_is_still_pushed_into_the_repository(self, context):
        with (
            patch("api.routes.blocks._repository.list_blocks", return_value=[]) as read,
            patch("api.routes.blocks._repository.list_block_version_statuses", return_value={}),
        ):
            _resolve(_event("GET", "/schemas/blocks", query={"status": "active"}))
        assert read.call_args.kwargs["status"] == "active"

    @pytest.mark.parametrize(
        ("query", "parameter"),
        [
            ({"plane": "whole"}, "plane"),
            ({"scope": "assets"}, "scope"),
            ({"status": "draft"}, "status"),
            ({"origin": "nope"}, "origin"),
            ({"sort": "updatedAt"}, "sort"),
        ],
    )
    def test_an_unknown_value_is_422(self, context, query, parameter):
        status, body, _ = self._get(query)
        assert status == 422
        assert body["error"]["code"] == "SCHEMA_VALIDATION_ERROR"
        assert parameter in body["error"]["message"]

    def test_get_one_block_carries_resolvable_major_and_an_etag(self, context):
        from domain.records import BlockVersion

        block = self._BLOCKS[1]
        with (
            patch("api.routes.blocks._repository.get_block", return_value=block),
            patch(
                "api.routes.blocks._repository.list_block_versions",
                return_value=[
                    BlockVersion(block_id=_BLOCK_A, major=1, status=VersionStatus.DEPRECATED),
                    BlockVersion(block_id=_BLOCK_A, major=2, status=VersionStatus.ACTIVE),
                    BlockVersion(block_id=_BLOCK_A, major=3, status=VersionStatus.DRAFT),
                ],
            ),
        ):
            status, body, headers = _resolve(_event("GET", f"/schemas/blocks/{_BLOCK_A}"))
        assert status == 200
        assert body["data"]["resolvableMajor"] == 2
        assert headers.get("ETag")


# ---------------------------------------------------------------------------
# GET schemas/profiles
# ---------------------------------------------------------------------------


def _profile(profile_id: str, name: str, axis_value: str, axis_id: str = "axs-1"):
    profile = SchemaProfile(
        profile_id=profile_id,
        display_name=name,
        axis_id=axis_id,
        axis_value=axis_value,
        origin=Origin.TENANT,
        owner_tenant_id="t-acme",
    )
    object.__setattr__(profile, "mounts", [])
    return profile


class TestProfileList:
    _PROFILES = [
        _profile("prf-b", "Video", "video"),
        _profile("prf-a", "audio files", "audio"),
        _profile("prf-c", "Image", "still", axis_id="axs-2"),
    ]

    def _get(self, query=None):
        with patch(
            "api.routes.profiles._repository.list_profiles", return_value=list(self._PROFILES)
        ):
            return _resolve(_event("GET", "/schemas/profiles", query=query))

    @pytest.mark.parametrize(
        ("search", "expected"),
        [("VID", ["prf-b"]), ("prf-a", ["prf-a"]), ("still", ["prf-c"]), ("o", ["prf-b", "prf-a"])],
    )
    def test_search_matches_name_id_or_axis_value_case_insensitively(
        self, context, search, expected
    ):
        _status, body, _ = self._get({"search": search})
        assert _ids(body, "profileId") == expected

    @pytest.mark.parametrize(
        ("sort", "expected"),
        [
            ("displayName", ["prf-a", "prf-c", "prf-b"]),
            ("-displayName", ["prf-b", "prf-c", "prf-a"]),
            ("profileId", ["prf-a", "prf-b", "prf-c"]),
            ("-profileId", ["prf-c", "prf-b", "prf-a"]),
        ],
    )
    def test_sort(self, context, sort, expected):
        _status, body, _ = self._get({"sort": sort})
        assert _ids(body, "profileId") == expected

    def test_axis_id_and_search_combine(self, context):
        _status, body, _ = self._get({"axisId": "axs-1", "search": "i"})
        assert _ids(body, "profileId") == ["prf-b", "prf-a"]

    def test_an_unknown_sort_key_is_422(self, context):
        status, body, _ = self._get({"sort": "revision"})
        assert status == 422
        assert "sort" in body["error"]["message"]


# ---------------------------------------------------------------------------
# C-8 — optional If-Match on PATCH block and PATCH field
# ---------------------------------------------------------------------------


class TestPatchBlockIfMatch:
    def _block(self) -> Block:
        return _block(_BLOCK_A, "a.asset")

    def _etag(self, block: Block) -> str:
        from api.routes.blocks import _serialize

        return compute_etag(_serialize(block))

    def test_without_if_match_the_write_is_unconditional(self, context):
        block = self._block()
        with (
            patch("api.routes.blocks._repository.get_block", return_value=block),
            patch(
                "api.routes.blocks._repository.put_block", side_effect=lambda t, b, **k: b
            ) as put,
        ):
            status, _, headers = _resolve(
                _event("PATCH", f"/schemas/blocks/{_BLOCK_A}", body={"description": "x"})
            )
        assert status == 200
        assert "expected_revision" not in put.call_args.kwargs
        assert headers.get("ETag")

    def test_a_matching_if_match_conditions_the_write_on_the_revision_read(self, context):
        block = self._block()
        with (
            patch("api.routes.blocks._repository.get_block", return_value=block),
            patch(
                "api.routes.blocks._repository.put_block", side_effect=lambda t, b, **k: b
            ) as put,
        ):
            status, _, _ = _resolve(
                _event(
                    "PATCH",
                    f"/schemas/blocks/{_BLOCK_A}",
                    body={"description": "x"},
                    headers={"If-Match": self._etag(block)},
                )
            )
        assert status == 200
        assert put.call_args.kwargs["expected_revision"] == 7

    def test_a_rename_with_if_match_passes_the_revision_too(self, context):
        block = self._block()
        with (
            patch("api.routes.blocks._repository.get_block", return_value=block),
            patch(
                "api.routes.blocks._repository.rename_block",
                side_effect=lambda t, b, name, **k: b.model_copy(update={"display_name": name}),
            ) as rename,
        ):
            status, _, _ = _resolve(
                _event(
                    "PATCH",
                    f"/schemas/blocks/{_BLOCK_A}",
                    body={"displayName": "New"},
                    headers={"If-Match": self._etag(block)},
                )
            )
        assert status == 200
        assert rename.call_args.kwargs["expected_revision"] == 7

    def test_a_stale_if_match_is_412_and_nothing_is_written(self, context):
        with (
            patch("api.routes.blocks._repository.get_block", return_value=self._block()),
            patch("api.routes.blocks._repository.put_block") as put,
        ):
            status, body, _ = _resolve(
                _event(
                    "PATCH",
                    f"/schemas/blocks/{_BLOCK_A}",
                    body={"description": "x"},
                    headers={"If-Match": '"0000000000000000000000000000000a"'},
                )
            )
        assert status == 412
        assert body["error"]["code"] == "SCHEMA-060"
        put.assert_not_called()

    def test_losing_the_conditional_write_is_412(self, context):
        """The compare passed, then someone else wrote before us: the repository's
        condition fails and the caller gets 412, not a silent overwrite."""
        block = self._block()
        with (
            patch("api.routes.blocks._repository.get_block", return_value=block),
            patch(
                "api.routes.blocks._repository.put_block",
                side_effect=StalePreconditionError("Block changed (SCHEMA-060)."),
            ),
        ):
            status, body, _ = _resolve(
                _event(
                    "PATCH",
                    f"/schemas/blocks/{_BLOCK_A}",
                    body={"description": "x"},
                    headers={"If-Match": self._etag(block)},
                )
            )
        assert status == 412
        assert body["error"]["code"] == "SCHEMA-060"


class TestPatchFieldIfMatch:
    def _field(self) -> Field:
        return _field(_FIELD_A, "Alpha", "string")

    def _etag(self, field: Field) -> str:
        from api.routes.fields import _serialize

        return compute_etag(_serialize(field))

    def test_get_returns_the_etag(self, context):
        field = self._field()
        with patch("api.routes.fields._repository.get_field", return_value=field):
            status, _, headers = _resolve(_event("GET", f"/schemas/fields/{_FIELD_A}"))
        assert status == 200
        assert headers.get("ETag") == self._etag(field)

    def test_without_if_match_the_write_is_unconditional(self, context):
        with (
            patch("api.routes.fields._repository.get_field", return_value=self._field()),
            patch(
                "api.routes.fields._repository.put_field", side_effect=lambda t, f, **k: f
            ) as put,
        ):
            status, _, _ = _resolve(
                _event("PATCH", f"/schemas/fields/{_FIELD_A}", body={"description": "x"})
            )
        assert status == 200
        assert "expected_revision" not in put.call_args.kwargs

    def test_a_matching_if_match_conditions_the_write(self, context):
        field = self._field()
        with (
            patch("api.routes.fields._repository.get_field", return_value=field),
            patch(
                "api.routes.fields._repository.put_field", side_effect=lambda t, f, **k: f
            ) as put,
        ):
            status, _, _ = _resolve(
                _event(
                    "PATCH",
                    f"/schemas/fields/{_FIELD_A}",
                    body={"description": "x"},
                    headers={"If-Match": self._etag(field)},
                )
            )
        assert status == 200
        assert put.call_args.kwargs["expected_revision"] == 4

    def test_a_stale_if_match_is_412(self, context):
        with (
            patch("api.routes.fields._repository.get_field", return_value=self._field()),
            patch("api.routes.fields._repository.put_field") as put,
        ):
            status, body, _ = _resolve(
                _event(
                    "PATCH",
                    f"/schemas/fields/{_FIELD_A}",
                    body={"description": "x"},
                    headers={"If-Match": '"0000000000000000000000000000000a"'},
                )
            )
        assert status == 412
        assert body["error"]["code"] == "SCHEMA-060"
        put.assert_not_called()


class TestMountWriteLosingTheRaceIs412:
    def test_a_commit_that_loses_its_condition_is_412(self, context):
        """The route-level half of the QA reproduction: the compare passes for both writers,
        and the second one's transaction is refused."""
        from api.routes.profiles import _profile_etag
        from domain.records import BlockFieldReference, BlockVersion

        profile = _profile("prf-3f2504e0-4f89-41d3-9a0c-0305e82c3301", "Video", "video")
        block = _block(_BLOCK_A, "a.asset")
        with (
            patch("api.routes.profiles._repository.get_profile", return_value=profile),
            patch("api.routes.profiles._repository.get_block", return_value=block),
            patch(
                "api.routes.profiles._repository.get_block_version",
                return_value=BlockVersion(
                    block_id=_BLOCK_A,
                    major=1,
                    status=VersionStatus.ACTIVE,
                    fields=[BlockFieldReference(field_id=_FIELD_A, name="x")],
                ),
            ),
            patch("api.routes.profiles._repository.get_axis", return_value=None),
            # The co-occurrence read (SCHEMA-051): no other profile to collide with.
            patch("api.routes.profiles._repository.list_profiles", return_value=[]),
            patch("api.routes.profiles._repository.list_axes", return_value=[]),
            patch(
                "api.routes.profiles._repository.commit_profile_change",
                side_effect=StalePreconditionError("Profile changed (SCHEMA-060)."),
            ) as commit,
        ):
            status, body, _ = _resolve(
                _event(
                    "POST",
                    f"/schemas/profiles/{profile.profile_id}/mounts",
                    body={
                        "blockId": _BLOCK_A,
                        "major": 1,
                        "path": "a",
                        "cardinality": "one",
                    },
                    headers={"If-Match": _profile_etag(profile, [])},
                )
            )
        assert status == 412
        assert body["error"]["code"] == "SCHEMA-060"
        assert commit.call_args.kwargs["expected_revision"] == profile.revision
        assert len(commit.call_args.kwargs["create_mounts"]) == 1


class TestBlockConfigWriteIsConditional:
    def test_the_put_is_conditioned_on_the_revision_the_etag_was_checked_against(self, context):
        from api.routes.blocks import _serialize_config
        from domain.records import BlockConfig

        config = BlockConfig(revision=5)
        with (
            patch("api.routes.blocks._repository.get_block", return_value=_block(_BLOCK_A, "a")),
            patch("api.routes.blocks._repository.get_block_config", return_value=config) as read,
            patch(
                "api.routes.blocks._repository.put_block_config",
                side_effect=lambda t, b, c, **_k: c,
            ) as put,
        ):
            status, _, _ = _resolve(
                _event(
                    "PATCH",
                    f"/schemas/blocks/{_BLOCK_A}/config",
                    body={"aliasPolicy": "x"},
                    headers={"If-Match": compute_etag(_serialize_config(config))},
                )
            )
        assert status == 200
        assert read.call_args.kwargs["consistent"] is True
        assert put.call_args.kwargs["expected_revision"] == 5

    def test_losing_the_conditional_write_is_412(self, context):
        from api.routes.blocks import _serialize_config
        from domain.records import BlockConfig

        with (
            patch("api.routes.blocks._repository.get_block", return_value=_block(_BLOCK_A, "a")),
            patch("api.routes.blocks._repository.get_block_config", return_value=None),
            patch(
                "api.routes.blocks._repository.put_block_config",
                side_effect=StalePreconditionError("config changed (SCHEMA-060)."),
            ),
        ):
            status, body, _ = _resolve(
                _event(
                    "PATCH",
                    f"/schemas/blocks/{_BLOCK_A}/config",
                    body={"aliasPolicy": "x"},
                    headers={"If-Match": compute_etag(_serialize_config(BlockConfig()))},
                )
            )
        assert status == 412
        assert body["error"]["code"] == "SCHEMA-060"
