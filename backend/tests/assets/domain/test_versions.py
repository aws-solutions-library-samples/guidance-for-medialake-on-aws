"""Representation versions: identity, order and label."""

from unittest.mock import MagicMock

import pytest
from domain import versions as v
from domain.versions import VersionNotRestorableError

CUR = "01CURRENT0000000000000000A"
PRIOR = "01PRIOR00000000000000000A"


def _meta(**extra):
    return {
        "PK": "TENANT#t1#ASSET#a1",
        "SK": "REP#rep-1#META",
        "representation_id": "rep-1",
        "asset_id": "a1",
        "current_version_id": CUR,
        "purposes": ["source_original"],
        "structure": "single_file",
        "status": "active",
        **extra,
    }


def _row(version_id=CUR, order="2026-01-01T00:00:00Z#", **extra):
    return {
        "PK": "TENANT#t1#ASSET#a1",
        "SK": f"REP#rep-1#VER#{order}#{version_id}",
        "version_id": version_id,
        "order_key": order,
        "purposes": ["source_original"],
        **extra,
    }


def _repo(meta=None, row=None, subtree=None):
    repo = MagicMock()
    repo.get_representation.return_value = _meta() if meta is None else meta
    repo.get_representation_version.return_value = _row() if row is None else row
    repo.get_representation_subtree.return_value = subtree or []
    return repo


def _supersede(repo, **kw):
    args = {
        "tenant_id": "t1",
        "asset_id": "a1",
        "rep_id": "rep-1",
        "new_content_hash": "newhash",
        "origin": "connector_run",
        "user_id": "u1",
    }
    return v.supersede_representation(repo, **{**args, **kw})


def _call(repo):
    return repo.supersede_representation.call_args.kwargs


# --- order_key / labelled ----------------------------------------------------------


class TestOrderKey:
    def test_storage_time_then_left_padded_sequencer(self):
        key = v.order_key(object_modified_at="2026-01-01T00:00:00Z", sequencer="abc")
        assert key == "2026-01-01T00:00:00Z#" + "abc".upper().rjust(24, "0")

    def test_shorter_sequencer_sorts_by_value_not_length(self):
        small = v.order_key(object_modified_at="t", sequencer="9")
        big = v.order_key(object_modified_at="t", sequencer="0A0")
        assert small < big

    def test_fallback_when_storage_says_nothing(self):
        key = v.order_key(object_modified_at=None, sequencer=None, fallback="2026-02-02T00:00:00Z")
        assert key == "2026-02-02T00:00:00Z#"

    def test_no_fallback_uses_registration_time(self):
        key = v.order_key(object_modified_at=None, sequencer=None)
        assert key.endswith("#") and len(key) > 1

    def test_storage_time_beats_fallback(self):
        key = v.order_key(object_modified_at="A", sequencer=None, fallback="B")
        assert key == "A#"


class TestLabelled:
    def test_labels_by_order_not_input_position(self):
        rows = [
            {"version_id": "b", "order_key": "2"},
            {"version_id": "a", "order_key": "1"},
        ]
        assert [(r["version_id"], r["label"]) for r in v.labelled(rows)] == [
            ("a", "v1"),
            ("b", "v2"),
        ]

    def test_late_older_row_shifts_labels(self):
        rows = [{"version_id": "a", "order_key": "2"}, {"version_id": "b", "order_key": "3"}]
        before = {r["version_id"]: r["label"] for r in v.labelled(rows)}
        after = {
            r["version_id"]: r["label"]
            for r in v.labelled([*rows, {"version_id": "late", "order_key": "1"}])
        }
        assert before == {"a": "v1", "b": "v2"}
        assert after == {"late": "v1", "a": "v2", "b": "v3"}

    def test_equal_order_keys_break_ties_by_version_id(self):
        rows = [{"version_id": "b", "order_key": "1"}, {"version_id": "a", "order_key": "1"}]
        assert [r["version_id"] for r in v.labelled(rows)] == ["a", "b"]


# --- version_listing ---------------------------------------------------------------


