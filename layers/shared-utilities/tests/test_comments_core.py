"""Unit tests for the subject-agnostic comment core.

Covers models/rules, the DynamoDB repository (moto), and the service
orchestration (create/reply/edit/delete, caps, tombstone, authz), plus a
guardrail asserting the core imports no domain (assets/entities) code.
"""

from __future__ import annotations

import importlib
import os
import pkgutil
from types import SimpleNamespace

import boto3
import pytest
from moto import mock_aws

os.environ["AWS_DEFAULT_REGION"] = "us-east-1"
os.environ["AWS_REGION"] = "us-east-1"
os.environ.setdefault("AWS_ACCESS_KEY_ID", "testing")
os.environ.setdefault("AWS_SECRET_ACCESS_KEY", "testing")

from shared_utilities.comments import (
    MAX_COMMENT_BODY_LEN,
    MAX_COMMENT_DEPTH,
    Comment,
    CommentRepository,
    CommentService,
    MentionTarget,
    Principal,
    clamp_depth,
    comment_sk,
    normalize_mentions,
    realtime_channel,
    subject_index_pk,
)
from shared_utilities.exceptions import (
    ForbiddenError,
    MediaLakeError,
    NotFoundError,
    ValidationError,
)
from shared_utilities.refs import parse_ref

TABLE = "assets-table-test"


# --------------------------------------------------------------------------- fixtures
def _ctx(tenant_id="t1", user_id="u1"):
    return SimpleNamespace(tenant_id=tenant_id, user_id=user_id, teams=[], permissions=[])


def _asset_pk(tenant_id: str, owner_id: str) -> str:
    """Mirror of assets.infra.keys.asset_pk for tests (co-located partition)."""
    return f"TENANT#{tenant_id}#ASSET#{owner_id}"


#: Subjects as the API takes them: a whole asset, and a segment of it.
A1 = {"kind": "asset", "assetId": "a1"}
A1_SEG = {
    "kind": "asset_segment",
    "assetId": "a1",
    "extent": {
        "kind": "time_range",
        "timeRange": {"start_time": {"value": 2, "rate": 1}, "duration": {"value": 3, "rate": 1}},
    },
}
A1_SEG_KEY = "ASEG#a1#T#0000000002000000#0000000005000000"
A1_REF = parse_ref(A1)


class _AssetAdapter:
    subject_kinds = ("asset", "asset_segment")

    def __init__(self, *, readable=True):
        self._readable = readable

    def owner_id(self, subject):
        return subject.asset_id

    def partition_key(self, tenant_id, owner_id):
        return _asset_pk(tenant_id, owner_id)

    def table_name(self):
        return TABLE

    def can_read(self, ctx, subject):
        return self._readable

    def deep_link(self, subject, comment_id):
        return f"/assets/{subject.asset_id}?comment={comment_id}"


@pytest.fixture
def ddb_table():
    import shared_utilities.comments.repository as repo_mod

    repo_mod._dynamodb = None  # reset warm-cached resource between mocked tests
    with mock_aws():
        client = boto3.resource("dynamodb", region_name="us-east-1")
        client.create_table(
            TableName=TABLE,
            KeySchema=[
                {"AttributeName": "PK", "KeyType": "HASH"},
                {"AttributeName": "SK", "KeyType": "RANGE"},
            ],
            AttributeDefinitions=[
                {"AttributeName": "PK", "AttributeType": "S"},
                {"AttributeName": "SK", "AttributeType": "S"},
                {"AttributeName": "GSI1PK", "AttributeType": "S"},
                {"AttributeName": "GSI1SK", "AttributeType": "S"},
            ],
            GlobalSecondaryIndexes=[
                {
                    "IndexName": "GSI1",
                    "KeySchema": [
                        {"AttributeName": "GSI1PK", "KeyType": "HASH"},
                        {"AttributeName": "GSI1SK", "KeyType": "RANGE"},
                    ],
                    "Projection": {"ProjectionType": "ALL"},
                }
            ],
            BillingMode="PAY_PER_REQUEST",
        )
        yield client.Table(TABLE)


@pytest.fixture(autouse=True)
def _no_bus(monkeypatch):
    # publish_event / publish_realtime are fire-and-forget; no bus in tests.
    monkeypatch.delenv("EVENT_BUS_NAME", raising=False)


@pytest.fixture
def service(ddb_table):
    return CommentService(_AssetAdapter(), event_source="media-lake.assets")


