"""The draft flow end to end, against moto with the real repository.

A block has one draft. It is created from the live row of a major, replaced under
``If-Match``, previewed, published or dropped. Publish picks the bump; a minor or patch
supersedes the previous live row of its major in the same transaction, and two publishes of
one major cannot both win. Every published row stays as it was written.
"""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import MagicMock, patch

import boto3
import pytest
from api.app import app
from domain.live_version import live_version
from domain.records import Block, Capability, Field
from domain.vocabulary import BlockStatus, Origin, Plane, Scope, VersionStatus
from infra.record_repository import RecordRepository
from moto import mock_aws

TABLE = "test-schema-table"
OUTBOX = "test-schema-outbox"
TENANT = "t-acme"
_BLOCK = "blk-3f2504e0-4f89-41d3-9a0c-0305e82c3301"
_TITLE = "fld-9f2504e0-4f89-41d3-9a0c-0305e82c3302"
_SUMMARY = "fld-af2504e0-4f89-41d3-9a0c-0305e82c3303"
_COUNT = "fld-bf2504e0-4f89-41d3-9a0c-0305e82c3304"


def _create_tables(dynamodb: Any) -> None:
    gsi = [
        {
            "IndexName": name,
            "KeySchema": [
                {"AttributeName": f"{name}PK", "KeyType": "HASH"},
                {"AttributeName": f"{name}SK", "KeyType": "RANGE"},
            ],
            "Projection": {"ProjectionType": "ALL"},
        }
        for name in ("GSI1", "GSI2")
    ]
    dynamodb.create_table(
        TableName=TABLE,
        KeySchema=[
            {"AttributeName": "PK", "KeyType": "HASH"},
            {"AttributeName": "SK", "KeyType": "RANGE"},
        ],
        AttributeDefinitions=[
            {"AttributeName": a, "AttributeType": "S"}
            for a in ("PK", "SK", "GSI1PK", "GSI1SK", "GSI2PK", "GSI2SK")
        ],
        GlobalSecondaryIndexes=gsi,
        BillingMode="PAY_PER_REQUEST",
    )
    dynamodb.create_table(
        TableName=OUTBOX,
        KeySchema=[
            {"AttributeName": "PK", "KeyType": "HASH"},
            {"AttributeName": "SK", "KeyType": "RANGE"},
        ],
        AttributeDefinitions=[
            {"AttributeName": "PK", "AttributeType": "S"},
            {"AttributeName": "SK", "AttributeType": "S"},
        ],
        BillingMode="PAY_PER_REQUEST",
    )


@pytest.fixture
def repo(monkeypatch):
    monkeypatch.setenv("OUTBOX_TABLE_NAME", OUTBOX)
    import shared_utilities.outbox as outbox_mod

    with mock_aws():
        dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
        _create_tables(dynamodb)
        monkeypatch.setattr(outbox_mod, "_table_resource", {})
        repository = RecordRepository(table_name=TABLE, dynamodb_resource=dynamodb)
        with (
            patch("api.routes.block_versions._repository", repository),
            patch("shared_utilities.outbox.publish_prepared", return_value=[True]),
        ):
            _seed(repository)
            yield repository


@pytest.fixture(autouse=True)
def context():
    ctx = MagicMock()
    ctx.tenant_id = TENANT
    ctx.user_id = "u-1"
    with patch("api.routes.block_versions.get_current_context", return_value=ctx):
        yield ctx


def _field(field_id: str, type_: str = "string") -> Field:
    return Field(
        field_id=field_id,
        type=type_,
        origin=Origin.TENANT,
        owner_tenant_id=TENANT,
        display_name=field_id[-4:],
        capability_floor=Capability(searchable=True),
    )


def _seed(repo: RecordRepository) -> None:
    repo.put_field(TENANT, _field(_TITLE))
    repo.put_field(TENANT, _field(_SUMMARY))
    repo.put_field(TENANT, _field(_COUNT, "integer"))
    repo.put_block(
        TENANT,
        Block(
            block_id=_BLOCK,
            namespace="acme.editorial",
            scope=Scope.ASSET,
            plane=Plane.ASSET,
            origin=Origin.TENANT,
            owner_tenant_id=TENANT,
            status=BlockStatus.ACTIVE,
        ),
    )