class TestVersionListing:
    def test_current_flagged_labelled_and_object_version_from_captured_location(self):
        old = _row(
            "old",
            "1#",
            component_locations=[{"uri": "s3://b/k", "object_version_id": "ov-1"}],
        )
        new = _row("new", "2#")
        listing = v.version_listing(_meta(current_version_id="new"), [new, old], [])
        assert listing["current_version_id"] == "new"
        first, second = listing["versions"]
        assert (first["version_id"], first["label"], first["current"]) == ("old", "v1", False)
        assert first["object_version_id"] == "ov-1"
        assert (second["label"], second["current"]) == ("v2", True)
        assert "object_version_id" not in second
        assert "PK" not in first and "SK" not in first

    def test_restorable_defaults_true_and_false_is_kept(self):
        listing = v.version_listing(
            _meta(current_version_id="a"),
            [_row("a", "2#"), _row("b", "1#", restorable=False)],
            [],
        )
        by_id = {r["version_id"]: r for r in listing["versions"]}
        assert by_id["a"]["restorable"] is True
        assert by_id["b"]["restorable"] is False

    def test_derivatives_keyed_by_version_id(self):
        produced = [{"representation_id": "rep-2"}]
        listing = v.version_listing(
            _meta(current_version_id="a"),
            [_row("a", "2#"), _row("b", "1#")],
            [],
            derivatives={"b": produced},
        )
        by_id = {r["version_id"]: r for r in listing["versions"]}
        assert by_id["b"]["derivatives"] == produced
        assert "derivatives" not in by_id["a"]

    def test_current_detail_from_live_rows_and_last_seen(self):
        live = [
            {
                "entity_type": "location",
                "object_version_id": "gone",
                "storage_status": "superseded",
            },
            {"entity_type": "location", "object_version_id": "live-ov"},
        ]
        listing = v.version_listing(
            _meta(
                last_seen_at="2026-03-01T00:00:00Z",
                last_seen_object_version_id="ov-seen",
                size_bytes=5,
            ),
            [_row(CUR)],
            live,
            derivatives={CUR: [{"representation_id": "rep-2"}]},
        )
        detail = listing["current_detail"]
        assert detail["version_id"] == CUR
        assert detail["label"] == "v1"
        assert detail["object_version_id"] == "live-ov"
        assert detail["last_seen_at"] == "2026-03-01T00:00:00Z"
        assert detail["last_seen_object_version_id"] == "ov-seen"
        assert detail["size_bytes"] == 5
        assert detail["derivatives"] == [{"representation_id": "rep-2"}]

    def test_retention_surfaced_when_set(self):
        listing = v.version_listing(_meta(version_retention={"max_versions": 3}), [_row()], [])
        assert listing["retention"] == {"max_versions": 3}
        assert "retention" not in v.version_listing(_meta(), [_row()], [])


# --- supersede_representation ------------------------------------------------------


class TestSupersede:
    def test_result_names_both_versions_and_classification(self):
        repo = _repo(meta=_meta(size_bytes=7))
        result = _supersede(repo)
        assert result["from_version_id"] == CUR
        assert result["to_version_id"] != CUR
        assert result == {
            "asset_id": "a1",
            "representation_id": "rep-1",
            "from_version_id": CUR,
            "to_version_id": result["to_version_id"],
            "content_hash": "newhash",
            "origin": "connector_run",
            "purposes": ["source_original"],
            "structure": "single_file",
            "size_bytes": 7,
        }

    def test_new_row_has_new_ulid_order_key_and_meta_points_at_it(self):
        repo = _repo()
        result = _supersede(repo, object_modified_at="2026-05-05T00:00:00Z", sequencer="ab")
        kw = _call(repo)
        assert kw["prior_version_id"] == CUR
        new_row = kw["new_row"]
        assert new_row["version_id"] == result["to_version_id"]
        assert len(new_row["version_id"]) == 26
        assert new_row["order_key"].startswith("2026-05-05T00:00:00Z#")
        assert new_row["order_key"].endswith("AB")
        assert new_row["object_modified_at"] == "2026-05-05T00:00:00Z"
        assert kw["new_meta"]["current_version_id"] == new_row["version_id"]
        assert kw["new_meta"]["freshness"]["source_content_hash"] == "newhash"
        for k in ("PK", "SK"):
            assert k not in new_row and k not in kw["new_meta"]
        assert "version_id" not in kw["new_meta"]

    def test_unknown_storage_time_falls_back_to_registration_time(self):
        repo = _repo()
        _supersede(repo)
        assert _call(repo)["new_row"]["order_key"].endswith("#")

    def test_prior_row_finalised_restorable_by_default(self):
        repo = _repo()
        _supersede(repo)
        assert _call(repo)["prior_row"]["restorable"] is True

    def test_prior_not_restorable_when_bytes_gone(self):
        repo = _repo()
        _supersede(repo, prior_restorable=False)
        assert _call(repo)["prior_row"]["restorable"] is False

    def test_already_unrestorable_prior_stays_so(self):
        repo = _repo(row=_row(restorable=False))
        _supersede(repo, prior_restorable=True)
        assert _call(repo)["prior_row"]["restorable"] is False

    def test_prior_content_captured_from_live_rows(self):
        subtree = [
            {
                "entity_type": "component",
                "component_id": "c1",
                "kind": "video",
                "content_hash": "h0",
            },
            {
                "entity_type": "location",
                "component_id": "c1",
                "location_id": "l1",
                "root_id": "r-b",
                "key": "k.mp4",
                "uri": "s3://b/k.mp4",
                "object_version_id": "ov-0",
                "content_hash": "h0",
            },
            {
                "entity_type": "location",
                "component_id": "c1",
                "uri": "s3://b/old",
                "storage_status": "superseded",
            },
            {"entity_type": "location", "component_id": "c1", "uri": ""},
        ]
        repo = _repo(subtree=subtree)
        _supersede(repo)
        prior = _call(repo)["prior_row"]
        assert prior["components"][0]["component_id"] == "c1"
        assert prior["components"][0]["content_hash"] == "h0"
        assert prior["component_locations"] == [
            {
                "component_id": "c1",
                "location_id": "l1",
                "root_id": "r-b",
                "key": "k.mp4",
                "uri": "s3://b/k.mp4",
                "content_hash": "h0",
                "object_version_id": "ov-0",
                "storage_class": "STANDARD",
                "storage_status": "available",
                "origin": "connector",
            }
        ]
        # The new row starts without content; the caller writes it after the new bytes land.
        assert "components" not in _call(repo)["new_row"]
        assert "component_locations" not in _call(repo)["new_row"]

    def test_no_live_rows_leaves_content_keys_off(self):
        repo = _repo()
        _supersede(repo)
        assert "component_locations" not in _call(repo)["prior_row"]
        assert "components" not in _call(repo)["prior_row"]

    def test_size_carried_forward_and_overridden(self):
        repo = _repo(meta=_meta(size_bytes=100))
        _supersede(repo)
        assert _call(repo)["new_meta"]["size_bytes"] == 100
        repo = _repo(meta=_meta(size_bytes=100))
        _supersede(repo, new_size=250)
        assert _call(repo)["new_meta"]["size_bytes"] == 250
        assert _call(repo)["new_row"]["size_bytes"] == 250

    def _analysis(self):
        return _meta(
            purposes=["analysis/audio"],
            technical={"codec": "pcm_s16le", "sample_rate": 44100, "loudness_lufs": -14.2},
            derived_from={"representation_id": "rep-mp3"},
        )

    def test_new_technical_merges_over_stored(self):
        repo = _repo(meta=self._analysis())
        _supersede(
            repo,
            new_technical={"sample_rate": 48000},
            new_derived_from={"representation_id": "rep-source", "version_id": "sv-1"},
        )
        meta = _call(repo)["new_meta"]
        assert meta["technical"] == {
            "codec": "pcm_s16le",
            "sample_rate": 48000,
            "loudness_lufs": -14.2,
        }
        assert meta["derived_from"] == {"representation_id": "rep-source", "version_id": "sv-1"}
        assert meta["purposes"] == ["analysis/audio"]

    def test_without_new_facts_stored_ones_carry_forward(self):
        repo = _repo(meta=self._analysis())
        _supersede(repo)
        meta = _call(repo)["new_meta"]
        assert meta["technical"]["sample_rate"] == 44100
        assert meta["derived_from"] == {"representation_id": "rep-mp3"}
        _supersede(repo, new_technical={})
        assert _call(repo)["new_meta"]["technical"]["sample_rate"] == 44100

    def test_derived_from_none_clears_lineage(self):
        repo = _repo(meta=self._analysis())
        _supersede(repo, new_derived_from=None)
        assert "derived_from" not in _call(repo)["new_meta"]

    def test_run_id_stamped_and_rep_provenance_untouched(self):
        repo = _repo(meta=_meta(produced_by={"kind": "connector_run"}))
        _supersede(repo, produced_by={"kind": "node_run", "pipeline_run_id": "run-b2f7"})
        kw = _call(repo)
        assert kw["new_row"]["created_by_run_id"] == "run-b2f7"
        assert kw["new_meta"]["produced_by"] == {"kind": "connector_run"}

    def test_without_run_attribution_is_cleared_not_inherited(self):
        repo = _repo(row=_row(created_by_run_id="run-old"))
        _supersede(repo)
        kw = _call(repo)
        assert "created_by_run_id" not in kw["new_row"]
        assert kw["prior_row"]["created_by_run_id"] == "run-old"

    def test_restored_from_recorded_on_the_row_only(self):
        repo = _repo()
        _supersede(repo, restored_from=PRIOR)
        kw = _call(repo)
        assert kw["new_row"]["restored_from"] == PRIOR
        assert "restored_from" not in kw["new_meta"]

    def test_raises_when_representation_missing(self):
        repo = _repo()
        repo.get_representation.return_value = None
        with pytest.raises(ValueError, match="not found"):
            _supersede(repo, rep_id="missing")
        repo.supersede_representation.assert_not_called()

    def test_raises_when_current_row_missing(self):
        repo = _repo()
        repo.get_representation_version.return_value = None
        with pytest.raises(ValueError, match="no current version row"):
            _supersede(repo)
        repo.supersede_representation.assert_not_called()


