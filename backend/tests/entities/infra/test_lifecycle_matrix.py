"""Operation x lifecycle-state matrix.

The lifecycle ConditionCheck is active-only, with exactly two exceptions:
relationship and match-exclusion REMOVAL also accept an entity in Trash. Trash,
restore and the purge claim use their own named states. Nothing accepts a merged
entity except Trash and the erasure claim (a merged loser can still be erased), and
nothing but erasure/cleanup touches a purging one.

Every write kind runs against an entity that is active, deleted (Trash), purging,
merged, or absent. The expected outcome is the plan's, written as a table; a refused
write must leave the entity's partition exactly as it was.
"""

from __future__ import annotations

import pytest
from moto import mock_aws

from shared_utilities import entity_keys as ek
from tests._support.entity_tables import create_entity_tables, partition

T = "tenant-a"
OK, NOOP = "ok", "noop"
STATES = ("active", "deleted", "purging", "merged", "absent")
AUTH = {"review_id": "rev-1"}
BY = {"kind": "user", "id": "u1"}


def _ctx():
    from domain.activity import ActivityContext

    return ActivityContext(stamp={"origin": "user", "actor": {"kind": "user", "id": "u1"}})


@pytest.fixture()
def world(monkeypatch):
    from infra import display_art_repository, entity_writes, identity_repository, repositories
    from infra.identity_repository import IdentityRepository
    from infra.repositories import EntityRepository

    with mock_aws():
        monkeypatch.setattr(repositories, "_dynamodb_resource", None)
        monkeypatch.setattr(repositories, "_dynamodb_client", None)
        monkeypatch.setattr(entity_writes, "_client_cache", None)
        monkeypatch.setattr(entity_writes, "_sleep", lambda _s: None)
        monkeypatch.setattr(identity_repository, "_resource", None)
        monkeypatch.setattr(identity_repository, "_dynamodb_client", None)
        monkeypatch.setattr(display_art_repository, "_resource", None)
        tables = create_entity_tables(monkeypatch)
        repo = EntityRepository()
        identity = IdentityRepository()
        identity.claim_collection(T, "coll-1")
        identity.activate_collection(T, "coll-1", face_model_version="7", arn="arn:x")
        for entity_id in ("e1", "e2"):
            repo.create(
                {
                    "tenant_id": T,
                    "entity_id": entity_id,
                    "entity_type_id": "person",
                    "name": entity_id,
                    "primary_asset_id": "asset-1",
                },
                ctx=_ctx(),
                if_absent=True,
            )
        yield type(
            "World",
            (),
            {
                "repo": repo,
                "identity": identity,
                "tables": tables,
                "art": display_art_repository.DisplayArtRepository(),
            },
        )()


def _set_state(world, entity_id: str, state: str) -> None:
    updates = {
        "deleted": ("SET #s = :v", {"#s": "status"}, {":v": "deleted"}),
        "purging": ("SET #s = :v", {"#s": "status"}, {":v": "purging"}),
        "merged": (
            "SET #l = :v, merged_into = :m",
            {"#l": "lifecycle_state"},
            {":v": "merged", ":m": "e9"},
        ),
    }
    if state in ("active", "absent"):
        return
    expression, names, values = updates[state]
    world.tables.data.update_item(
        Key={"PK": ek.entity_pk(T, entity_id), "SK": ek.CORE},
        UpdateExpression=expression,
        ExpressionAttributeNames=names,
        ExpressionAttributeValues=values,
    )


def _metadata(namespace="ns"):
    from domain.metadata_write import MetadataWrite

    return MetadataWrite(
        namespace=namespace,
        alias={"production": 1, "latest": 1, "production_value": {"a": 1}, "updated_at": "t"},
        expected_latest=None,
        version=1,
        record={"value": {"a": 1}, "created_by": "u1", "created_at": "t"},
    )


def _art_fields():
    return {
        "object_key": "k",
        "media_path": "/m/k",
        "content_type": "image/png",
        "content_hash": "h" * 64,
        "size_bytes": 1,
        "width": 1,
        "height": 1,
        "origin": "human",
        "created_by": "u1",
    }


def _link(world, entity_id="e1"):
    return world.repo.create_relationship(
        T,
        relationship_id="r1",
        relationship_type="knows",
        source_id=entity_id,
        source_type="person",
        target_id="e2",
        target_type="person",
        metadata={},
        ctx=_ctx(),
    )


def _attach_face(world, entity_id, face_id="f1"):
    return world.identity.attach_face(
        T,
        entity_id,
        face_id=face_id,
        collection_id="coll-1",
        face_model_version="7",
        source_asset_id="a1",
        source_representation_id="r1",
        frame_time_ms=1,
        bounding_box={},
        crop_key="k",
        attached_by=BY,
        authorized_by=AUTH,
        ctx=_ctx(),
    )