def _call(
    method: str, suffix: str, body: dict | None = None, headers: dict | None = None
) -> tuple[int, dict, dict]:
    path = f"/schemas/blocks/{_BLOCK}{suffix}"
    event = {
        "httpMethod": method,
        "path": path,
        "resource": path,
        "headers": {"Content-Type": "application/json", **(headers or {})},
        "queryStringParameters": {},
        "pathParameters": None,
        "body": json.dumps(body) if body is not None else None,
        "isBase64Encoded": False,
        "requestContext": {"stage": "test", "requestId": "r", "httpMethod": method, "path": path},
        "stageVariables": None,
    }
    result = app.resolve(event, MagicMock())
    raw = result.get("body") or ""
    response_headers = {
        k.lower(): v for k, v in (result.get("multiValueHeaders") or {}).items()
    } | {k.lower(): v for k, v in (result.get("headers") or {}).items()}
    return result["statusCode"], (json.loads(raw) if raw else {}), response_headers


def _etag(headers: dict) -> str:
    value = headers["etag"]
    return value[0] if isinstance(value, list) else value


def _ref(field_id: str, name: str, **extra: Any) -> dict[str, Any]:
    return {"fieldId": field_id, "name": name, **extra}


_V1 = [_ref(_TITLE, "title", required=True), _ref(_SUMMARY, "summary")]


def _publish_first(content: list[dict] | None = None) -> dict:
    status, body, _ = _call("POST", "/draft", {"fields": content or _V1})
    assert status == 201, body
    status, body, _ = _call("POST", "/draft/publish")
    assert status == 200, body
    return body["data"]


def _draft_and_publish(fields: list[dict], **content: Any) -> tuple[int, dict]:
    status, body, headers = _call("POST", "/draft")
    assert status == 201, body
    status, body, _ = _call(
        "PUT", "/draft", {"fields": fields, **content}, {"If-Match": _etag(headers)}
    )
    assert status == 200, body
    status, body, _ = _call("POST", "/draft/publish")
    return status, body


# -- the draft ---------------------------------------------------------------------------------


def test_create_read_replace_and_drop(repo) -> None:
    status, body, headers = _call("POST", "/draft", {"fields": _V1})
    assert status == 201, body
    assert body["data"]["status"] == "draft"
    assert body["data"]["version"] is None

    status, body, read_headers = _call("GET", "/draft")
    assert status == 200
    assert _etag(read_headers) == _etag(headers)

    status, body, put_headers = _call(
        "PUT", "/draft", {"fields": [_ref(_TITLE, "title")]}, {"If-Match": _etag(headers)}
    )
    assert status == 200, body
    assert [f["name"] for f in body["data"]["fields"]] == ["title"]
    assert _etag(put_headers) != _etag(headers)

    status, _, _ = _call("DELETE", "/draft")
    assert status == 204
    assert _call("GET", "/draft")[0] == 404
    assert _call("DELETE", "/draft")[0] == 404


def test_a_second_draft_is_schema_021(repo) -> None:
    assert _call("POST", "/draft", {"fields": _V1})[0] == 201
    status, body, _ = _call("POST", "/draft", {"fields": _V1})
    assert status == 409
    assert body["error"]["code"] == "SCHEMA-021"


def test_a_replace_needs_a_current_if_match(repo) -> None:
    _, _, headers = _call("POST", "/draft", {"fields": _V1})
    body = {"fields": [_ref(_TITLE, "title")]}
    status, missing, _ = _call("PUT", "/draft", body)
    assert status == 428, missing
    assert _call("PUT", "/draft", body, {"If-Match": _etag(headers)})[0] == 200
    status, stale, _ = _call("PUT", "/draft", body, {"If-Match": _etag(headers)})
    assert status == 412, stale


def test_a_draft_is_not_a_version(repo) -> None:
    _call("POST", "/draft", {"fields": _V1})
    status, body, _ = _call("GET", "/versions")
    assert status == 200
    assert body["data"]["items"] == []


# -- preview and publish -------------------------------------------------------------------------