# --- first_version / refresh --------------------------------------------------------


class TestFirstVersionAndRefresh:
    def test_first_version_row(self):
        row = v.first_version(
            tenant_id="t1",
            asset_id="a1",
            representation=_meta(),
            components=[{"component_id": "c1"}],
            locations=[{"uri": "s3://b/k"}],
            object_modified_at="2026-01-01T00:00:00Z",
            sequencer="1",
            produced_by={"pipeline_run_id": "run-1"},
        )
        assert len(row["version_id"]) == 26
        assert row["order_key"].startswith("2026-01-01T00:00:00Z#")
        assert row["restorable"] is True
        assert row["created_by_run_id"] == "run-1"
        assert row["components"] == [{"component_id": "c1"}]
        assert row["component_locations"] == [{"uri": "s3://b/k"}]
        assert "PK" not in row and "SK" not in row

    def test_refresh_recaptures_current_rows(self):
        repo = _repo(
            subtree=[
                {
                    "entity_type": "location",
                    "component_id": "c1",
                    "uri": "s3://b/k",
                    "object_version_id": "ov",
                }
            ]
        )
        v.refresh_current_version_content(repo, tenant_id="t1", asset_id="a1", rep_id="rep-1")
        args = repo.update_representation_version.call_args.args
        assert args[3] == CUR
        assert args[4]["component_locations"][0]["object_version_id"] == "ov"
        assert args[4]["components"] is None

    def test_refresh_noop_without_current_version(self):
        repo = _repo(meta=_meta(current_version_id=None))
        v.refresh_current_version_content(repo, tenant_id="t1", asset_id="a1", rep_id="rep-1")
        repo.update_representation_version.assert_not_called()


