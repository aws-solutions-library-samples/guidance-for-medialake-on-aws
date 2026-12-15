"""The registrar (table stream) and the re-registrar (ContentIndexReconciled) workers."""

from __future__ import annotations

from unittest.mock import patch

import pytest
from domain.saved_match import SavedMatchRecord, canonical_rule
from infra import saved_match_failure
from infra import saved_match_index as idx
from workers.register_saved_match import handler as register
from workers.reregister_saved_matches import handler as reregister

from tests.search.infra.test_saved_match_index import FakeClient

_T = "tnt_0000000000000001"
_REF = "collection:c1:rule:r1"
_RULE = {
    "schemaVersion": 1,
    "target": "asset",
    "match": {"field": "asset_type", "op": "in", "value": ["video"]},
}


def _image(version=1, rule=None, ref=_REF, target="asset", failed=False):
    image = {
        "PK": {"S": f"TENANT#{_T}"},
        "SK": {"S": f"SAVEDMATCH#{ref}"},
        "tenant_id": {"S": _T},
        "owner_ref": {"S": ref},
        "saved_match_id": {"S": f"sm_{ref[-2:]}"},
        "target": {"S": target},
        "saved_match_version": {"N": str(version)},
        "rule_json": {"S": canonical_rule(rule or _RULE)},
    }
    if failed:
        image["failure_reason"] = {"S": "FIELD_REMOVED"}
        image["failed_fields"] = {"L": [{"S": "gone"}]}
    return image


def _keys(ref=_REF):
    return {"PK": {"S": f"TENANT#{_T}"}, "SK": {"S": f"SAVEDMATCH#{ref}"}}


@pytest.fixture
def client():
    fake = FakeClient()
    with (
        patch.object(register, "_client", return_value=fake),
        patch.object(reregister, "_client", return_value=fake),
    ):
        yield fake


@pytest.fixture
def failures():
    """The published ``SavedMatchFailed`` events; ``mark_failed`` answers like the table does."""
    published: list = []
    marked: list = []

    def publish(events):
        published.extend(events)
        return ["evt" for _ in events]

    def mark(record, reason, fields, now):
        first = record.owner_ref not in {r.owner_ref for r, *_ in marked}
        marked.append((record, reason, fields))
        return first

    with (
        patch.object(saved_match_failure, "publish_events", side_effect=publish),
        patch.object(saved_match_failure.saved_match_store, "mark_failed", side_effect=mark),
    ):
        yield type("Failures", (), {"events": published, "marked": marked})


def _docs(client):
    return client.indexes.get(idx.index_name(_T), {}).get("docs", {})


class TestRegistrar:
    def test_an_insert_registers_the_document(self, client):
        assert register.apply_change("INSERT", _keys(), _image(), None) == "registered"
        assert "sm_r1" in _docs(client)

    def test_a_modify_registers_the_new_version(self, client):
        register.apply_change("INSERT", _keys(), _image(1), None)
        register.apply_change("MODIFY", _keys(), _image(2), _image(1))
        assert _docs(client)["sm_r1"]["version"] == 2

    def test_a_replayed_older_record_does_not_overwrite(self, client):
        register.apply_change("MODIFY", _keys(), _image(3), None)
        register.apply_change("MODIFY", _keys(), _image(2), None)
        assert _docs(client)["sm_r1"]["version"] == 3

    def test_a_remove_deregisters_using_the_old_image(self, client):
        register.apply_change("INSERT", _keys(), _image(), None)
        assert register.apply_change("REMOVE", _keys(), None, _image()) == "removed"
        assert _docs(client) == {}

    def test_the_count_row_is_skipped(self, client):
        keys = {"PK": {"S": f"TENANT#{_T}"}, "SK": {"S": "SAVEDMATCHCOUNT"}}
        assert register.apply_change("MODIFY", keys, {"saved_match_count": {"N": "1"}}, None) == (
            "skipped"
        )
        assert client.calls == []

    def test_a_rule_that_no_longer_validates_is_failed_once_and_not_registered(
        self, client, failures
    ):
        bad = {**_RULE, "match": {"field": "gone", "op": "exists"}}
        register.apply_change("INSERT", _keys(), _image(), None)
        assert register.apply_change("MODIFY", _keys(), _image(rule=bad), None) == "failed"
        assert _docs(client) == {}
        assert [e.reason for e in failures.events] == ["FIELD_REMOVED"]
        assert failures.events[0].failedFields == ["gone"]
        assert len(failures.marked) == 1

    def test_a_failed_row_coming_back_on_the_stream_is_skipped_quietly(self, client, failures):
        register.apply_change("INSERT", _keys(), _image(), None)
        outcome = register.apply_change("MODIFY", _keys(), _image(failed=True), _image())
        assert outcome == "failed"
        assert _docs(client) == {}
        assert failures.events == [] and failures.marked == []

    def test_a_bad_record_does_not_stop_the_next_from_registering(self, client, failures):
        bad = {**_RULE, "match": {"field": "gone", "op": "exists"}}
        register.apply_change("INSERT", _keys(), _image(rule=bad), None)
        register.apply_change(
            "INSERT", _keys("collection:c1:rule:r2"), _image(ref="collection:c1:rule:r2"), None
        )
        assert set(_docs(client)) == {"sm_r2"}