# --------------------------------------------------------------------------- models
def test_clamp_depth_caps_at_max():
    assert clamp_depth(0) == 1
    assert clamp_depth(MAX_COMMENT_DEPTH) == MAX_COMMENT_DEPTH
    assert clamp_depth(MAX_COMMENT_DEPTH + 5) == MAX_COMMENT_DEPTH


def test_normalize_mentions_dedups_preserving_order():
    ms = [
        MentionTarget(kind="user", id="a"),
        MentionTarget(kind="user", id="b"),
        MentionTarget(kind="user", id="a"),
        MentionTarget(kind="team", id="a"),
    ]
    out = normalize_mentions(ms)
    assert [(m.kind, m.id) for m in out] == [("user", "a"), ("user", "b"), ("team", "a")]


def test_comment_sk_is_chronological():
    assert comment_sk("2026-01-01T00:00:00Z", "cmt_1") < comment_sk("2026-01-02T00:00:00Z", "cmt_0")


def test_realtime_channel_shape():
    assert realtime_channel("asset", "a1") == "comments:asset:a1"


def test_tombstone_blanks_body_keeps_timestamps():
    c = Comment(
        comment_id="cmt_1",
        subject=A1_REF,
        subject_key="ASSET#a1",
        tenant_id="t1",
        author=Principal(id="u1"),
        body="secret",
        created_at="2026-01-01T00:00:00Z",
        updated_at="2026-01-01T00:00:00Z",
        mentions=[MentionTarget(kind="user", id="x")],
    )
    stone = c.as_tombstone(now_iso="2026-02-02T00:00:00Z")
    assert stone.deleted is True
    assert stone.body == "[deleted]"
    assert stone.mentions == []
    assert stone.created_at == "2026-01-01T00:00:00Z"
    assert stone.updated_at == "2026-02-02T00:00:00Z"


# --------------------------------------------------------------------------- repository
def test_repository_keys_are_tenant_prefixed(ddb_table):
    repo = CommentRepository(TABLE, _asset_pk)
    c = Comment(
        comment_id="cmt_1",
        subject=A1_REF,
        subject_key="ASSET#a1",
        tenant_id="t1",
        author=Principal(id="u1"),
        body="hi",
        created_at="2026-01-01T00:00:00Z",
        updated_at="2026-01-01T00:00:00Z",
    )
    repo.put(c, owner_id="a1")
    item = ddb_table.get_item(
        Key={"PK": _asset_pk("t1", "a1"), "SK": comment_sk(c.created_at, c.comment_id)}
    )["Item"]
    assert item["PK"].startswith("TENANT#t1#")
    assert item["entity_type"] == "COMMENT"
    # Sparse per-subject index keys.
    assert item["GSI1PK"] == subject_index_pk("t1", "ASSET#a1") == "TENANT#t1#CSUBJ#ASSET#a1"
    assert item["GSI1SK"] == item["SK"]


def test_repository_list_is_tenant_isolated(ddb_table):
    repo = CommentRepository(TABLE, _asset_pk)
    for tid in ("t1", "t2"):
        repo.put(
            Comment(
                comment_id=f"cmt_{tid}",
                subject=A1_REF,
                subject_key="ASSET#a1",
                tenant_id=tid,
                author=Principal(id="u1"),
                body="hi",
                created_at="2026-01-01T00:00:00Z",
                updated_at="2026-01-01T00:00:00Z",
            ),
            owner_id="a1",
        )
    assert [c.comment_id for c in repo.list("t1", "ASSET#a1")] == ["cmt_t1"]
    assert [c.comment_id for c in repo.list("t2", "ASSET#a1")] == ["cmt_t2"]


# --------------------------------------------------------------------------- service
def test_create_root_comment(service):
    c = service.create_comment(_ctx(), A1, body="  hello  ")
    assert c.body == "hello"
    assert c.depth == 0
    assert c.author.id == "u1"


def test_create_reply_sets_depth(service):
    root = service.create_comment(_ctx(), A1, body="root")
    reply = service.create_comment(_ctx(), A1, body="reply", parent_comment_id=root.comment_id)
    assert reply.parent_comment_id == root.comment_id
    assert reply.depth == 1


def test_reply_depth_clamped(service):
    parent = service.create_comment(_ctx(), A1, body="p")
    # Force a deep parent by editing depth directly through the repo.
    parent.depth = MAX_COMMENT_DEPTH
    service._repo.put(parent, owner_id="a1")
    reply = service.create_comment(_ctx(), A1, body="r", parent_comment_id=parent.comment_id)
    assert reply.depth == MAX_COMMENT_DEPTH