# --- record_history_version ---------------------------------------------------------

_COMPONENT = {"component_id": "c1", "role": "main", "kind": "video", "format": "mp4"}
_LOCATION = {
    "location_id": "l1",
    "root_id": "r-b",
    "key": "k.mp4",
    "provider": "s3",
    "uri": "s3://b/k.mp4",
}


def _history(repo, **kw):
    args = {
        "tenant_id": "t1",
        "asset_id": "a1",
        "rep_id": "rep-1",
        "representation": _meta(),
        "component": _COMPONENT,
        "location": _LOCATION,
        "object_version_id": "ov-old",
        "object_modified_at": "2025-12-01T00:00:00Z",
    }
    return v.record_history_version(repo, **{**args, **kw})


class TestRecordHistoryVersion:
    def _repo(self, existing=()):
        repo = MagicMock()
        repo.list_representation_versions.return_value = list(existing)
        repo.put_representation_version.return_value = True
        return repo

    def test_inserted_by_order_key_with_captured_location(self):
        repo = self._repo()
        row = _history(
            repo, sequencer="ff", size=9, content_hash="h", checksum_algorithm="CRC64NVME"
        )
        assert row is not None
        assert row["order_key"].startswith("2025-12-01T00:00:00Z#")
        assert len(row["version_id"]) == 26
        loc = row["component_locations"][0]
        assert loc["object_version_id"] == "ov-old"
        assert loc["root_id"] == "r-b" and loc["key"] == "k.mp4"
        assert row["components"][0]["checksum_algorithm"] == "CRC64NVME"
        assert row["content_hash"] == "h" and row["size_bytes"] == 9
        repo.put_representation_version.assert_called_once_with("t1", "a1", "rep-1", row)

    def test_imported_and_late_flags(self):
        imported = _history(self._repo(), imported=True)
        assert imported["imported"] is True and "late" not in imported
        assert "history" in imported["changelog"]
        late = _history(self._repo(), late=True)
        assert late["late"] is True and "imported" not in late
        assert "late" in late["changelog"]

    def test_no_algorithm_without_hash(self):
        row = _history(self._repo(), checksum_algorithm="CRC64NVME")
        assert "checksum_algorithm" not in row["components"][0]

    def test_skips_object_version_already_recorded(self):
        existing = [
            _row("x", component_locations=[{"uri": "s3://b/k.mp4", "object_version_id": "ov-old"}])
        ]
        repo = self._repo(existing)
        assert _history(repo) is None
        repo.put_representation_version.assert_not_called()

    def test_same_object_version_on_another_uri_is_not_a_duplicate(self):
        existing = [
            _row("x", component_locations=[{"uri": "s3://b/other", "object_version_id": "ov-old"}])
        ]
        assert _history(self._repo(existing)) is not None

    def test_none_when_the_write_loses_the_race(self):
        repo = self._repo()
        repo.put_representation_version.return_value = False
        assert _history(repo) is None


# --- attach_version_hash -------------------------------------------------------------


class TestAttachVersionHash:
    def test_hash_set_on_row_holding_the_object_version(self):
        row = _row(
            "hist",
            "1#",
            components=[{"component_id": "c1"}],
            component_locations=[{"uri": "s3://b/k", "object_version_id": "ov-1"}],
        )
        repo = MagicMock()
        repo.list_representation_versions.return_value = [_row("other", "2#"), row]
        got = v.attach_version_hash(
            repo,
            tenant_id="t1",
            asset_id="a1",
            rep_id="rep-1",
            object_version_id="ov-1",
            content_hash="hh",
            checksum_algorithm="CRC64NVME",
        )
        assert got == "hist"
        args = repo.update_representation_version.call_args.args
        assert args[3] == "hist"
        fields = args[4]
        assert fields["content_hash"] == "hh"
        assert fields["components"][0]["checksum_algorithm"] == "CRC64NVME"
        assert fields["component_locations"][0]["content_hash"] == "hh"

    def test_none_when_no_row_holds_it(self):
        repo = MagicMock()
        repo.list_representation_versions.return_value = [_row()]
        assert (
            v.attach_version_hash(
                repo,
                tenant_id="t1",
                asset_id="a1",
                rep_id="rep-1",
                object_version_id="nope",
                content_hash="h",
                checksum_algorithm="CRC64NVME",
            )
            is None
        )
        repo.update_representation_version.assert_not_called()


# --- stamp_late_hash ------------------------------------------------------------------


