"""``POST /v1/schemas/reframe-crop-lanes`` — ensure the crop lane for a ratio exists.

Seeded preset lanes answer ``200 created: false``. A custom ratio creates a tenant lane
with exactly the seeded fields, published at major 1, and answers ``201``; a second call,
or one that loses the namespace race, answers ``200`` with the existing lane.
"""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

# Registration order is owned by ``tests/schema/conftest.py``.
from api.app import app
from domain.catalog import REFRAME_CROP_FIELD_NAMES, field_by_name
from domain.records import Block, Field
from domain.reframe_crop import crop_lane_namespace, normalize_ratio_key, plan_name_slug
from domain.vocabulary import BlockStatus, Origin, Plane, Scope, VersionStatus

from permissions import ROUTE_PERMISSIONS

_PATH = "/schemas/reframe-crop-lanes"
_MOD = "api.routes.block_versions"


def _event(body: dict) -> dict[str, Any]:
    return {
        "httpMethod": "POST",
        "path": _PATH,
        "resource": _PATH,
        "headers": {"Content-Type": "application/json"},
        "queryStringParameters": {},
        "pathParameters": None,
        "body": json.dumps(body),
        "isBase64Encoded": False,
        "requestContext": {
            "stage": "test",
            "requestId": "req-1",
            "identity": {"sourceIp": "127.0.0.1"},
            "httpMethod": "POST",
            "path": _PATH,
            "resourcePath": _PATH,
        },
        "stageVariables": None,
    }


def _call(body: dict) -> tuple[int, dict]:
    result = app.resolve(_event(body), MagicMock())
    raw = result.get("body") or "{}"
    payload = json.loads(raw)
    return result.get("statusCode", 200), payload.get("data", payload)


def _field(name: str) -> Field:
    return Field(
        field_id=field_by_name(name).field_id,
        type=field_by_name(name).field_type,
        origin=Origin.SYSTEM,
        display_name=name,
    )


def _block(namespace: str, *, origin: Origin = Origin.SYSTEM) -> Block:
    return Block(
        block_id="blk-11111111-1111-4111-8111-111111111111",
        namespace=namespace,
        plane=Plane.SEGMENT,
        scope=Scope.ASSET,
        origin=origin,
        owner_tenant_id=None if origin is Origin.SYSTEM else "t-acme",
        status=BlockStatus.ACTIVE,
        latest_major=1,
    )


@pytest.fixture
def context():
    ctx = MagicMock()
    ctx.tenant_id = "t-acme"
    ctx.user_id = "u-1"
    with patch(f"{_MOD}.get_current_context", return_value=ctx):
        yield ctx


@pytest.fixture
def repo():
    with (
        patch(f"{_MOD}._repository.get_block_by_namespace") as get_ns,
        patch(f"{_MOD}._repository.get_field", side_effect=lambda t, fid: _field(_name(fid))),
        patch(f"{_MOD}._repository.claim_namespace") as claim,
        patch(f"{_MOD}._repository.create_block", side_effect=lambda t, b: b) as create,
        patch(f"{_MOD}._repository.put_draft", side_effect=lambda t, v, **k: v) as draft,
        patch(f"{_MOD}._repository.list_block_versions", return_value=[]),
        patch(f"{_MOD}._repository.list_blocks", return_value=[]),
        patch(f"{_MOD}._repository.get_block_config", return_value=None),
        patch(f"{_MOD}._repository.list_block_configs", return_value={}),
        patch(f"{_MOD}._repository.publish_version", side_effect=lambda t, b, v, **k: v) as put,
        patch(f"{_MOD}.record_event") as announce,
        patch(f"{_MOD}.publish_recorded"),
    ):
        get_ns.return_value = None
        yield MagicMock(
            get_ns=get_ns,
            claim=claim,
            create=create,
            put=put,
            draft=draft,
            announce=announce,
        )


def _name(field_id: str) -> str:
    for name in REFRAME_CROP_FIELD_NAMES:
        if field_by_name(name).field_id == field_id:
            return name
    raise KeyError(field_id)


class TestNormalise:
    @pytest.mark.parametrize(
        ("raw", "key"),
        [
            ("5:7", "5x7"),
            ("10:14", "5x7"),
            ("18:32", "9x16"),
            ("9x16", "9x16"),
            ("1.91:1", "1_91x1"),
            ("1.91x1", "1_91x1"),
            ("191:100", "1_91x1"),
            ("21/9", "7x3"),
        ],
    )
    def test_one_key_per_shape(self, raw: str, key: str) -> None:
        assert normalize_ratio_key(raw) == key
        assert crop_lane_namespace(raw) == f"reframe.crop.{key}"

    @pytest.mark.parametrize("raw", ["", "abc", "5:0", "101:100", "1:4", "4:1", "1.5:1"])
    def test_invalid_ratios_are_refused(self, raw: str) -> None:
        with pytest.raises(Exception, match="aspect ratio"):
            normalize_ratio_key(raw)