def test_create_empty_body_rejected(service):
    with pytest.raises(ValidationError):
        service.create_comment(_ctx(), A1, body="   ")


def test_create_body_too_long_rejected(service):
    with pytest.raises(ValidationError):
        service.create_comment(_ctx(), A1, body="x" * (MAX_COMMENT_BODY_LEN + 1))


def test_create_unknown_parent_rejected(service):
    with pytest.raises(ValidationError):
        service.create_comment(_ctx(), A1, body="r", parent_comment_id="cmt_missing")


def test_create_denied_without_read(ddb_table):
    svc = CommentService(_AssetAdapter(readable=False), event_source="media-lake.assets")
    with pytest.raises(ForbiddenError):
        svc.create_comment(_ctx(), A1, body="hi")


def test_cap_enforced(service, monkeypatch):
    monkeypatch.setattr(
        "shared_utilities.comments.service.MAX_COMMENTS_PER_SUBJECT", 1, raising=True
    )
    service.create_comment(_ctx(), A1, body="one")
    with pytest.raises(MediaLakeError) as ei:
        service.create_comment(_ctx(), A1, body="two")
    assert ei.value.error_code == "LIMIT_EXCEEDED"


def test_edit_author_only(service):
    c = service.create_comment(_ctx(user_id="u1"), A1, body="mine")
    with pytest.raises(ForbiddenError):
        service.edit_comment(_ctx(user_id="u2"), A1, c.comment_id, body="hacked")
    edited = service.edit_comment(_ctx(user_id="u1"), A1, c.comment_id, body="fixed")
    assert edited.body == "fixed"
    assert edited.edited is True


def test_delete_leaf_hard_deletes(service):
    c = service.create_comment(_ctx(), A1, body="bye")
    service.delete_comment(_ctx(), A1, c.comment_id, can_moderate=False)
    assert service.list_comments(_ctx(), A1) == []


def test_delete_with_replies_tombstones(service):
    root = service.create_comment(_ctx(), A1, body="root")
    service.create_comment(_ctx(), A1, body="reply", parent_comment_id=root.comment_id)
    service.delete_comment(_ctx(), A1, root.comment_id, can_moderate=False)
    comments = {c.comment_id: c for c in service.list_comments(_ctx(), A1)}
    assert comments[root.comment_id].deleted is True
    assert comments[root.comment_id].body == "[deleted]"
    assert len(comments) == 2  # root tombstone kept + reply


def test_delete_non_author_requires_moderate(service):
    c = service.create_comment(_ctx(user_id="u1"), A1, body="mine")
    with pytest.raises(ForbiddenError):
        service.delete_comment(_ctx(user_id="u2"), A1, c.comment_id, can_moderate=False)
    service.delete_comment(_ctx(user_id="u2"), A1, c.comment_id, can_moderate=True)
    assert service.list_comments(_ctx(), A1) == []


def test_delete_missing_comment_404(service):
    with pytest.raises(NotFoundError):
        service.delete_comment(_ctx(), A1, "cmt_missing", can_moderate=True)


# --------------------------------------------------------------------------- mention validation
def test_mention_validator_prunes_unknown(ddb_table):
    def _keep_only_u2(tenant_id, mentions):
        return [m for m in mentions if m.id == "u2"]

    svc = CommentService(
        _AssetAdapter(), event_source="media-lake.assets", mention_validator=_keep_only_u2
    )
    c = svc.create_comment(
        _ctx(),
        A1,
        body="hi",
        mentions=[MentionTarget(kind="user", id="u1"), MentionTarget(kind="user", id="u2")],
    )
    assert [(m.kind, m.id) for m in c.mentions] == [("user", "u2")]


# --------------------------------------------------------------------------- event source
def test_published_event_source_matches_infra_rule(ddb_table, monkeypatch):
    """Regression for QA-002: the published source MUST equal the source the
    EventBridge rule matches (``media-lake.comments``).

    Previously the service overwrote the event source with the HOST domain's
    source (e.g. ``media-lake.assets``), so the CommentMentionBridgeRule never
    matched and mention notifications were silently dropped.
    """
    captured = {}

    def _fake_publish(event, **_kw):
        captured["source"] = event.source
        captured["detail_type"] = event.detail_type

    monkeypatch.setattr("shared_utilities.comments.service.publish_event", _fake_publish)
    svc = CommentService(_AssetAdapter(), event_source="media-lake.assets")
    svc.create_comment(_ctx(), A1, body="hi")

    assert captured["detail_type"] == "CommentCreated"
    assert captured["source"] == "media-lake.comments", (
        "published source must match the EventBridge rule's source filter"
    )