def test_the_first_publish_is_1_0_0(repo) -> None:
    data = _publish_first()
    assert data["bump"] == "major"
    assert data["version"]["version"] == "1.0.0"
    assert (data["version"]["major"], data["version"]["minor"], data["version"]["patch"]) == (
        1,
        0,
        0,
    )
    assert repo.get_draft(TENANT, _BLOCK) is None
    block = repo.get_block(TENANT, _BLOCK)
    assert block.latest_major == 1
    assert block.publish_seq == 1


def test_preview_equals_publish_and_writes_nothing(repo) -> None:
    _publish_first()
    _, _, headers = _call("POST", "/draft")
    _call(
        "PUT",
        "/draft",
        {"fields": [*_V1, _ref(_COUNT, "count")]},
        {"If-Match": _etag(headers)},
    )
    status, preview, _ = _call("POST", "/draft/preview")
    assert status == 200, preview
    assert preview["data"]["bump"] == "minor"
    assert preview["data"]["version"] == "1.1.0"
    assert preview["data"]["baseVersion"] == "1.0.0"
    assert [c["kind"] for c in preview["data"]["changes"]] == ["optional_field_added"]
    assert repo.get_block_version(TENANT, _BLOCK, 1, 1, 0) is None
    assert repo.get_draft(TENANT, _BLOCK) is not None

    status, published, _ = _call("POST", "/draft/publish")
    assert status == 200, published
    assert published["data"]["bump"] == preview["data"]["bump"]
    assert published["data"]["version"]["version"] == preview["data"]["version"]
    assert published["data"]["changes"] == preview["data"]["changes"]


def test_a_minor_supersedes_the_previous_row_of_its_major(repo) -> None:
    first = _publish_first()
    status, body = _draft_and_publish([*_V1, _ref(_COUNT, "count")])
    assert status == 200, body
    assert body["data"]["version"]["version"] == "1.1.0"

    old = repo.get_block_version(TENANT, _BLOCK, 1, 0, 0)
    assert old.status is VersionStatus.SUPERSEDED
    # Status is the only thing that changed on the old row.
    assert old.content_hash == first["version"]["contentHash"]
    assert [r.name for r in old.fields] == ["title", "summary"]
    assert body["data"]["version"]["contentHash"] != old.content_hash

    live = repo.get_block_version(TENANT, _BLOCK, 1)
    assert (live.major, live.minor, live.patch) == (1, 1, 0)
    assert live.status is VersionStatus.ACTIVE
    block = repo.get_block(TENANT, _BLOCK)
    assert block.latest_major == 1
    assert block.publish_seq == 2


def _make_per_file(repo: RecordRepository) -> None:
    """Re-save the seeded block with scope ``representation``: only such a block takes a tag."""
    block = repo.get_block(TENANT, _BLOCK)
    repo.put_block(TENANT, block.model_copy(update={"scope": Scope.REPRESENTATION}))


def test_a_patch_is_the_next_patch_of_the_major(repo) -> None:
    _make_per_file(repo)
    _publish_first()
    status, body = _draft_and_publish(
        [
            _ref(_TITLE, "title", required=True, sourceTag="xmp:Title"),
            _ref(_SUMMARY, "summary"),
        ]
    )
    assert status == 200, body
    assert body["data"]["bump"] == "patch"
    assert body["data"]["version"]["version"] == "1.0.1"
    assert body["data"]["version"]["fields"][0]["sourceTag"] == "xmp:Title"


def test_a_malformed_source_tag_is_refused_with_schema_076(repo) -> None:
    _make_per_file(repo)
    status, body, _ = _call(
        "POST", "/draft", {"fields": [_ref(_TITLE, "title", sourceTag="XMP Title")]}
    )
    assert status == 422, body
    assert "SCHEMA-076" in json.dumps(body)
    assert _call("GET", "/draft")[0] == 404


def test_a_source_tag_on_an_asset_block_is_refused_with_schema_076(repo) -> None:
    status, body, _ = _call(
        "POST", "/draft", {"fields": [_ref(_TITLE, "title", sourceTag="xmp:Title")]}
    )
    assert status == 422, body
    assert "SCHEMA-076" in json.dumps(body)


def test_a_major_starts_a_new_line_and_leaves_the_old_one_live(repo) -> None:
    _publish_first()
    status, body = _draft_and_publish([_ref(_TITLE, "title", required=True)])
    assert status == 200, body
    assert body["data"]["bump"] == "major"
    assert body["data"]["version"]["version"] == "2.0.0"
    assert repo.get_block_version(TENANT, _BLOCK, 1).status is VersionStatus.ACTIVE
    assert repo.get_block(TENANT, _BLOCK).latest_major == 2