def _attach_evidence(world, entity_id, key="k1"):
    return world.identity.attach_evidence(
        T,
        entity_id,
        modality="face",
        evidence_key=key,
        pointer={"a": "b"},
        source_asset_id="a1",
        attached_by=BY,
        authorized_by=AUTH,
        ctx=_ctx(),
    )


def _exclude(world, entity_id):
    world.identity.put_match_exclusion(
        T,
        entity_a=entity_id,
        entity_b="e2",
        scope="tenant",
        expires_at="2999-01-01T00:00:00+00:00",
        decided_by=BY,
        ctx=_ctx(),
    )
    return True


_JOB = {"PK": "TENANT#tenant-a", "SK": "PURGEJOB#e1", "entity_id": "e1"}

#: name -> (setup while active, the write)
KINDS = {
    "core_update": (None, lambda w, e: w.repo.update(T, e, {"name": "x"}, ctx=_ctx())),
    "metadata_write": (None, lambda w, e: w.repo.write_metadata(T, e, [_metadata()], ctx=_ctx())),
    "add_relationship": (None, lambda w, e: _link(w, e)),
    "remove_relationship": (
        lambda w: _link(w),
        lambda w, e: w.repo.delete_relationship(T, e, "r1", ctx=_ctx()),
    ),
    "add_evidence": (None, lambda w, e: _attach_evidence(w, e)),
    "remove_evidence": (
        lambda w: _attach_evidence(w, "e1"),
        lambda w, e: w.identity.deactivate_evidence(T, e, "face", "k1", ctx=_ctx()),
    ),
    "attach_face": (None, lambda w, e: _attach_face(w, e)),
    "remove_face": (
        lambda w: _attach_face(w, "e1"),
        lambda w, e: w.identity.deactivate_face(T, e, "f1", ctx=_ctx()),
    ),
    "add_match_exclusion": (None, lambda w, e: _exclude(w, e)),
    "remove_match_exclusion": (
        lambda w: _exclude(w, "e1"),
        lambda w, e: w.identity.remove_match_exclusion(T, e, "e2", ctx=_ctx()),
    ),
    "set_key_art": (
        None,
        lambda w, e: w.art.put(T, e, "poster", ctx=_ctx(), **_art_fields()),
    ),
    "remove_key_art": (
        lambda w: w.art.put(T, "e1", "poster", ctx=_ctx(), **_art_fields()),
        lambda w, e: (w.art.delete(T, e, "poster", ctx=_ctx()), True)[1],
    ),
    # The automatic primary-asset repoint never fails a link over an entity that
    # left, so a refused one reports "not done" instead of raising.
    "repoint_primary_asset": (
        None,
        lambda w, e: w.repo.repoint_primary_asset(
            T, e, expected_asset_id="asset-1", new_asset_id="asset-2", ctx=_ctx()
        ),
    ),
    "trash": (None, lambda w, e: w.repo.soft_delete(T, e, ctx=_ctx())),
    "restore": (None, lambda w, e: w.repo.restore(T, e, ctx=_ctx())),
    "claim_purge_from_trash": (
        None,
        lambda w, e: w.repo.claim_purge(T, e, ctx=_ctx(), job=dict(_JOB), from_trash=True),
    ),
    "claim_purge_for_erasure": (
        None,
        lambda w, e: w.repo.claim_purge(T, e, ctx=_ctx(), job=dict(_JOB), from_trash=False),
    ),
}

_LIVE_ONLY = {
    "active": {OK},
    "deleted": {"ENTITY_TRASHED"},
    "purging": {"ENTITY_PURGING"},
    "merged": {"ENTITY_MERGED"},
    "absent": {"NOT_FOUND", NOOP},
}
_REMOVAL = {**_LIVE_ONLY, "deleted": {OK}}

