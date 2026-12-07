"""Entities-owned transient face collections.

Covers the id builder (tenant hash, namespaces, the 255-character fallback), the
open/close lifecycle with registration right after CreateCollection, the cross-tenant
cases, and every row of the sweeper's hour-aware rule table.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from domain import face_collection as fc
from infra import transient_collections as transient
from workers.erasure import sweeper

from shared_utilities import identity_features

NOW = datetime(2026, 11, 25, 12, 0, tzinfo=UTC)


# ---------------------------------------------------------------------------
# Ids
# ---------------------------------------------------------------------------


def test_tenant_hash8_is_the_shared_implementation():
    assert fc.tenant_hash8("default") == identity_features.tenant_hash8("default")
    assert fc.tenant_hash8("default") == "37a8eec1"


def test_same_key_from_two_tenants_gives_two_ids():
    a = fc.build_transient_scoped_collection_id("ml2", "dev", "tenant-a", "hour", "h1")
    b = fc.build_transient_scoped_collection_id("ml2", "dev", "tenant-b", "hour", "h1")
    assert a != b
    assert a == f"ml2-dev-ft-hour-{fc.tenant_hash8('tenant-a')}-h1"


def test_ids_stay_outside_the_other_namespaces():
    cid = fc.build_transient_scoped_collection_id("ml2", "dev", "default", "run", "r1")
    assert not fc.is_tenant_collection_id(cid, "ml2", "dev")
    assert not fc.is_transient_collection_id(cid, "ml2", "dev")
    assert fc.is_scoped_transient_collection_id(cid, "ml2", "dev")


def test_an_overlong_key_falls_back_to_its_hash():
    prefix = "p" * 200
    cid = fc.build_transient_scoped_collection_id(prefix, "dev", "default", "hour", "k" * 100)
    assert len(cid) <= fc.MAX_COLLECTION_ID_LENGTH
    assert cid.endswith(cid.rsplit("-", 1)[1]) and len(cid.rsplit("-", 1)[1]) == 32


@pytest.mark.parametrize("scope,key", [("day", "k"), ("hour", "a/b"), ("hour", "")])
def test_bad_scope_or_key_is_refused(scope, key):
    with pytest.raises(fc.CollectionIdError):
        fc.build_transient_scoped_collection_id("ml2", "dev", "default", scope, key)


# ---------------------------------------------------------------------------
# Open / close
# ---------------------------------------------------------------------------


class _Table:
    def __init__(self):
        self.items: dict[tuple[str, str], dict] = {}

    def get_item(self, Key, ConsistentRead=False):  # noqa: N803, ARG002
        item = self.items.get((Key["PK"], Key["SK"]))
        return {"Item": dict(item)} if item else {}

    @staticmethod
    def _refuse(op):
        from botocore.exceptions import ClientError

        raise ClientError({"Error": {"Code": "ConditionalCheckFailedException"}}, op)

    def put_item(self, Item, ConditionExpression=None, **kw):  # noqa: N803
        key = (Item["PK"], Item["SK"])
        if ConditionExpression == "attribute_not_exists(SK)" and key in self.items:
            self._refuse("PutItem")
        self.items[key] = dict(Item)

    def delete_item(  # noqa: N803
        self, Key, ConditionExpression=None, ExpressionAttributeValues=None, **kw
    ):
        key = (Key["PK"], Key["SK"])
        item = self.items.get(key)
        v = ExpressionAttributeValues or {}
        if ConditionExpression and (
            item is None
            or (":tok" in v and item.get("close_token") != v[":tok"])
            or (":c" in v and (item.get("status"), item.get("closed_at")) != (v[":s"], v[":c"]))
        ):
            self._refuse("DeleteItem")
        self.items.pop(key, None)

    def update_item(  # noqa: N803, C901
        self,
        Key,
        UpdateExpression,
        ExpressionAttributeValues,
        ConditionExpression=None,
        ExpressionAttributeNames=None,
        **kw,
    ):
        item = self.items[(Key["PK"], Key["SK"])]
        v, names = ExpressionAttributeValues, ExpressionAttributeNames or {}
        cond = ConditionExpression or ""
        # The conditions transient_collections writes, by shape.
        if cond == "#s = :open":
            ok = item.get("status") == "open"
        elif cond.startswith("#s = :expect"):
            ok = item.get("status") == v[":expect"]
            if ":seen" in v:
                ok = ok and item.get("last_used_at") == v[":seen"]
            if ":stale" in v:
                claimed = item.get(names["#ca"])
                ok = ok and (claimed is None or claimed < v[":stale"])
        elif cond.startswith("#s = :closing AND"):
            ok = item.get("status") == "closing" and item.get("close_token") == v[":tok"]
        elif cond.startswith("#s = :prov AND"):
            ok = item.get("status") == "provisioning" and item.get("prov_token") == v[":tok"]
        else:
            ok = True
        if not ok:
            self._refuse("UpdateItem")
        if UpdateExpression == "SET last_used_at = :now":
            item["last_used_at"] = v[":now"]
        elif UpdateExpression.startswith("SET #s = :closing"):
            item.update(status="closing", closing_at=v[":now"], close_token=v[":tok"])
        elif UpdateExpression.startswith("SET #s = :prov"):
            item.update(status="provisioning", provisioning_at=v[":now"], prov_token=v[":tok"])
        elif UpdateExpression.startswith("SET #s = :open"):
            item.update(status="open", last_used_at=v[":now"])
            if ":key" in v:
                item.update(scope=v[":scope"], key=v[":key"])
            for field_name in ("prov_token", "provisioning_at", "close_token", "closing_at"):
                item.pop(field_name, None)
        elif ":back" in v:
            item["status"] = v[":back"]
            item.pop("prov_token", None)
            item.pop("provisioning_at", None)
        elif ":s" in v:
            item["status"] = v[":s"]
            item.pop("close_token", None)


class _Rekognition:
    def __init__(self):
        self.created: list[str] = []
        self.deleted: list[str] = []

    def create_collection(self, collection_id):
        self.created.append(collection_id)
        return {"arn": f"arn:aws:rekognition:::collection/{collection_id}"}

    def delete_collection(self, collection_id):
        self.deleted.append(collection_id)
        return True


@pytest.fixture
def world(monkeypatch):
    table, rek = _Table(), _Rekognition()
    registered: list = []
    deregistered: list = []
    monkeypatch.setattr(transient, "_control", lambda: table)
    monkeypatch.setattr(transient, "resource_prefix", lambda: "ml2")
    monkeypatch.setattr(transient, "environment", lambda: "dev")
    monkeypatch.setattr(
        transient, "register", lambda tenant_id, cid, **kw: registered.append((tenant_id, cid, kw))
    )
    monkeypatch.setattr(
        transient, "deregister", lambda tenant_id, cid: deregistered.append((tenant_id, cid))
    )
    return {"table": table, "rek": rek, "registered": registered, "deregistered": deregistered}


def test_open_creates_registers_and_is_idempotent(world):
    first = transient.open_collection("tenant-a", "hour", "h1", rekognition=world["rek"])
    again = transient.open_collection("tenant-a", "hour", "h1", rekognition=world["rek"])
    assert first["created"] is True and again["created"] is False
    assert first["collectionId"] == again["collectionId"]
    assert world["rek"].created == [first["collectionId"]]
    (tenant, cid, kw) = world["registered"][0]
    assert (tenant, cid, kw["scope"]) == ("tenant-a", first["collectionId"], "hour")


def test_a_row_of_another_tenant_answers_key_taken_with_no_id(world, monkeypatch):
    cid = fc.build_transient_scoped_collection_id("ml2", "dev", "tenant-a", "hour", "h1")
    world["table"].items[("SYSTEM#TRANSIENTFACES", f"TRANSIENTFACE#{cid}")] = {
        "PK": "SYSTEM#TRANSIENTFACES",
        "SK": f"TRANSIENTFACE#{cid}",
        "tenant_id": "tenant-forged",
        "status": "open",
    }
    with pytest.raises(transient.TransientKeyTaken):
        transient.open_collection("tenant-a", "hour", "h1", rekognition=world["rek"])
    assert world["rek"].created == []


def test_close_deletes_deregisters_and_refuses_another_tenant(world):
    opened = transient.open_collection("tenant-a", "run", "r1", rekognition=world["rek"])
    with pytest.raises(transient.TransientCollectionNotFound):
        transient.close_collection("tenant-b", opened["collectionId"], rekognition=world["rek"])
    transient.close_collection("tenant-a", opened["collectionId"], rekognition=world["rek"])
    assert world["rek"].deleted == [opened["collectionId"]]
    assert world["deregistered"] == [("tenant-a", opened["collectionId"])]
    assert transient.get_row(opened["collectionId"])["status"] == "closed"


def _row_of(world, cid):
    return world["table"].items[("SYSTEM#TRANSIENTFACES", f"TRANSIENTFACE#{cid}")]


def test_open_refuses_a_collection_that_is_being_closed(world):
    # A close between the read and the hand-back would give the caller a deleted id.
    opened = transient.open_collection("tenant-a", "hour", "h1", rekognition=world["rek"])
    assert transient.begin_close(opened["collectionId"], expect_status="open")
    with pytest.raises(transient.TransientCollectionBusy):
        transient.open_collection("tenant-a", "hour", "h1", rekognition=world["rek"])
    assert world["rek"].created == [opened["collectionId"]]


def test_a_close_never_marks_a_reopened_collection_closed(world):
    opened = transient.open_collection("tenant-a", "hour", "h1", rekognition=world["rek"])
    cid = opened["collectionId"]
    transient.close_collection("tenant-a", cid, rekognition=world["rek"])
    again = transient.open_collection("tenant-a", "hour", "h1", rekognition=world["rek"])
    assert again["created"] is True
    # A late finish from an earlier close (its claim is gone) changes nothing.
    assert transient.finish_close(cid, "closed", "an-old-token") is False
    assert _row_of(world, cid)["status"] == "open"


def test_a_second_closer_is_busy_while_the_first_owns_the_close(world):
    opened = transient.open_collection("tenant-a", "hour", "h1", rekognition=world["rek"])
    cid = opened["collectionId"]
    assert transient.begin_close(cid, expect_status="open")
    with pytest.raises(transient.TransientCollectionBusy):
        transient.close_collection("tenant-a", cid, rekognition=world["rek"])
    assert world["rek"].deleted == []


def test_a_stale_close_claim_is_taken_over(world):
    opened = transient.open_collection("tenant-a", "hour", "h1", rekognition=world["rek"])
    cid = opened["collectionId"]
    assert transient.begin_close(cid, expect_status="open")
    _row_of(world, cid)["closing_at"] = "2000-01-01T00:00:00+00:00"
    transient.close_collection("tenant-a", cid, rekognition=world["rek"])
    assert world["rek"].deleted == [cid]
    assert _row_of(world, cid)["status"] == "closed"


def test_a_reopen_claims_the_row_before_creating(world):
    opened = transient.open_collection("tenant-a", "hour", "h1", rekognition=world["rek"])
    cid = opened["collectionId"]
    transient.close_collection("tenant-a", cid, rekognition=world["rek"])
    seen: list[str] = []

    class _Watching(_Rekognition):
        def create_collection(self, collection_id):
            # While CreateCollection runs, a DELETE must not be able to claim the row.
            seen.append(_row_of(world, cid)["status"])
            with pytest.raises(transient.TransientCollectionBusy):
                transient.close_collection("tenant-a", cid, rekognition=world["rek"])
            return super().create_collection(collection_id)

    again = transient.open_collection("tenant-a", "hour", "h1", rekognition=_Watching())
    assert again["created"] is True
    assert seen == ["provisioning"]
    assert _row_of(world, cid)["status"] == "open"
    assert "prov_token" not in _row_of(world, cid)


def test_a_stale_claim_on_a_touched_hour_collection_fails(world):
    opened = transient.open_collection("tenant-a", "hour", "h1", rekognition=world["rek"])
    cid = opened["collectionId"]
    assert not transient.begin_close(
        cid, expect_status="open", expect_last_used="2000-01-01T00:00:00+00:00"
    )
    assert _row_of(world, cid)["status"] == "open"


# ---------------------------------------------------------------------------
# The sweeper's rule table (pass 2)
# ---------------------------------------------------------------------------


@pytest.fixture
def prefixes(monkeypatch):
    monkeypatch.setattr(sweeper, "RESOURCE_PREFIX", "ml2")
    monkeypatch.setattr(sweeper, "ENVIRONMENT", "dev")


FT = "ml2-dev-ft-hour-37a8eec1-h1"
FT_RUN = "ml2-dev-ft-run-37a8eec1-r1"
LEGACY = "ml2-dev-transient-exec1"


def _row(**kw):
    return {"tenant_id": "default", **kw}


def _at(hours: float) -> str:
    return (NOW - timedelta(hours=hours)).isoformat()


@pytest.mark.parametrize(
    "collection_id,row,created_hours,expected",
    [
        # open hour: kept while touched within 6 h, whatever its age
        (FT, _row(scope="hour", status="open", last_used_at=_at(5.9)), 200, sweeper.KEEP),
        (FT, _row(scope="hour", status="open", last_used_at=_at(6)), 7, sweeper.REAP),
        # open run: 24 h
        (FT_RUN, _row(scope="run", status="open", opened_at=_at(23)), 23, sweeper.KEEP),
        (FT_RUN, _row(scope="run", status="open", opened_at=_at(25)), 25, sweeper.REAP),
        # closed or reaped but still listed: a failed delete
        (FT, _row(scope="hour", status="closed"), 1, sweeper.DELETE),
        (FT, _row(scope="hour", status="reaped"), 1, sweeper.DELETE),
        # a close or create claim: its live owner's; once stale, taken over and deleted
        (FT, _row(scope="hour", status="closing", closing_at=_at(0.1)), 1, sweeper.KEEP),
        (FT, _row(scope="hour", status="closing", closing_at=_at(1)), 1, sweeper.DELETE),
        (FT, _row(scope="hour", status="provisioning", provisioning_at=_at(0.1)), 1, sweeper.KEEP),
        (FT, _row(scope="hour", status="provisioning", provisioning_at=_at(1)), 1, sweeper.DELETE),
        # legacy transient-: 24 h age rule
        (LEGACY, None, 25, sweeper.DELETE),
        (LEGACY, None, 2, sweeper.KEEP),
        # ft- without a row: a create whose row write failed
        (FT, None, 1, sweeper.DELETE),
        (FT, None, 0.5, sweeper.KEEP),
        # anything else: keep and log
        (FT, _row(scope="day", status="open"), 1, sweeper.UNMATCHED),
        (FT, _row(scope="hour", status="weird"), 1, sweeper.UNMATCHED),
    ],
)
def test_rule_table(prefixes, collection_id, row, created_hours, expected):
    created = NOW - timedelta(hours=created_hours)
    assert sweeper.classify_transient_collection(collection_id, row, created, NOW) == expected


def test_unknown_age_never_deletes(prefixes):
    assert sweeper.classify_transient_collection(LEGACY, None, None, NOW) == sweeper.KEEP


def test_a_rowless_reservation_and_a_first_open_exclude_each_other(world):
    cid = fc.build_transient_scoped_collection_id("ml2", "dev", "tenant-a", "hour", "h9")
    token = transient.reserve_rowless(cid, "tenant-a")
    assert token
    with pytest.raises(transient.TransientCollectionBusy):
        transient.open_collection("tenant-a", "hour", "h9", rekognition=world["rek"])
    assert transient.release_reservation(cid, token)
    reopened = transient.open_collection("tenant-a", "hour", "h9", rekognition=world["rek"])
    assert reopened["created"] is True
    assert _row_of(world, cid)["key"] == "h9"
    # A row written first means the reservation loses.
    assert transient.reserve_rowless(cid, "tenant-a") is None


def test_a_failed_create_gives_the_reopen_claim_back(world):
    opened = transient.open_collection("tenant-a", "hour", "h1", rekognition=world["rek"])
    cid = opened["collectionId"]
    transient.close_collection("tenant-a", cid, rekognition=world["rek"])

    class _Failing(_Rekognition):
        def create_collection(self, collection_id):
            raise RuntimeError("throttled")

    with pytest.raises(RuntimeError):
        transient.open_collection("tenant-a", "hour", "h1", rekognition=_Failing())
    assert _row_of(world, cid)["status"] == "closed"
    assert "prov_token" not in _row_of(world, cid)