class TestPlanNames:
    @pytest.mark.parametrize(
        ("name", "slug"),
        [
            ("TikTok", "tiktok"),
            ("  TikTok Hero  ", "tiktok-hero"),
            ("Reels / Stories #2", "reels-stories-2"),
            ("café crème", "caf-cr-me"),
            ("", ""),
            (None, ""),
        ],
    )
    def test_a_name_becomes_one_namespace_segment(self, name, slug) -> None:
        assert plan_name_slug(name) == slug
        expected = f"reframe.crop.9x16.{slug}" if slug else "reframe.crop.9x16"
        assert crop_lane_namespace("9:16", name) == expected

    @pytest.mark.parametrize("name", ["!!!", "—", "x" * 81])
    def test_a_name_that_cannot_be_a_lane_is_refused(self, name) -> None:
        with pytest.raises(Exception, match="plan name"):
            plan_name_slug(name)

    def test_a_long_name_fits_the_namespace_limit(self) -> None:
        namespace = crop_lane_namespace("1.91:1", "a" * 80)
        assert len(namespace) <= 128 and namespace.startswith("reframe.crop.1_91x1.")


class TestRoute:
    def test_the_permission_is_an_asset_edit(self) -> None:
        assert ROUTE_PERMISSIONS["POST /v1/schemas/reframe-crop-lanes"] == "assets:update"

    def test_a_preset_lane_is_returned_not_created(self, context, repo) -> None:
        repo.get_ns.return_value = _block("reframe.crop.9x16")
        status, body = _call({"aspectRatio": "18:32"})
        assert status == 200
        assert body["namespace"] == "reframe.crop.9x16" and body["created"] is False
        assert body["origin"] == "system"
        repo.claim.assert_not_called()

    def test_a_custom_ratio_creates_a_published_tenant_lane(self, context, repo) -> None:
        status, body = _call({"aspectRatio": "10:14"})
        assert status == 201, body
        assert body["namespace"] == "reframe.crop.5x7" and body["created"] is True
        assert body["origin"] == "tenant" and body["latestMajor"] == 1
        block = repo.create.call_args.args[1]
        assert block.plane is Plane.SEGMENT and block.scope is Scope.ASSET
        assert block.namespace == "reframe.crop.5x7"
        assert block.display_name == "Reframe crop 5:7"
        repo.claim.assert_called_once_with("t-acme", "reframe.crop.5x7", block.block_id)
        version = repo.put.call_args.args[2]
        assert version.status is VersionStatus.ACTIVE and version.major == 1
        assert (version.minor, version.patch) == (0, 0)
        # Through the same draft and publish code as any author's block.
        repo.draft.assert_called_once()
        assert repo.put.call_args.kwargs["publish_seq"] == 1
        assert [r.name for r in version.fields] == list(REFRAME_CROP_FIELD_NAMES)
        assert len(version.field_snapshot) == len(REFRAME_CROP_FIELD_NAMES)
        assert version.granularity_policy.enabled is False
        assert version.content_hash
        repo.announce.assert_called_once()
        # The announcement is recorded with the major, in the same write.
        event = repo.announce.call_args.args[0]
        assert event.detail_type == "BlockVersionPublished"
        assert event.tenant_id == "t-acme"
        assert repo.put.call_args.kwargs["outbox"] == [repo.announce.return_value]

    def test_a_named_plan_of_a_preset_ratio_creates_its_own_lane(self, context, repo) -> None:
        status, body = _call({"aspectRatio": "9:16", "planName": "TikTok Hero"})
        assert status == 201, body
        assert body["namespace"] == "reframe.crop.9x16.tiktok-hero"
        assert body["planName"] == "TikTok Hero" and body["aspectRatio"] == "9x16"
        block = repo.create.call_args.args[1]
        assert block.display_name == "9:16 · TikTok Hero"
        assert block.origin is Origin.TENANT

    def test_an_existing_named_plan_is_returned(self, context, repo) -> None:
        repo.get_ns.return_value = _block("reframe.crop.9x16.tiktok", origin=Origin.TENANT)
        status, body = _call({"aspectRatio": "9:16", "planName": "TikTok"})
        assert status == 200 and body["created"] is False
        repo.get_ns.assert_called_with("t-acme", "reframe.crop.9x16.tiktok")
        repo.create.assert_not_called()

    def test_an_existing_custom_lane_is_returned(self, context, repo) -> None:
        repo.get_ns.return_value = _block("reframe.crop.5x7", origin=Origin.TENANT)
        status, body = _call({"aspectRatio": "5:7"})
        assert status == 200 and body["created"] is False and body["origin"] == "tenant"
        repo.create.assert_not_called()

    def test_losing_the_claim_race_returns_the_winner(self, context, repo) -> None:
        winner = _block("reframe.crop.5x7", origin=Origin.TENANT)
        repo.get_ns.side_effect = [None, winner]
        repo.claim.side_effect = RuntimeError("SCHEMA-043")
        status, body = _call({"aspectRatio": "5:7"})
        assert status == 200 and body["created"] is False
        assert body["blockId"] == winner.block_id
        repo.create.assert_not_called()

    def test_an_invalid_ratio_is_a_422(self, context, repo) -> None:
        status, body = _call({"aspectRatio": "9:1"})
        assert status in (400, 422), body
        repo.claim.assert_not_called()

    def test_an_unseeded_catalog_refuses_rather_than_half_creating(self, context, repo) -> None:
        with patch(f"{_MOD}._repository.get_field", return_value=None):
            status, _ = _call({"aspectRatio": "5:7"})
        assert status in (400, 422)
        repo.claim.assert_not_called()
        repo.create.assert_not_called()

    def test_extra_body_keys_are_refused(self, context, repo) -> None:
        status, _ = _call({"aspectRatio": "5:7", "namespace": "reframe.crop.evil"})
        assert status in (400, 422)
        repo.claim.assert_not_called()
