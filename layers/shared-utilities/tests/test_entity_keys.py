"""Key layout for the two entity tables."""

from __future__ import annotations

import pytest
from shared_utilities import entity_keys as k


class TestPartitions:
    def test_entity_partition_round_trips(self):
        pk = k.entity_pk("t1", "ent-1")
        assert pk == "TENANT#t1#ENTITY#ent-1"
        assert k.entity_id_from_pk(pk) == "ent-1"

    def test_non_entity_partitions_have_no_entity_id(self):
        assert k.entity_id_from_pk(k.asset_pk("t1", "a1")) is None
        assert k.entity_id_from_pk(k.tenant_pk("t1")) is None

    @pytest.mark.parametrize("bad", ["", "a#b", None])
    def test_ids_containing_the_delimiter_are_refused(self, bad):
        with pytest.raises(ValueError):
            k.entity_pk("t1", bad)
        with pytest.raises(ValueError):
            k.rel_sk(bad)


class TestSortKeys:
    def test_versions_sort_numerically(self):
        assert k.core_version_sk(9) < k.core_version_sk(10)
        assert k.meta_version_sk("ns", 9) < k.meta_version_sk("ns", 10)

    def test_versions_start_at_one(self):
        with pytest.raises(ValueError):
            k.core_version_sk(0)

    def test_aliases_are_readable_without_touching_versions(self):
        assert k.meta_alias_sk("ns").startswith(k.META_ALIAS)
        assert not k.meta_version_sk("ns", 1).startswith(k.META_ALIAS)
        assert k.meta_version_sk("ns", 1).startswith(k.meta_namespace_prefix("ns"))
        assert not k.meta_version_sk("ns2", 1).startswith(k.meta_namespace_prefix("ns"))
        assert not k.meta_version_sk("ns", 1).startswith(k.meta_namespace_prefix("n"))

    def test_face_profile_cannot_be_forged_as_a_face_id(self):
        with pytest.raises(ValueError):
            k.face_sk("PROFILE")
        assert k.face_sk("f1") != k.FACE_PROFILE

    def test_activity_id_is_the_only_segment_allowed_a_delimiter(self):
        assert k.act_sk("2026-01-01T00:00:00.000000Z", "op1#ent-1").endswith("op1#ent-1")
        with pytest.raises(ValueError):
            k.act_sk("2026-01-01T00:00:00.000000Z", "op1")
        with pytest.raises(ValueError):
            k.act_sk("2026-01-01T00:00:00.000000Z", "op1#a#b")

    def test_ledger_prefixes_nest(self):
        sk = k.ledger_sk("asset", "a1", "run1")
        assert sk.startswith(k.ledger_prefix("asset", "a1"))
        assert sk.startswith(k.ledger_prefix("asset"))
        assert sk.startswith(k.ledger_prefix())

    def test_families_do_not_overlap(self):
        """A begins_with on one family must never return another family's rows."""
        samples = {
            "core": k.CORE,
            "core_version": k.core_version_sk(1),
            "meta": k.meta_alias_sk("ns"),
            "meta_version": k.meta_version_sk("ns", 1),
            "rel": k.rel_sk("rel-1"),
            "face_profile": k.FACE_PROFILE,
            "face": k.face_sk("f1"),
            "evidence": k.evidence_sk("face", "x"),
            "match_exclusion": k.match_exclusion_sk("e2"),
            "rollup": k.rollup_sk("asset", "a1"),
            "ledger": k.ledger_sk("asset", "a1", "r1"),
            "art": k.art_sk("poster"),
            "act": k.act_sk("2026", "op#e"),
            "merged": k.merged_sk("e2"),
            "run": k.run_sk("b1"),
        }
        prefixes = {
            "core_version": k.CORE_VERSION,
            "meta": k.META,
            "rel": k.REL,
            "face": k.FACE,
            "evidence": k.EVIDENCE,
            "match_exclusion": k.MATCH_EXCLUSION,
            "rollup": k.ROLLUP,
            "ledger": k.LEDGER,
            "art": k.ART,
            "act": k.ACT,
            "merged": k.MERGED,
            "run": k.RUN,
        }
        for family, prefix in prefixes.items():
            matched = {name for name, sk in samples.items() if sk.startswith(prefix)}
            expected = {family} | ({"face_profile"} if family == "face" else set())
            expected |= {"meta_version"} if family == "meta" else set()
            assert matched == expected, (family, matched)


class TestShards:
    def test_shard_is_stable_and_bounded(self):
        assert k.shard_of("ent-1") == k.shard_of("ent-1")
        assert {k.shard_of(f"e{i}") for i in range(500)} == set(range(k.SHARDS))

    def test_index_keys(self):
        enum = k.enum_keys("t1", "e1")
        assert enum["ENUM_PK"].startswith("TENANT#t1#SHARD#")
        trash = k.trash_keys("t1", "e1", "2026-01-01T00:00:00Z")
        assert trash["TRASH_SK"] == "2026-01-01T00:00:00Z#e1"
        relay = k.relay_keys("event", "op#e1", "2026", "e1")
        assert set(relay) == {"RELAY_EVENT_PK", "RELAY_EVENT_SK"}
        with pytest.raises(ValueError):
            k.relay_keys("other", "op#e1", "2026", "e1")

    def test_every_index_attribute_is_produced_by_a_builder(self):
        produced = set(k.enum_keys("t", "e")) | set(k.trash_keys("t", "e", "p"))
        produced |= set(k.relay_keys("event", "o#e", "x", "e"))
        produced |= set(k.relay_keys("index", "o#e", "x", "e"))
        declared = {a for _, pk, sk in k.DATA_INDEXES for a in (pk, sk)}
        assert produced == declared


class TestTableNames:
    def test_missing_table_env_fails_loudly(self, monkeypatch):
        monkeypatch.delenv(k.DATA_TABLE_ENV, raising=False)
        with pytest.raises(RuntimeError):
            k.data_table_name()


def test_idempotency_keys_are_scoped_sharded_and_hash_free_of_separators():
    from shared_utilities import entity_keys as ek

    a = ek.idempotency_key("t1", "user-1", "batch#1:ref")
    assert a == ek.idempotency_key("t1", "user-1", "batch#1:ref")
    assert a != ek.idempotency_key("t1", "user-2", "batch#1:ref")
    assert a["PK"].startswith("TENANT#t1#IDEM#") and a["SK"].count("#") == 1
    shards = {ek.idempotency_key("t1", "u", f"k{i}")["PK"] for i in range(200)}
    assert len(shards) == ek.SHARDS