class TestStampLateHash:
    """A hash attached after registration reaches the current row and matches a restore."""

    def _repo(self, rows, current_id):
        repo = MagicMock()
        repo.get_representation.return_value = {"current_version_id": current_id}
        repo.get_representation_subtree.return_value = []
        repo.list_representation_versions.return_value = rows
        return repo

    def test_a_restored_copy_is_matched_to_the_version_it_brought_back(self):
        rows = [
            _row("v1", "1#", content_hash="h1"),
            _row("v2", "2#", content_hash="h2"),
            _row("v3", "3#", content_hash="h1"),
        ]
        repo = self._repo(rows, "v3")
        assert v.stamp_late_hash(repo, tenant_id="t1", asset_id="a1", rep_id="rep-1") == "v1"
        repo.update_representation_version.assert_called_with(
            "t1", "a1", "rep-1", "v3", {"restored_from": "v1"}
        )

    def test_new_bytes_match_nothing(self):
        rows = [_row("v1", "1#", content_hash="h1"), _row("v2", "2#", content_hash="h2")]
        repo = self._repo(rows, "v2")
        assert v.stamp_late_hash(repo, tenant_id="t1", asset_id="a1", rep_id="rep-1") is None
        assert all(
            c.args[4] != {"restored_from": "v1"}
            for c in repo.update_representation_version.call_args_list
        )

    def test_a_non_current_row_is_matched_only_against_versions_before_it(self):
        """A restore's copy overtaken before its hash arrived (the history-hash path)."""
        rows = [
            _row("v1", "1#", content_hash="h1"),
            _row("v2", "2#", content_hash="h2"),
            _row("v3", "3#", content_hash="h2"),
            _row("v4", "4#", content_hash="h2"),
        ]
        repo = self._repo(rows, "v4")
        got = v.stamp_late_hash(
            repo, tenant_id="t1", asset_id="a1", rep_id="rep-1", version_id="v3"
        )
        assert got == "v2"
        repo.update_representation_version.assert_called_once_with(
            "t1", "a1", "rep-1", "v3", {"restored_from": "v2"}
        )
        repo.get_representation_subtree.assert_not_called()

    def test_an_already_stamped_row_is_left_alone(self):
        rows = [
            _row("v1", "1#", content_hash="h1"),
            _row("v2", "2#", content_hash="h1", restored_from="v1"),
        ]
        repo = self._repo(rows, "v2")
        assert v.stamp_late_hash(repo, tenant_id="t1", asset_id="a1", rep_id="rep-1") is None


# --- restore_target -------------------------------------------------------------------


class TestRestoreTarget:
    def _target(self, row, meta=None):
        repo = _repo(meta=meta, row=row)
        return v.restore_target(
            repo, tenant_id="t1", asset_id="a1", rep_id="rep-1", version_id=PRIOR
        )

    def test_resolves_object_version(self):
        row = _row(
            PRIOR,
            content_hash="row-hash",
            component_locations=[
                {"uri": "s3://b/none"},
                {
                    "root_id": "r-b",
                    "key": "k.mp4",
                    "object_version_id": "ov-9",
                    "content_hash": "loc-hash",
                },
            ],
        )
        t = self._target(row)
        assert t == v.RestoreTarget(
            version_id=PRIOR,
            root_id="r-b",
            key="k.mp4",
            object_version_id="ov-9",
            content_hash="loc-hash",
        )

    def test_hash_falls_back_to_row(self):
        row = _row(
            PRIOR,
            content_hash="row-hash",
            component_locations=[{"root_id": "r-b", "key": "k", "object_version_id": "ov"}],
        )
        assert self._target(row).content_hash == "row-hash"

    def test_restorable_false_raises(self):
        with pytest.raises(VersionNotRestorableError, match="no longer exist"):
            self._target(_row(PRIOR, restorable=False))

    def test_no_object_version_raises(self):
        with pytest.raises(VersionNotRestorableError, match="no object version"):
            self._target(_row(PRIOR, component_locations=[{"root_id": "r-b", "key": "k"}]))

    def test_unknown_version_is_plain_value_error(self):
        repo = _repo()
        repo.get_representation_version.return_value = None
        with pytest.raises(ValueError, match="no version") as exc:
            v.restore_target(repo, tenant_id="t1", asset_id="a1", rep_id="rep-1", version_id="x")
        assert not isinstance(exc.value, VersionNotRestorableError)

    def test_unknown_representation_raises(self):
        repo = _repo()
        repo.get_representation.return_value = None
        with pytest.raises(ValueError, match="not found"):
            v.restore_target(repo, tenant_id="t1", asset_id="a1", rep_id="rep-1", version_id="x")

    def test_not_restorable_is_a_value_error_subclass(self):
        assert issubclass(VersionNotRestorableError, ValueError)


class TestVersionMatchingHash:
    def test_most_recent_match_wins(self):
        rows = [
            {"version_id": "a", "content_hash": "h"},
            {"version_id": "b", "content_hash": "x"},
            {"version_id": "c", "content_hash": "h"},
        ]
        assert v.version_matching_hash(rows, "h") == "c"

    def test_no_hash_or_no_match(self):
        assert v.version_matching_hash([{"version_id": "a", "content_hash": "h"}], None) is None
        assert v.version_matching_hash([{"version_id": "a", "content_hash": "h"}], "z") is None
        assert v.version_matching_hash([], "h") is None


# --- derivative slots ------------------------------------------------------------------


class TestCurrentSlot:
    ORDER = {"s1": "1", "s2": "2", "s3": "3"}

    def test_empty(self):
        assert v.current_slot([], "s1", self.ORDER) is None

    def test_slot_for_current_source_is_fresh(self):
        slots = [{"source_version_id": "s1"}, {"source_version_id": "s2"}]
        got = v.current_slot(slots, "s2", self.ORDER)
        assert got == {"source_version_id": "s2", "stale": False}

    def test_newest_earlier_slot_is_stale(self):
        slots = [{"source_version_id": "s1"}, {"source_version_id": "s3"}]
        got = v.current_slot(slots, "s2", self.ORDER)
        assert got == {"source_version_id": "s1", "stale": True}

    def test_only_later_slots_fall_back_to_newest(self):
        got = v.current_slot([{"source_version_id": "s3"}], "s1", self.ORDER)
        assert got == {"source_version_id": "s3", "stale": True}

    def test_unknown_current_source_gives_newest_stale(self):
        slots = [{"source_version_id": "s1"}, {"source_version_id": "s2"}]
        assert v.current_slot(slots, None, self.ORDER)["source_version_id"] == "s2"