# --------------------------------------------------------------------------- guardrail
def test_core_has_no_domain_imports():
    """The shared core must not import asset/entity domain modules."""
    import shared_utilities.comments as pkg

    banned = ("infra.keys", "domain.", "assets.", "entities.")
    for mod in pkgutil.iter_modules(pkg.__path__):
        module = importlib.import_module(f"shared_utilities.comments.{mod.name}")
        src = os.path.abspath(module.__file__)
        with open(src) as fh:
            text = fh.read()
        for token in banned:
            assert f"import {token}" not in text and f"from {token}" not in text, (
                f"{mod.name} imports banned domain token {token!r}"
            )


# --------------------------------------------------------------------------- realtime payloads
def test_delete_with_replies_publishes_the_tombstone_not_the_original(ddb_table, monkeypatch):
    """Regression: the realtime frame must match what a refetch returns.

    Publishing the ORIGINAL comment on the tombstone path meant (a) live clients
    removed the row (their handler keys on ``deleted``) while the server kept a
    tombstone, so it reappeared on reload, and (b) the deleted comment's BODY was
    fanned out to every channel subscriber after deletion.
    """
    frames: list[dict] = []
    monkeypatch.setattr(
        "shared_utilities.comments.service.publish_realtime",
        lambda **kw: frames.append(kw),
    )
    svc = CommentService(_AssetAdapter(), event_source="media-lake.assets")
    root = svc.create_comment(_ctx(), A1, body="root body")
    svc.create_comment(_ctx(), A1, body="a reply", parent_comment_id=root.comment_id)
    frames.clear()

    svc.delete_comment(_ctx(), A1, root.comment_id, can_moderate=False)

    deleted = [f for f in frames if f["message_type"] == "comment.deleted"]
    assert len(deleted) == 1
    payload = deleted[0]["payload"]
    assert payload["deleted"] is True, "frame must mark the comment deleted"
    assert payload["body"] == "[deleted]", "frame must not carry the deleted body"
    assert "root body" not in str(payload)


def test_hard_delete_publishes_the_comment_as_removed(ddb_table, monkeypatch):
    """A leaf delete really removes the row, so the frame stays not-deleted and
    the client filters it out."""
    frames: list[dict] = []
    monkeypatch.setattr(
        "shared_utilities.comments.service.publish_realtime",
        lambda **kw: frames.append(kw),
    )
    svc = CommentService(_AssetAdapter(), event_source="media-lake.assets")
    leaf = svc.create_comment(_ctx(), A1, body="leaf")
    frames.clear()
    svc.delete_comment(_ctx(), A1, leaf.comment_id, can_moderate=False)
    payload = next(f for f in frames if f["message_type"] == "comment.deleted")["payload"]
    assert payload["deleted"] is False
    assert svc.list_comments(_ctx(), A1) == []


# --------------------------------------------------------------------------- segments
def test_a_segment_thread_is_its_own_subject_in_the_owning_assets_partition(service, ddb_table):
    on_asset = service.create_comment(_ctx(), A1, body="about the whole")
    on_segment = service.create_comment(_ctx(), A1_SEG, body="about 2s-5s")

    assert on_segment.subject_key == A1_SEG_KEY
    assert on_segment.subject.kind == "asset_segment"
    # Each subject lists only its own thread …
    assert [c.comment_id for c in service.list_comments(_ctx(), A1)] == [on_asset.comment_id]
    assert [c.comment_id for c in service.list_comments(_ctx(), A1_SEG)] == [on_segment.comment_id]
    # … and both rows live in the OWNING asset's partition.
    rows = ddb_table.query(
        KeyConditionExpression="PK = :pk", ExpressionAttributeValues={":pk": _asset_pk("t1", "a1")}
    )["Items"]
    assert {r["comment_id"] for r in rows} == {on_asset.comment_id, on_segment.comment_id}
    # The owner thread is every subject together, chronological.
    owner = service.list_owner_comments(_ctx(), A1)
    assert [c.comment_id for c in owner] == [on_asset.comment_id, on_segment.comment_id]


def test_owner_thread_is_listed_on_the_whole_asset_only(service):
    with pytest.raises(ValidationError):
        service.list_owner_comments(_ctx(), A1_SEG)


