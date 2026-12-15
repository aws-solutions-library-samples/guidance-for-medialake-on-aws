"""The percolator index: mapping, registration, deregistration and re-registration.

Against a fake OpenSearch client that keeps documents, enforces external-gte versions and
records every call, so the assertions are about what is written and where.
"""

from __future__ import annotations

import pytest
from domain.rule_document import RuleTarget, validate_rule_document
from domain.saved_match import SavedMatchRecord, canonical_rule
from infra import saved_match_index as idx
from infra.content_kinds import PROJECTION_ASSET, PROJECTION_ENTITY, baseline_properties
from infra.rule_catalog import rule_catalog

from shared_utilities.content_indexes import InvalidTenantError

_T = "tnt_0000000000000001"
_OTHER = "tnt_0000000000000002"


class _Error(Exception):
    def __init__(self, status_code: int, text: str = ""):
        super().__init__(text or str(status_code))
        self.status_code = status_code


class _Indices:
    def __init__(self, owner):
        self.owner = owner

    def exists(self, index):
        # The registrar's FGAC role (create_index, write, read) lacks indices:admin/exists, so
        # the live domain answers a HEAD with 403, whether or not the index exists.
        raise _Error(403)

    def create(self, index, body):
        if index in self.owner.indexes:
            raise _Error(400, "resource_already_exists_exception")
        self.owner.indexes[index] = {"body": body, "docs": {}}
        self.owner.calls.append(("create", index))

    def put_mapping(self, index, body):
        self.owner.calls.append(("put_mapping", index))
        self.owner.mappings[index] = body


class FakeClient:
    def __init__(self):
        self.indexes: dict[str, dict] = {}
        self.mappings: dict[str, dict] = {}
        self.calls: list[tuple] = []
        self.indices = _Indices(self)

    def index(self, index, id, body, version, version_type):
        assert version_type == "external_gte"
        docs = self.indexes[index]["docs"]
        current = docs.get(id)
        if current is not None and current["version"] > version:
            raise _Error(409)
        docs[id] = {"version": version, "body": body}
        self.calls.append(("index", index, id))

    def delete(self, index, id, version=None, version_type=None):
        if index not in self.indexes or id not in self.indexes[index]["docs"]:
            raise _Error(404)
        current = self.indexes[index]["docs"][id]
        if version is not None and current["version"] > version:
            raise _Error(409)
        del self.indexes[index]["docs"][id]
        self.calls.append(("delete", index, id))

    def search(self, index, body):
        if index not in self.indexes:
            raise _Error(404, "index_not_found_exception")
        docs = self.indexes[index]["docs"]
        if "query" not in body:
            return {"hits": {"hits": []}}
        hits = [
            {
                "_id": i,
                "_source": {k: d["body"].get(k) for k in ("registration_hash", "registered_at")},
            }
            for i, d in docs.items()
            if d["body"]["tenant_id"] == body["query"]["term"]["tenant_id"]
        ]
        return {"hits": {"hits": hits}}


def _pair(owner_ref="collection:c1:rule:r1", version=1, tenant=_T, value="video"):
    rule = {
        "schemaVersion": 1,
        "target": "asset",
        "match": {"field": "asset_type", "op": "in", "value": [value]},
    }
    record = SavedMatchRecord(
        tenant,
        owner_ref,
        f"sm_{owner_ref[-2:]}_{tenant[-1]}",
        "asset",
        version,
        canonical_rule(rule),
    )
    return record, validate_rule_document(rule, rule_catalog(RuleTarget.ASSET))


class TestMapping:
    def test_the_name_carries_the_tenant(self):
        assert idx.index_name(_T) == f"saved-matches_{_T}"

    @pytest.mark.parametrize("tenant", ["", "tnt_1", "default/../x", "tnt_0000000000000001*"])
    def test_a_bad_tenant_never_names_an_index(self, tenant):
        with pytest.raises(InvalidTenantError):
            idx.index_name(tenant)

    def test_the_mapping_is_the_union_of_both_baselines_plus_the_percolator_fields(self):
        props = idx.index_body()["mappings"]["properties"]
        for projection in (PROJECTION_ASSET, PROJECTION_ENTITY):
            for name, mapping in baseline_properties(projection).items():
                assert name in props
                if "properties" in mapping:
                    assert set(mapping["properties"]) <= set(props[name]["properties"])
                else:
                    assert props[name] == mapping
        for name, mapping in idx.PERCOLATOR_FIELDS.items():
            assert props[name] == mapping
        assert props["query"] == {"type": "percolator"}
        assert idx.index_body()["mappings"]["dynamic"] is False

    def test_the_analyzer_is_the_baselines(self):
        analysis = idx.index_body()["settings"]["analysis"]
        assert analysis["analyzer"]["default"]["char_filter"] == ["initials"]

    def test_every_catalog_field_of_both_targets_is_mapped(self):
        props = idx.index_body()["mappings"]["properties"]
        for target in RuleTarget:
            for field in rule_catalog(target).fields.values():
                root = field.path.split(".")[0]
                assert root in props, field.path

    def test_the_signature_is_stable(self):
        assert idx.mapping_signature() == idx.mapping_signature()
        assert len(idx.mapping_signature()) == 16