#: operation -> state -> acceptable outcomes. "noop" means the write reported that
#: nothing was done (and, like every refusal, wrote nothing).
EXPECTED = {
    "core_update": _LIVE_ONLY,
    "metadata_write": _LIVE_ONLY,
    "add_relationship": _LIVE_ONLY,
    "remove_relationship": _REMOVAL,
    "add_evidence": _LIVE_ONLY,
    # Face and evidence removal are NOT exceptions: active only.
    "remove_evidence": _LIVE_ONLY,
    "attach_face": _LIVE_ONLY,
    "remove_face": _LIVE_ONLY,
    "add_match_exclusion": _LIVE_ONLY,
    "remove_match_exclusion": _REMOVAL,
    "set_key_art": _LIVE_ONLY,
    "remove_key_art": _LIVE_ONLY,
    "repoint_primary_asset": {
        "active": {OK},
        "deleted": {NOOP},
        "purging": {NOOP},
        "merged": {NOOP},
        "absent": {NOOP},
    },
    # Trash: active, already-trashed (a no-op) and a merged loser are accepted.
    "trash": {
        "active": {OK},
        "deleted": {OK, NOOP},
        "purging": {"ENTITY_PURGING", NOOP},
        "merged": {OK},
        "absent": {"NOT_FOUND", NOOP},
    },
    "restore": {
        "active": {"NOT_IN_TRASH"},
        "deleted": {OK},
        # A purging entity cannot come back: the named error says why.
        "purging": {"ENTITY_PURGING"},
        "merged": {"NOT_IN_TRASH"},
        "absent": {NOOP},
    },
    "claim_purge_from_trash": {
        "active": {NOOP},
        "deleted": {OK},
        "purging": {NOOP},
        "merged": {NOOP},
        "absent": {NOOP},
    },
    # Erasure may claim anything that is not already being purged.
    "claim_purge_for_erasure": {
        "active": {OK},
        "deleted": {OK},
        "purging": {NOOP},
        "merged": {OK},
        "absent": {NOOP},
    },
}


def _snapshot(world, entity_id):
    return {
        (r["SK"], tuple(sorted((k, str(v)) for k, v in r.items())))
        for r in partition(world.tables.data, ek.entity_pk(T, entity_id))
    }


def _outcome(call):
    from domain.write_errors import ConditionFailed, EntityWriteError

    try:
        result = call()
    except EntityWriteError as exc:
        return exc.code
    except ConditionFailed as exc:
        return f"condition:{exc.label}"
    return NOOP if result in (None, False) else OK


def test_every_write_kind_is_in_the_table():
    assert set(KINDS) == set(EXPECTED)
    for table in EXPECTED.values():
        assert set(table) == set(STATES)


@pytest.mark.parametrize("state", STATES)
@pytest.mark.parametrize("kind", sorted(KINDS))
def test_the_matrix(world, kind, state):
    setup, act = KINDS[kind]
    if setup is not None:
        setup(world)
    target = "ghost" if state == "absent" else "e1"
    _set_state(world, "e1", state)
    before = _snapshot(world, target)

    outcome = _outcome(lambda: act(world, target))

    assert outcome in EXPECTED[kind][state], f"{kind} on a {state} entity -> {outcome}"
    if outcome != OK:
        assert _snapshot(world, target) == before, "a refused write must change nothing"


@pytest.mark.parametrize("state", ["deleted", "purging", "merged"])
def test_a_refused_link_writes_nothing_in_the_other_endpoint_either(world, state):
    _set_state(world, "e1", state)
    before = _snapshot(world, "e2")
    _outcome(lambda: _link(world, "e1"))
    assert _snapshot(world, "e2") == before


def test_removal_is_refused_when_the_other_endpoint_is_merged(world):
    """Both endpoints are checked: a merged endpoint refuses removal from either side."""
    _link(world)
    _set_state(world, "e2", "merged")
    assert _outcome(lambda: world.repo.delete_relationship(T, "e1", "r1", ctx=_ctx())) == (
        "ENTITY_MERGED"
    )
    assert len([r for r in _snapshot(world, "e1") if r[0].startswith("REL#")]) == 1


def test_removal_accepts_a_trashed_other_endpoint(world):
    _link(world)
    _set_state(world, "e2", "deleted")
    assert _outcome(lambda: world.repo.delete_relationship(T, "e1", "r1", ctx=_ctx())) == OK


class TestRacesAgainstAClaim:
    """A claim that lands between the caller's read and its commit cancels the write."""

    def _stale(self, world, monkeypatch, state):
        real = world.repo.get
        stale = real(T, "e1", with_metadata=False)
        _set_state(world, "e1", state)
        monkeypatch.setattr(world.repo, "get", lambda *a, **k: stale)
        return stale

    @pytest.mark.parametrize(
        ("state", "code"), [("purging", "ENTITY_PURGING"), ("merged", "ENTITY_MERGED")]
    )
    def test_a_core_update_planned_before_the_claim_is_cancelled(
        self, world, monkeypatch, state, code
    ):
        self._stale(world, monkeypatch, state)
        before = _snapshot(world, "e1")
        assert _outcome(lambda: world.repo.update(T, "e1", {"name": "late"}, ctx=_ctx())) == code
        assert _snapshot(world, "e1") == before

    @pytest.mark.parametrize(
        ("state", "code"), [("purging", "ENTITY_PURGING"), ("merged", "ENTITY_MERGED")]
    )
    def test_a_metadata_write_planned_before_the_claim_is_cancelled(self, world, state, code):
        _set_state(world, "e1", state)
        before = _snapshot(world, "e1")
        assert (
            _outcome(lambda: world.repo.write_metadata(T, "e1", [_metadata()], ctx=_ctx())) == code
        )
        assert _snapshot(world, "e1") == before