def test_an_entity_subject_is_refused_by_the_asset_adapter(service):
    with pytest.raises(ValidationError, match="not entity"):
        service.create_comment(_ctx(), {"kind": "entity", "entityId": "e"}, body="hi")


def test_a_location_shaped_subject_is_refused(service):
    with pytest.raises(ValidationError, match="Invalid subject"):
        service.create_comment(
            _ctx(), {"kind": "asset", "assetId": "a1", "uri": "s3://b"}, body="x"
        )


def test_the_asset_cap_counts_every_subject_together(service, monkeypatch):
    monkeypatch.setattr("shared_utilities.comments.service.MAX_COMMENTS_PER_ASSET", 2, raising=True)
    service.create_comment(_ctx(), A1, body="one")
    service.create_comment(_ctx(), A1_SEG, body="two")
    with pytest.raises(MediaLakeError) as ei:
        service.create_comment(_ctx(), A1_SEG, body="three")
    assert ei.value.error_code == "LIMIT_EXCEEDED"
    assert ei.value.details["scope"] == "asset"


def test_the_subject_cap_is_per_thread(service, monkeypatch):
    monkeypatch.setattr(
        "shared_utilities.comments.service.MAX_COMMENTS_PER_SUBJECT", 1, raising=True
    )
    service.create_comment(_ctx(), A1, body="one")
    # A different subject on the same asset has its own cap.
    service.create_comment(_ctx(), A1_SEG, body="one on the segment")
    with pytest.raises(MediaLakeError) as ei:
        service.create_comment(_ctx(), A1_SEG, body="two on the segment")
    assert ei.value.details["scope"] == "subject"


def test_events_and_frames_carry_the_subject_ref_and_key(ddb_table, monkeypatch):
    events: list = []
    frames: list[dict] = []
    monkeypatch.setattr(
        "shared_utilities.comments.service.publish_event", lambda e, **_: events.append(e)
    )
    monkeypatch.setattr(
        "shared_utilities.comments.service.publish_realtime", lambda **kw: frames.append(kw)
    )
    svc = CommentService(_AssetAdapter(), event_source="media-lake.assets")
    svc.create_comment(_ctx(), A1_SEG, body="hi")

    event = events[0]
    assert event.subject == A1_SEG
    assert event.subject_key == A1_SEG_KEY
    assert event.asset_id == "a1", "the owning asset, for the mention bridge's deep link"
    frame = frames[0]
    # One channel per OWNER — no per-segment channel — and the frame says which thread.
    assert frame["channels"] == [realtime_channel("asset", "a1")]
    assert frame["payload"]["subjectKey"] == A1_SEG_KEY
    assert frame["payload"]["subject"] == A1_SEG
    # The frame is camelCased like the REST DTO so the live client patches its cache verbatim.
    assert "commentId" in frame["payload"] and "comment_id" not in frame["payload"]


def test_a_region_subject_comment_is_stored_and_listed(service):
    """A region's box is fractional; DynamoDB has no float type, so the item must carry
    Decimals. Before this, PutItem raised in the deployed API (found by validation)."""
    region = {
        "kind": "asset_segment",
        "assetId": "a1",
        "extent": {
            "kind": "region",
            "box": {"x": 0.125, "y": 0.25, "width": 0.5, "height": 0.333333},
            "frameTime": {"value": 41, "rate": 10},
        },
    }
    created = service.create_comment(_ctx(), region, body="on the logo")
    listed = service.list_comments(_ctx(), region)
    assert [c.comment_id for c in listed] == [created.comment_id]
    assert listed[0].subject_key == created.subject_key
    assert listed[0].subject.extent.box.x == 0.125
    service.delete_comment(_ctx(), region, created.comment_id, can_moderate=False)


# ------------------------------------------------------------------ idempotency + author label
def _svc_ctx(user_id="svc-pipeline"):
    ctx = _ctx(user_id=user_id)
    ctx.principal_type = "service"
    return ctx


def _rows(ddb_table):
    return [i for i in ddb_table.scan()["Items"] if i["SK"].startswith("COMMENT#")]


def test_same_key_twice_returns_the_first_comment_and_one_row(service, ddb_table):
    a = service.create_comment(_ctx(), A1, body="x", idempotency_key="k1")
    b = service.create_comment(_ctx(), A1, body="x", idempotency_key="k1")
    assert a.comment_id == b.comment_id
    assert len(_rows(ddb_table)) == 1
    assert len(service.list_comments(_ctx(), A1)) == 1