class TestRegister:
    def test_the_first_registration_creates_the_index_and_writes_the_document(self):
        client = FakeClient()
        record, document = _pair()
        assert idx.register(client, record, document) is True
        name = idx.index_name(_T)
        assert name in client.indexes
        assert (
            client.indexes[name]["docs"][record.saved_match_id]["body"]["owner_ref"]
            == record.owner_ref
        )

    def test_a_repeat_is_idempotent(self):
        client = FakeClient()
        record, document = _pair(version=2)
        idx.register(client, record, document)
        assert idx.register(client, record, document) is True
        assert len(client.indexes[idx.index_name(_T)]["docs"]) == 1

    def test_an_older_version_never_replaces_a_newer_one(self):
        client = FakeClient()
        new, document = _pair(version=5, value="audio")
        old, old_document = _pair(version=4, value="video")
        idx.register(client, new, document)
        assert idx.register(client, old, old_document) is False
        stored = client.indexes[idx.index_name(_T)]["docs"][new.saved_match_id]["body"]
        assert stored["saved_match_version"] == 5

    def test_tenants_have_separate_indexes(self):
        client = FakeClient()
        a, da = _pair(tenant=_T)
        b, db = _pair(tenant=_OTHER)
        idx.register(client, a, da)
        idx.register(client, b, db)
        assert idx.index_name(_T) in client.indexes and idx.index_name(_OTHER) in client.indexes
        assert all(
            d["body"]["tenant_id"] == _T
            for d in client.indexes[idx.index_name(_T)]["docs"].values()
        )

    def test_an_existing_index_gets_its_mapping_converged(self):
        client = FakeClient()
        record, document = _pair()
        idx.register(client, record, document)
        client.calls.clear()
        idx.register(client, record, document)
        assert ("put_mapping", idx.index_name(_T)) in client.calls
        assert not any(call[0] == "create" for call in client.calls)

    def test_a_create_race_is_not_an_error(self):
        client = FakeClient()
        client.indexes[idx.index_name(_T)] = {"body": {}, "docs": {}}
        record, document = _pair()
        assert idx.register(client, record, document) is True


class TestNoHeadProbe:
    """The registrar's role cannot HEAD an index (403), so no path may depend on one."""

    def test_the_first_registration_creates_the_index_without_a_head_probe(self):
        client = FakeClient()
        record, document = _pair()
        assert idx.register(client, record, document) is True
        assert ("create", idx.index_name(_T)) in client.calls
        assert idx.index_name(_T) in client.indexes

    def test_index_exists_reads_instead_of_probing(self):
        client = FakeClient()
        assert idx.index_exists(client, _T) is False
        record, document = _pair()
        idx.register(client, record, document)
        assert idx.index_exists(client, _T) is True

    def test_index_exists_does_not_hide_other_errors(self):
        client = FakeClient()
        client.search = lambda index, body: (_ for _ in ()).throw(_Error(403))
        with pytest.raises(_Error):
            idx.index_exists(client, _T)


class TestDeregister:
    def test_removes_the_document(self):
        client = FakeClient()
        record, document = _pair()
        idx.register(client, record, document)
        assert idx.deregister(client, _T, record.saved_match_id, 1) is True
        assert client.indexes[idx.index_name(_T)]["docs"] == {}

    def test_a_missing_document_or_index_is_not_an_error(self):
        client = FakeClient()
        assert idx.deregister(client, _T, "sm_none", 1) is False

    def test_a_newer_registration_survives_an_older_delete(self):
        client = FakeClient()
        record, document = _pair(version=3)
        idx.register(client, record, document)
        assert idx.deregister(client, _T, record.saved_match_id, 2) is False
        assert client.indexes[idx.index_name(_T)]["docs"]