class TestDerivativesBySourceVersion:
    def test_groups_slots_by_source_version(self):
        reps = [
            {"representation_id": "src"},
            {
                "representation_id": "proxy",
                "purposes": ["viewing_proxy"],
                "derived_from": {"representation_id": "src"},
            },
            {
                "representation_id": "thumb",
                "purposes": ["thumbnail"],
                "derived_from": {"representation_id": "src"},
            },
            {"representation_id": "other", "derived_from": {"representation_id": "elsewhere"}},
        ]
        slots = {
            "proxy": [
                {"source_version_id": "s1", "rendered_at": "t1", "created_by_run_id": "r1"},
                {"source_version_id": "s2", "rendered_at": "t2"},
            ],
            "thumb": [{"source_version_id": "s1", "rendered_at": "t0"}],
            "other": [{"source_version_id": "s1"}],
        }
        out = v.derivatives_by_source_version("src", reps, slots)
        assert set(out) == {"s1", "s2"}
        assert [d["representation_id"] for d in out["s1"]] == ["thumb", "proxy"]
        assert out["s1"][1] == {
            "representation_id": "proxy",
            "purposes": ["viewing_proxy"],
            "rendered_at": "t1",
            "run_id": "r1",
        }
        assert [d["representation_id"] for d in out["s2"]] == ["proxy"]

    def test_source_itself_and_slotless_derivatives_skipped(self):
        reps = [
            {"representation_id": "src", "derived_from": {"representation_id": "src"}},
            {"representation_id": "d", "derived_from": {"representation_id": "src"}},
        ]
        assert v.derivatives_by_source_version("src", reps, {}) == {}


# --- remove_object_version --------------------------------------------------------------


class TestRemoveObjectVersion:
    def _repo(self):
        repo = MagicMock()
        repo.list_representation_versions.return_value = [
            _row("a", "1#", component_locations=[{"uri": "s3://b/k", "object_version_id": "ov-1"}]),
            _row("b", "2#", component_locations=[{"uri": "s3://b/k", "object_version_id": "ov-2"}]),
            _row(
                "c",
                "3#",
                restorable=False,
                component_locations=[{"uri": "s3://b/k", "object_version_id": "ov-1"}],
            ),
            _row(
                "d",
                "4#",
                component_locations=[{"uri": "s3://b/elsewhere", "object_version_id": "ov-1"}],
            ),
        ]
        return repo

    def _remove(self, repo, live_ov="ov-2"):
        return v.remove_object_version(
            repo,
            tenant_id="t1",
            asset_id="a1",
            rep_id="rep-1",
            location={"uri": "s3://b/k", "object_version_id": live_ov},
            object_version_id="ov-1",
        )

    def test_marks_rows_naming_that_object_version_at_that_uri(self):
        repo = self._repo()
        out = self._remove(repo)
        assert out == {"marked": ["a", "c"], "current_removed": False}
        # c was already unrestorable: reported, not rewritten.
        repo.update_representation_version.assert_called_once()
        args = repo.update_representation_version.call_args.args
        assert args[3] == "a"
        assert args[4]["restorable"] is False and args[4]["removed_at"]

    def test_current_removed_when_live_location_serves_it(self):
        assert self._remove(self._repo(), live_ov="ov-1")["current_removed"] is True


# --- retention ------------------------------------------------------------------------


class TestRetentionLimit:
    def test_request_wins(self):
        req = MagicMock(max_versions=4)
        assert v.retention_limit(req, {"ASSET_VERSIONS_DEFAULT_MAX": "9"}) == 4

    def test_request_zero_means_unlimited(self):
        assert v.retention_limit(MagicMock(max_versions=0), {}) == 0

    def test_environment_default_then_ten(self):
        assert v.retention_limit(None, {"ASSET_VERSIONS_DEFAULT_MAX": "6"}) == 6
        assert v.retention_limit(None, {}) == 10
        assert v.retention_limit(MagicMock(max_versions=None), {}) == 10

    def test_garbage_environment_falls_back(self):
        assert v.retention_limit(None, {"ASSET_VERSIONS_DEFAULT_MAX": "lots"}) == 10

    def test_reads_process_environment_by_default(self, monkeypatch):
        monkeypatch.setenv("ASSET_VERSIONS_DEFAULT_MAX", "3")
        assert v.retention_limit(None) == 3