def test_an_unchanged_draft_is_schema_072(repo) -> None:
    _publish_first()
    assert _call("POST", "/draft")[0] == 201
    status, body, _ = _call("POST", "/draft/publish")
    assert status == 422
    assert body["error"]["code"] == "SCHEMA-072"


def test_a_minor_cannot_retype_a_path(repo) -> None:
    """SCHEMA-065 is checked against every earlier row, the same major's included."""
    _publish_first()
    status, body = _draft_and_publish([*_V1, _ref(_COUNT, "count")])  # 1.1.0 adds count:integer
    assert status == 200
    # 1.2.0 would add `count` again under another field of a different type.
    repo.put_field(TENANT, _field("fld-cf2504e0-4f89-41d3-9a0c-0305e82c3305", "string"))
    status, body = _draft_and_publish(
        [
            _ref(_TITLE, "title", required=True),
            _ref(_SUMMARY, "summary"),
            _ref("fld-cf2504e0-4f89-41d3-9a0c-0305e82c3305", "count"),
        ]
    )
    assert status == 422, body
    assert body["error"]["code"] == "SCHEMA-065"


def test_two_publishes_of_one_major_cannot_both_win(repo) -> None:
    """The loser of a race on the same major gets SCHEMA-063 and writes nothing."""
    _publish_first()
    _, _, headers = _call("POST", "/draft")
    _call("PUT", "/draft", {"fields": [*_V1, _ref(_COUNT, "count")]}, {"If-Match": _etag(headers)})
    stale_block = repo.get_block(TENANT, _BLOCK)
    stale_draft = repo.get_draft(TENANT, _BLOCK)
    stale_rows = repo.list_block_versions(TENANT, _BLOCK)
    assert _call("POST", "/draft/publish")[0] == 200
    # A second request that read the block, its rows and the draft before the first one
    # committed.
    repo.put_draft(TENANT, stale_draft.model_copy(update={"revision": 0}), expect_new=True)
    with (
        patch.object(repo, "get_block", return_value=stale_block),
        patch.object(repo, "list_block_versions", return_value=stale_rows),
    ):
        status, body, _ = _call("POST", "/draft/publish")
    assert status == 409, body
    assert body["error"]["code"] == "SCHEMA-063"
    rows = repo.list_block_versions(TENANT, _BLOCK)
    assert [(r.major, r.minor, r.patch, str(r.status)) for r in rows] == [
        (1, 0, 0, "superseded"),
        (1, 1, 0, "active"),
    ]


def test_the_supersede_is_conditional_on_the_old_rows_hash(repo) -> None:
    """Even with the block counter in step, a changed live row stops the publish."""
    _publish_first()
    _, _, headers = _call("POST", "/draft")
    _call("PUT", "/draft", {"fields": [*_V1, _ref(_COUNT, "count")]}, {"If-Match": _etag(headers)})
    live = repo.get_block_version(TENANT, _BLOCK, 1)
    repo.put_block_version(TENANT, live.model_copy(update={"content_hash": "sha256:other"}))
    with patch.object(repo, "list_block_versions", return_value=[live]):
        status, body, _ = _call("POST", "/draft/publish")
    assert status == 409, body
    assert body["error"]["code"] == "SCHEMA-063"
    assert repo.get_block_version(TENANT, _BLOCK, 1, 1, 0) is None


def test_the_event_carries_the_full_version_and_publish_seq(repo) -> None:
    _publish_first()
    from infra.events import record as real_record

    with patch("api.routes.block_versions.record_event", side_effect=real_record) as record:
        _draft_and_publish([*_V1, _ref(_COUNT, "count")])
    (event,) = [c.args[0] for c in record.call_args_list]
    assert (event.version, event.major, event.minor, event.patch) == ("1.1.0", 1, 1, 0)
    assert event.publish_seq == 2


# -- reading versions ----------------------------------------------------------------------------