def _record(ref=_REF, version=1, rule=None, target="asset"):
    return SavedMatchRecord(
        _T, ref, f"sm_{ref[-2:]}", target, version, canonical_rule(rule or _RULE)
    )


def _detail(family="assets", state="active"):
    return {"tenant_id": _T, "family": family, "state": state, "revision": 2}


class TestReregistrar:
    def test_rebuilds_every_saved_match_of_the_tenant(self, client):
        records = [_record(), _record("collection:c1:rule:r2")]
        with patch.object(reregister.saved_match_store, "list_for_tenant", return_value=records):
            counts = reregister.process_event("ContentIndexReconciled", _detail())
        assert counts == {"registered": 2, "unchanged": 0, "removed": 0}
        assert set(_docs(client)) == {"sm_r1", "sm_r2"}

    def test_recovers_registrations_after_a_reindex_changed_the_mapping(self, client):
        records = [_record()]
        with patch.object(reregister.saved_match_store, "list_for_tenant", return_value=records):
            reregister.process_event("ContentIndexReconciled", _detail())
            _docs(client)["sm_r1"]["body"]["registration_hash"] = "built-for-the-old-mapping"
            counts = reregister.process_event("ContentIndexReconciled", _detail("entities"))
        assert counts["registered"] == 1
        assert _docs(client)["sm_r1"]["body"]["registration_hash"] != "built-for-the-old-mapping"

    def test_a_second_run_with_nothing_changed_writes_nothing(self, client):
        with patch.object(
            reregister.saved_match_store, "list_for_tenant", return_value=[_record()]
        ):
            reregister.process_event("ContentIndexReconciled", _detail())
            counts = reregister.process_event("ContentIndexReconciled", _detail())
        assert counts == {"registered": 0, "unchanged": 1, "removed": 0}

    @pytest.mark.parametrize(
        "detail",
        [_detail("vectors"), _detail(state="pending-schemas"), _detail(state="refused-capacity")],
    )
    def test_other_runs_are_ignored(self, client, detail):
        with patch.object(reregister.saved_match_store, "list_for_tenant") as listing:
            assert reregister.process_event("ContentIndexReconciled", detail) is None
        listing.assert_not_called()

    def test_another_detail_type_is_ignored(self, client):
        assert reregister.process_event("SomethingElse", _detail()) is None

    def test_a_tenant_with_no_saved_matches_gets_no_index(self, client):
        with patch.object(reregister.saved_match_store, "list_for_tenant", return_value=[]):
            counts = reregister.process_event("ContentIndexReconciled", _detail())
        assert counts == {"registered": 0, "unchanged": 0, "removed": 0}
        assert client.indexes == {}

    def test_an_event_without_a_tenant_raises_for_the_dlq(self, client):
        with pytest.raises(ValueError):
            reregister.process_event("ContentIndexReconciled", {"family": "assets"})

    def test_a_rule_that_no_longer_validates_is_failed_quietly_and_its_document_removed(
        self, client, failures
    ):
        bad = {**_RULE, "match": {"field": "gone", "op": "exists"}}
        good, was_fine = _record(), _record("collection:c1:rule:r2")
        broken = _record("collection:c1:rule:r2", rule=bad)
        with patch.object(
            reregister.saved_match_store,
            "list_for_tenant",
            side_effect=[[good, was_fine], [good, broken]],
        ):
            reregister.process_event("ContentIndexReconciled", _detail())
            assert set(_docs(client)) == {"sm_r1", "sm_r2"}
            _docs(client)["sm_r2"]["body"]["registered_at"] = "2000-01-01T00:00:00.000Z"
            counts = reregister.process_event("ContentIndexReconciled", _detail())
        assert counts["removed"] == 1
        assert set(_docs(client)) == {"sm_r1"}
        assert [e.owner_ref for e in failures.events] == [broken.owner_ref]

    def test_an_already_failed_saved_match_is_skipped_without_a_log_or_an_event(
        self, client, failures
    ):
        failed = SavedMatchRecord(
            _T, _REF, "sm_r1", "asset", 1, canonical_rule(_RULE), "FIELD_REMOVED", ("gone",)
        )
        with patch.object(reregister.saved_match_store, "list_for_tenant", return_value=[failed]):
            counts = reregister.process_event("ContentIndexReconciled", _detail())
        assert counts == {"registered": 0, "unchanged": 0, "removed": 0}
        assert failures.events == [] and failures.marked == []