class TestPruneSourceVersions:
    def _repo(self, order_current="5", slots=None):
        repo = MagicMock()
        repo.get_representation.return_value = _meta(current_version_id="v5")
        repo.list_representation_versions.return_value = [
            _row("v3", "3#"),
            _row("v5", f"{order_current}#"),
            _row("v1", "1#"),
            _row("v4", "4#"),
            _row("v2", "2#"),
        ]
        repo.list_representations.return_value = [
            {"representation_id": "rep-1"},
            {"representation_id": "proxy", "derived_from": {"representation_id": "rep-1"}},
            {"representation_id": "unrelated", "derived_from": {"representation_id": "zzz"}},
            {"derived_from": {"representation_id": "rep-1"}},
        ]
        repo.list_derivative_slots.side_effect = lambda t, a, rid: (slots or {}).get(rid, [])
        return repo

    def _prune(self, repo, n):
        return v.prune_source_versions(
            repo, tenant_id="t1", asset_id="a1", rep_id="rep-1", max_versions=n
        )

    def test_keeps_newest_n_by_order_key(self):
        repo = self._repo()
        out = self._prune(repo, 3)
        assert out["pruned"] == ["v1", "v2"]
        deleted = [
            c.args[3]["version_id"] for c in repo.delete_representation_version.call_args_list
        ]
        assert deleted == ["v1", "v2"]

    def test_never_prunes_current_even_when_oldest(self):
        repo = self._repo(order_current="0")  # current v5 now sorts first
        out = self._prune(repo, 2)
        assert "v5" not in out["pruned"]
        assert out["pruned"] == ["v1", "v2", "v3"]

    def test_unlimited_and_under_limit_do_nothing(self):
        repo = self._repo()
        assert self._prune(repo, 0) == {"pruned": [], "derived": {}, "removed_rows": []}
        assert self._prune(repo, 5)["pruned"] == []
        repo.delete_representation_version.assert_not_called()

    def test_slots_for_pruned_sources_are_deleted(self):
        slots = {
            "proxy": [
                {"source_version_id": "v1", "SK": "REP#proxy#SRC#v1"},
                {"source_version_id": "v5", "SK": "REP#proxy#SRC#v5"},
            ]
        }
        repo = self._repo(slots=slots)
        out = self._prune(repo, 3)
        assert out["derived"] == {"proxy": ["v1"]}
        repo.delete_derivative_slot.assert_called_once_with("t1", "a1", "proxy", "v1")
        assert [r.get("SK") for r in out["removed_rows"] if "SRC" in str(r.get("SK"))] == [
            "REP#proxy#SRC#v1"
        ]
        assert {r["version_id"] for r in out["removed_rows"] if "version_id" in r} == {"v1", "v2"}

    def test_no_slot_lookup_when_nothing_pruned(self):
        repo = self._repo()
        self._prune(repo, 10)
        repo.list_representations.assert_not_called()


class TestOrphanedManagedUris:
    def _rows(self):
        return [
            {
                "component_locations": [
                    {"origin": "managed", "uri": "s3://derived/a"},
                    {"origin": "managed", "uri": "s3://derived/b"},
                    {"origin": "connector", "uri": "s3://derived/customer"},
                    {"origin": "managed", "uri": "s3://other/c"},
                ]
            }
        ]

    def test_only_managed_uris_nothing_else_names(self):
        repo = MagicMock()
        repo.uris_named_on_asset.return_value = {"s3://derived/b"}
        out = v.orphaned_managed_uris(
            repo, tenant_id="t1", asset_id="a1", pruned_rows=self._rows(), managed_bucket="derived"
        )
        assert out == ["s3://derived/a"]

    def test_nothing_without_bucket_or_rows_or_candidates(self):
        repo = MagicMock()
        for bucket, rows in (
            ("", self._rows()),
            ("derived", []),
            ("derived", [{"component_locations": []}]),
        ):
            assert (
                v.orphaned_managed_uris(
                    repo, tenant_id="t1", asset_id="a1", pruned_rows=rows, managed_bucket=bucket
                )
                == []
            )
        repo.uris_named_on_asset.assert_not_called()


# --- version summary (the collapsed card's label and count) -----------------------


class TestVersionSummary:
    def test_label_by_storage_order_and_count(self):
        rows = [_row("b", "2#"), _row("c", "3#"), _row("a", "1#")]
        assert v.version_summary(rows, "c", 4) == {
            "rev": 4,
            "current_version_id": "c",
            "current_label": "v3",
            "version_count": 3,
        }

    def test_a_late_older_row_moves_the_current_label(self):
        rows = [_row("a", "1#"), _row("c", "3#")]
        assert v.version_summary(rows, "c", 2)["current_label"] == "v2"
        rows.append(_row("late", "0#"))
        assert v.version_summary(rows, "c", 3)["current_label"] == "v3"

    def test_current_row_missing_gives_no_label(self):
        out = v.version_summary([_row("a", "1#")], "gone", 1)
        assert out["current_label"] is None and out["version_count"] == 1

    def test_matches_the_version_listing(self):
        rows = [_row("x", "5#"), _row(CUR, "4#"), _row("y", "1#")]
        listing = v.version_listing(_meta(), rows, [])
        summary = v.version_summary(rows, CUR, 3)
        assert summary["current_label"] == listing["current_detail"]["label"]
        assert summary["version_count"] == len(listing["versions"])


class TestSummaryView:
    def _rep(self, **extra):
        summary = {
            "rev": 2,
            "current_version_id": CUR,
            "current_label": "v2",
            "version_count": 2,
        }
        return _meta(**{"versions_rev": 2, "version_summary": summary, **extra})

    def test_valid_summary_is_served(self):
        assert v.summary_view(self._rep()) == {"current_label": "v2", "version_count": 2}

    def test_another_revision_is_not_served(self):
        assert v.summary_view(self._rep(versions_rev=3)) is None

    def test_another_current_version_is_not_served(self):
        assert v.summary_view(self._rep(current_version_id="other")) is None

    def test_absent_revision_counts_as_zero(self):
        rep = _meta(version_summary={"rev": 0, "current_version_id": CUR, "version_count": 1})
        assert v.summary_view(rep) == {"current_label": None, "version_count": 1}
        rep["version_summary"]["rev"] = 1
        assert v.summary_view(rep) is None

    def test_no_summary(self):
        assert v.summary_view(_meta()) is None
        assert v.summary_view(_meta(version_summary="junk")) is None
        assert v.summary_view(_meta(version_summary={"current_version_id": CUR})) is None