class TestReregister:
    def test_rebuilds_every_document_when_the_hash_differs(self):
        client = FakeClient()
        a, da = _pair("collection:c1:rule:r1")
        b, db = _pair("collection:c1:rule:r2")
        idx.register(client, a, da)
        idx.register(client, b, db)
        for doc in client.indexes[idx.index_name(_T)]["docs"].values():
            doc["body"]["registration_hash"] = "stale"
        counts = idx.reregister(client, _T, [(a, da), (b, db)], snapshot_at=idx.now_iso())
        assert counts == {"registered": 2, "unchanged": 0, "removed": 0}

    def test_an_unchanged_run_writes_nothing(self):
        client = FakeClient()
        a, da = _pair()
        idx.register(client, a, da)
        client.calls.clear()
        counts = idx.reregister(client, _T, [(a, da)], snapshot_at=idx.now_iso())
        assert counts == {"registered": 0, "unchanged": 1, "removed": 0}
        assert not any(call[0] in ("index", "delete") for call in client.calls)

    def test_recreates_matches_in_an_index_that_was_lost(self):
        client = FakeClient()
        a, da = _pair()
        counts = idx.reregister(client, _T, [(a, da)], snapshot_at=idx.now_iso())
        assert counts["registered"] == 1
        assert a.saved_match_id in client.indexes[idx.index_name(_T)]["docs"]

    def test_removes_an_orphan_registered_before_the_snapshot(self):
        client = FakeClient()
        a, da = _pair("collection:c1:rule:r1")
        ghost, dg = _pair("collection:c1:rule:r9")
        idx.register(client, a, da)
        idx.register(client, ghost, dg)
        client.indexes[idx.index_name(_T)]["docs"][ghost.saved_match_id]["body"][
            "registered_at"
        ] = "2020-01-01T00:00:00.000Z"
        counts = idx.reregister(client, _T, [(a, da)], snapshot_at=idx.now_iso())
        assert counts["removed"] == 1
        assert ghost.saved_match_id not in client.indexes[idx.index_name(_T)]["docs"]

    def test_keeps_a_document_registered_after_the_snapshot(self):
        client = FakeClient()
        a, da = _pair("collection:c1:rule:r1")
        fresh, dfresh = _pair("collection:c1:rule:r2")
        idx.register(client, a, da)
        idx.register(client, fresh, dfresh)
        counts = idx.reregister(client, _T, [(a, da)], snapshot_at="2020-01-01T00:00:00.000Z")
        assert counts["removed"] == 0
        assert fresh.saved_match_id in client.indexes[idx.index_name(_T)]["docs"]

    def test_a_failed_write_is_retried_by_failing_the_run_after_the_rest(self):
        client = FakeClient()
        a, da = _pair("collection:c1:rule:r1")
        b, db = _pair("collection:c1:rule:r2")
        idx.ensure_index(client, _T)
        real = client.index

        def flaky(index, id, body, version, version_type):
            if id == a.saved_match_id:
                raise _Error(500)
            return real(index, id, body, version, version_type)

        client.index = flaky
        with pytest.raises(idx.ReregistrationFailed):
            idx.reregister(client, _T, [(a, da), (b, db)], snapshot_at=idx.now_iso())
        assert b.saved_match_id in client.indexes[idx.index_name(_T)]["docs"]


class TestPercolate:
    def _client(self, hits):
        from unittest.mock import MagicMock

        client = MagicMock()
        client.search.return_value = {"hits": {"hits": hits}}
        return client

    def test_it_percolates_the_document_against_the_tenants_index_for_the_kind_only(self):
        client = self._client([])
        idx.percolate(client, _T, "asset", {"title": "x"})
        kwargs = client.search.call_args.kwargs
        assert kwargs["index"] == f"saved-matches_{_T}"
        bool_ = kwargs["body"]["query"]["bool"]
        assert {"term": {"tenant_id": _T}} in bool_["filter"]
        assert {"term": {"saved_match_target": "asset"}} in bool_["filter"]
        assert bool_["must"] == [{"percolate": {"field": "query", "document": {"title": "x"}}}]

    def test_it_answers_with_the_id_owner_and_version_of_each_match(self):
        hits = [
            {
                "_id": "sm_1",
                "_source": {"saved_match_id": "sm_1", "owner_ref": "o", "saved_match_version": 4},
            }
        ]
        assert idx.percolate(self._client(hits), _T, "entity", {}) == [
            {"saved_match_id": "sm_1", "owner_ref": "o", "saved_match_version": 4}
        ]

    def test_a_missing_index_raises_its_own_error_and_any_other_error_propagates(self):
        class _Client:
            def __init__(self, status):
                self.status = status

            def search(self, **_):
                raise _Error(self.status)

        with pytest.raises(idx.PercolatorIndexMissing):
            idx.percolate(_Client(404), _T, "asset", {})
        with pytest.raises(_Error):
            idx.percolate(_Client(500), _T, "asset", {})

    def test_a_tenant_outside_the_grammar_never_names_an_index(self):
        with pytest.raises(InvalidTenantError):
            idx.percolate(self._client([]), "bad/../x", "asset", {})