def test_a_route_names_a_major_or_a_full_version(repo) -> None:
    _publish_first()
    _draft_and_publish([*_V1, _ref(_COUNT, "count")])
    status, body, _ = _call("GET", "/versions/1")
    assert status == 200
    assert body["data"]["version"] == "1.1.0"
    status, body, _ = _call("GET", "/versions/1.0.0")
    assert status == 200
    assert body["data"]["status"] == "superseded"
    status, body, _ = _call("GET", "/versions/1.0.0/artifact")
    assert status == 200
    assert body["data"]["resolvedVersion"] == "1.0.0"
    status, body, _ = _call("GET", "/versions")
    assert [item["version"] for item in body["data"]["items"]] == ["1.0.0", "1.1.0"]
    assert _call("GET", "/versions/1.2")[0] == 422


def test_live_version_over_active_deprecated_archived_and_superseded(repo) -> None:
    _publish_first()
    _draft_and_publish([*_V1, _ref(_COUNT, "count")])  # 1.1.0
    _draft_and_publish([_ref(_TITLE, "title", required=True)])  # 2.0.0
    rows = repo.list_block_versions(TENANT, _BLOCK)
    assert (live_version(rows).major, live_version(rows).minor) == (2, 0)
    assert live_version(rows, 1).minor == 1

    assert _call("POST", "/versions/2/deprecate")[0] == 200
    rows = repo.list_block_versions(TENANT, _BLOCK)
    # An active major wins over a higher deprecated one.
    assert live_version(rows).major == 1
    assert repo.get_block_version(TENANT, _BLOCK, 2).status is VersionStatus.DEPRECATED

    assert _call("POST", "/versions/2/archive")[0] == 200
    rows = repo.list_block_versions(TENANT, _BLOCK)
    assert live_version(rows, 2) is None
    assert live_version(rows).major == 1
    # The superseded row of major 1 never resolves.
    assert live_version(rows, 1).minor == 1


def test_deprecate_and_archive_act_on_the_live_row(repo) -> None:
    _publish_first()
    _draft_and_publish([*_V1, _ref(_COUNT, "count")])
    status, body, _ = _call("POST", "/versions/1/deprecate")
    assert status == 200, body
    assert body["data"]["version"] == "1.1.0"
    assert repo.get_block_version(TENANT, _BLOCK, 1, 0, 0).status is VersionStatus.SUPERSEDED
    status, body, _ = _call("POST", "/versions/1/archive")
    assert status == 409
    assert body["error"]["code"] == "SCHEMA-073"
    status, body, _ = _call("POST", "/versions/1/archive", {"confirm": True})
    assert status == 200, body
    assert body["data"]["status"] == "archived"


def test_a_draft_cannot_start_from_a_deprecated_major(repo) -> None:
    _publish_first()
    _call("POST", "/versions/1/deprecate")
    status, body, _ = _call("POST", "/draft", {"baseMajor": 1})
    assert status == 409
    assert body["error"]["code"] == "SCHEMA-074"


# -- the template import flow --------------------------------------------------------------------


def _template_import(fields: list[dict]) -> tuple[int, dict]:
    """What the templates schema destination sends: drop a leftover draft, write the body as
    a new draft, publish."""
    _call("DELETE", "/draft")
    status, body, _ = _call("POST", "/draft", {"fields": fields})
    assert status == 201, body
    status, body, _ = _call("POST", "/draft/publish")
    return status, body


def test_a_reimport_with_an_added_optional_field_is_a_minor_of_the_same_major(repo) -> None:
    assert _template_import(_V1)[1]["data"]["version"]["version"] == "1.0.0"
    status, body = _template_import([*_V1, _ref(_COUNT, "count")])
    assert status == 200, body
    assert body["data"]["version"]["version"] == "1.1.0"


def test_a_reimport_with_a_removed_field_is_a_new_major(repo) -> None:
    _template_import(_V1)
    status, body = _template_import([_V1[0]])
    assert status == 200, body
    assert body["data"]["version"]["version"] == "2.0.0"


def test_a_reimport_of_an_unchanged_body_publishes_nothing(repo) -> None:
    _template_import(_V1)
    status, body = _template_import(_V1)
    assert status == 422
    assert body["error"]["code"] == "SCHEMA-072"
    assert [r.version for r in repo.list_block_versions(TENANT, _BLOCK)] == ["1.0.0"]