class TestRefreshVersionSummary:
    def _repo(self, rev=3, written=(True,)):
        repo = MagicMock()
        repo.get_representation.return_value = _meta(versions_rev=rev)
        repo.list_representation_versions.return_value = [_row("old", "1#"), _row(CUR, "2#")]
        repo.set_version_summary.side_effect = list(written)
        return repo

    def _refresh(self, repo):
        return v.refresh_version_summary(repo, tenant_id="t1", asset_id="a1", rep_id="rep-1")

    def test_writes_the_summary_conditioned_on_rev_and_current(self):
        repo = self._repo()
        out = self._refresh(repo)
        assert out == {
            "rev": 3,
            "current_version_id": CUR,
            "current_label": "v2",
            "version_count": 2,
        }
        repo.set_version_summary.assert_called_once_with(
            "t1", "a1", "rep-1", out, expected_rev=3, expected_current_version_id=CUR
        )

    def test_retries_when_the_revision_moved(self):
        repo = self._repo(written=(False, True))
        assert self._refresh(repo) is not None
        assert repo.set_version_summary.call_count == 2
        assert repo.get_representation.call_count == 2

    def test_gives_up_after_three_attempts(self):
        repo = self._repo(written=(False, False, False))
        assert self._refresh(repo) is None
        assert repo.set_version_summary.call_count == 3

    def test_an_error_is_swallowed(self):
        repo = self._repo()
        repo.list_representation_versions.side_effect = RuntimeError("boom")
        assert self._refresh(repo) is None

    def test_nothing_for_a_representation_without_a_current_version(self):
        repo = self._repo()
        repo.get_representation.return_value = {"representation_id": "rep-1"}
        assert self._refresh(repo) is None
        repo.set_version_summary.assert_not_called()


class TestVersionPathsKeepTheSummary:
    def test_version_rows_never_carry_the_meta_only_fields(self):
        meta = _meta(versions_rev=4, version_summary={"rev": 4})
        row = v.version_row(meta, version_id="x", order_key="1#", components=[], locations=[])
        assert "versions_rev" not in row and "version_summary" not in row

    def test_supersede_passes_the_revision_and_refreshes(self):
        repo = _repo(meta=_meta(versions_rev=5, version_summary={"rev": 5}))
        _supersede(repo)
        kw = _call(repo)
        assert kw["expected_versions_rev"] == 5
        assert "version_summary" not in kw["new_meta"]
        assert "versions_rev" not in kw["new_row"] and "version_summary" not in kw["new_row"]
        repo.set_version_summary.assert_called_once()

    def test_supersede_of_a_row_without_a_revision_expects_zero(self):
        repo = _repo()
        _supersede(repo)
        assert _call(repo)["expected_versions_rev"] == 0

    def test_supersede_retries_when_only_the_revision_moved(self):
        from infra.repositories import VersionsRevMoved

        repo = _repo()
        repo.supersede_representation.side_effect = [VersionsRevMoved("moved"), None]
        result = _supersede(repo)
        assert repo.supersede_representation.call_count == 2
        assert result["to_version_id"] == _call(repo)["new_row"]["version_id"]

    def test_supersede_gives_up_after_three_revision_moves(self):
        from infra.repositories import VersionsRevMoved

        repo = _repo()
        repo.supersede_representation.side_effect = VersionsRevMoved("moved")
        with pytest.raises(VersionsRevMoved):
            _supersede(repo)
        assert repo.supersede_representation.call_count == 3
        repo.set_version_summary.assert_not_called()

    def test_a_history_row_refreshes_only_when_written(self):
        repo = MagicMock()
        repo.list_representation_versions.return_value = []
        repo.put_representation_version.return_value = True
        _history(repo)
        repo.set_version_summary.assert_called_once()

        repo.reset_mock()
        repo.put_representation_version.return_value = False
        _history(repo)
        repo.set_version_summary.assert_not_called()

    def test_a_history_row_leaves_the_refresh_to_the_caller_when_asked(self):
        repo = MagicMock()
        repo.list_representation_versions.return_value = []
        repo.put_representation_version.return_value = True
        _history(repo, refresh=False)
        repo.set_version_summary.assert_not_called()

    def test_prune_refreshes_only_when_it_pruned(self):
        repo = MagicMock()
        repo.get_representation.return_value = _meta(current_version_id="v3")
        repo.list_representation_versions.return_value = [_row(f"v{i}", f"{i}#") for i in (1, 2, 3)]
        repo.list_representations.return_value = []
        v.prune_source_versions(repo, tenant_id="t1", asset_id="a1", rep_id="rep-1", max_versions=5)
        repo.set_version_summary.assert_not_called()
        v.prune_source_versions(repo, tenant_id="t1", asset_id="a1", rep_id="rep-1", max_versions=2)
        repo.set_version_summary.assert_called_once()