def test_same_key_at_the_same_time_writes_one_row(ddb_table):
    import threading

    svc = CommentService(_AssetAdapter(), event_source="media-lake.assets")
    # moto's transact_write_items copies the whole table first and, when a condition fails,
    # writes that copy back over the live table. Two unserialised calls can therefore wipe
    # the winner's marker, which real DynamoDB's isolated transactions never do. Serialise
    # only that call; both threads still race through the pre-check and the conditional put.
    client = svc._repo.table.meta.client
    real_transact, gate = client.transact_write_items, threading.Lock()

    def serialised_transact(**kwargs):
        with gate:
            return real_transact(**kwargs)

    client.transact_write_items = serialised_transact
    barrier = threading.Barrier(2)
    out, errs = [], []

    def go():
        try:
            barrier.wait()
            out.append(svc.create_comment(_ctx(), A1, body="x", idempotency_key="race"))
        except Exception as exc:  # pragma: no cover
            errs.append(exc)

    threads = [threading.Thread(target=go) for _ in range(2)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert not errs
    assert len({c.comment_id for c in out}) == 1
    assert len(_rows(ddb_table)) == 1


def test_losing_a_race_returns_the_winners_comment(service, ddb_table, monkeypatch):
    first = service.create_comment(_ctx(), A1, body="x", idempotency_key="k")
    # Simulate the pre-check missing the winner: the conditional write must still dedupe.
    monkeypatch.setattr(service._repo, "find_idempotent", _SkipOnce(service._repo.find_idempotent))
    again = service.create_comment(_ctx(), A1, body="x", idempotency_key="k")
    assert again.comment_id == first.comment_id
    assert len(_rows(ddb_table)) == 1


class _SkipOnce:
    def __init__(self, real):
        self._real, self._n = real, 0

    def __call__(self, *a, **k):
        self._n += 1
        return None if self._n == 1 else self._real(*a, **k)


def test_same_key_on_another_subject_is_a_new_comment(service):
    a = service.create_comment(_ctx(), A1, body="x", idempotency_key="k")
    b = service.create_comment(_ctx(), A1_SEG, body="x", idempotency_key="k")
    assert a.comment_id != b.comment_id


def test_same_key_from_another_author_is_a_new_comment(service):
    a = service.create_comment(_ctx(user_id="u1"), A1, body="x", idempotency_key="k")
    b = service.create_comment(_ctx(user_id="u2"), A1, body="x", idempotency_key="k")
    assert a.comment_id != b.comment_id


def test_no_key_is_always_a_new_comment(service, ddb_table):
    a = service.create_comment(_ctx(), A1, body="x")
    b = service.create_comment(_ctx(), A1, body="x")
    assert a.comment_id != b.comment_id
    assert len(_rows(ddb_table)) == 2


def test_a_reply_with_a_key_is_idempotent(service):
    root = service.create_comment(_ctx(), A1, body="root")
    a = service.create_comment(
        _ctx(), A1, body="r", parent_comment_id=root.comment_id, idempotency_key="k"
    )
    b = service.create_comment(
        _ctx(), A1, body="r", parent_comment_id=root.comment_id, idempotency_key="k"
    )
    assert a.comment_id == b.comment_id
    assert a.depth == 1


def test_a_deleted_comment_frees_its_key(service):
    a = service.create_comment(_ctx(), A1, body="x", idempotency_key="k")
    service.delete_comment(_ctx(), A1, a.comment_id, can_moderate=False)
    b = service.create_comment(_ctx(), A1, body="x", idempotency_key="k")
    assert b.comment_id != a.comment_id


def test_service_caller_may_set_author_label_and_it_is_stored(service):
    c = service.create_comment(_svc_ctx(), A1, body="x", author_label="Pipeline: Proxy")
    assert c.author_label == "Pipeline: Proxy"
    assert service.list_comments(_ctx(), A1)[0].author_label == "Pipeline: Proxy"
    assert c.model_dump(mode="json", by_alias=True, exclude_none=True)["author_label"]


def test_user_caller_sending_author_label_is_refused(service, ddb_table):
    with pytest.raises(ForbiddenError):
        service.create_comment(_ctx(), A1, body="x", author_label="Pipeline: Fake")
    assert _rows(ddb_table) == []


def test_key_and_label_length_limits(service):
    with pytest.raises(ValidationError):
        service.create_comment(_ctx(), A1, body="x", idempotency_key="k" * 129)
    with pytest.raises(ValidationError):
        service.create_comment(_svc_ctx(), A1, body="x", author_label="l" * 121)
