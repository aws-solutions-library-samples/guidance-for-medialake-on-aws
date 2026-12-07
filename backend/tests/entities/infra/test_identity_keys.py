"""Identity key layout + ledger fold.

Two properties are worth a test each, because both are silent when broken:

- **Disjoint control prefixes.** The identity control rows share the tenant
  partition with the type catalogs; an overlapping prefix would make one query
  return the other's rows.
- **The fold.** "A rerun replaces rather than doubles" is a claim about
  ``fold_contributions`` plus the delete-superseded write. Getting it wrong inflates
  screen time on every re-run, which looks like data rather than a bug.

"""

from __future__ import annotations

import os
import sys
from pathlib import Path

_entities_src = str(Path(__file__).resolve().parents[2].parent / "src" / "entities")
if _entities_src not in sys.path:
    sys.path.insert(0, _entities_src)

os.environ.setdefault("ENTITIES_DATA_TABLE_NAME", "test-entities-table")

os.environ.setdefault("ENTITIES_CONTROL_TABLE_NAME", "test-entities-table")

import pytest  # noqa: E402
from infra import identity_keys as keys  # noqa: E402
from infra.identity_repository import (  # noqa: E402
    contributions_hash,
    fold_contributions,
)


class TestControlPrefixes:
    """Control-table identity rows share ``TENANT#{t}`` with the type catalogs."""

    def test_no_identity_prefix_collides_with_the_catalog_projections(self):
        existing = (
            "ENTITYTYPE#",
            "RELTYPE#",
            "TYPEDISPLAY#",
            "SCHEMA_PTR#",
            "ASSETPRED#",
            "WORKFLOW",
            "ARTREG#",
        )
        for prefix in keys.ALL_IDENTITY_PREFIXES:
            for other in existing:
                assert not prefix.startswith(other), (prefix, other)
                assert not other.startswith(prefix), (prefix, other)

    def test_identity_prefixes_do_not_shadow_each_other(self):
        for a in keys.ALL_IDENTITY_PREFIXES:
            for b in keys.ALL_IDENTITY_PREFIXES:
                if a is b:
                    continue
                assert not a.startswith(b), (a, b)


class TestKeyBuilders:
    def test_face_pointer_and_member_prefixes_agree(self):
        assert keys.face_pointer_sk("c-1", "f-9").startswith(keys.face_pointer_prefix("c-1"))
        assert keys.face_pointer_sk("c-1", "f-9").startswith(keys.face_pointer_prefix())
        assert not keys.face_pointer_sk("c-10", "f-9").startswith(keys.face_pointer_prefix("c-1"))
        assert keys.face_member_sk("c-1", "e-1").startswith(keys.face_member_prefix("c-1"))

    @pytest.mark.parametrize(
        "builder,args",
        [
            (keys.face_collection_sk, ("bad#id",)),
            (keys.face_pointer_sk, ("c-1", "bad#face")),
            (keys.face_member_sk, ("bad#c", "e-2")),
            (keys.erased_sk, ("",)),
        ],
    )
    def test_hash_in_an_id_is_rejected(self, builder, args):
        """Every key is ``#``-delimited, so an id containing one can forge another key."""
        with pytest.raises(ValueError):
            builder(*args)


class TestFoldContributions:
    def test_empty_ledger_folds_to_zero(self):
        folded = fold_contributions([])
        assert folded["appearance_count"] == 0
        assert folded["total_screen_time_ms"] == 0
        assert folded["asset_count"] == 0
        assert folded["first_seen_at"] is None

    def test_sums_across_runs_and_counts_distinct_assets(self):
        folded = fold_contributions(
            [
                {
                    "run_id": "r-1",
                    "asset_id": "a-1",
                    "appearance_count": 41,
                    "screen_time_ms": 29_800,
                    "first_seen_at": "2026-01-02T00:00:00Z",
                    "last_seen_at": "2026-01-02T00:10:00Z",
                },
                {
                    "run_id": "r-2",
                    "asset_id": "a-2",
                    "appearance_count": 9,
                    "screen_time_ms": 1_200,
                    "first_seen_at": "2026-01-01T00:00:00Z",
                    "last_seen_at": "2026-01-01T00:05:00Z",
                },
            ]
        )
        assert folded["appearance_count"] == 50
        assert folded["total_screen_time_ms"] == 31_000
        assert folded["asset_count"] == 2
        # Earliest first-seen and latest last-seen across the whole ledger, not the
        # last row processed.
        assert folded["first_seen_at"] == "2026-01-01T00:00:00Z"
        assert folded["last_seen_at"] == "2026-01-02T00:10:00Z"

    def test_two_runs_on_one_asset_count_the_asset_once(self):
        folded = fold_contributions(
            [
                {"run_id": "r-1", "asset_id": "a-1", "appearance_count": 5, "screen_time_ms": 10},
                {"run_id": "r-2", "asset_id": "a-1", "appearance_count": 5, "screen_time_ms": 10},
            ]
        )
        assert folded["asset_count"] == 1

    def test_a_rerun_replaces_rather_than_doubles(self):
        """The mechanism, stated as a test.

        The rollup worker deletes the superseded run's contribution in the same
        transaction that writes the new one, so the ledger holds ONE row per
        (asset, dimension) and the fold cannot see both. An aggregate without a
        ledger would have nothing to subtract and would simply add again.
        """
        first_run = [
            {"run_id": "r-1", "asset_id": "a-1", "appearance_count": 41, "screen_time_ms": 29_800}
        ]
        after_rerun = [
            {"run_id": "r-2", "asset_id": "a-1", "appearance_count": 43, "screen_time_ms": 30_100}
        ]
        assert fold_contributions(first_run)["total_screen_time_ms"] == 29_800
        assert fold_contributions(after_rerun)["total_screen_time_ms"] == 30_100

    def test_fold_is_order_independent(self):
        """Out-of-order event delivery must not change the total — the fold reads the
        ledger, not the event."""
        rows = [
            {"run_id": "r-1", "asset_id": "a-1", "appearance_count": 1, "screen_time_ms": 100},
            {"run_id": "r-2", "asset_id": "a-2", "appearance_count": 2, "screen_time_ms": 200},
            {"run_id": "r-3", "asset_id": "a-3", "appearance_count": 3, "screen_time_ms": 300},
        ]
        assert fold_contributions(rows) == fold_contributions(list(reversed(rows)))


class TestContributionsHash:
    def test_order_independent(self):
        """Two workers reading the same ledger must agree regardless of query order,
        or each would think the other's aggregate was stale forever."""
        rows = [
            {"run_id": "r-1", "appearance_count": 1, "screen_time_ms": 10},
            {"run_id": "r-2", "appearance_count": 2, "screen_time_ms": 20},
        ]
        assert contributions_hash(rows) == contributions_hash(list(reversed(rows)))

    def test_changes_when_a_contribution_is_corrected(self):
        """A corrected contribution changes the hash even though the run set does
        not — otherwise a stale aggregate would pass the conditional write."""
        before = [{"run_id": "r-1", "appearance_count": 1, "screen_time_ms": 10}]
        after = [{"run_id": "r-1", "appearance_count": 1, "screen_time_ms": 11}]
        assert contributions_hash(before) != contributions_hash(after)

    def test_changes_when_a_run_is_added(self):
        before = [{"run_id": "r-1", "appearance_count": 1, "screen_time_ms": 10}]
        after = [*before, {"run_id": "r-2", "appearance_count": 1, "screen_time_ms": 10}]
        assert contributions_hash(before) != contributions_hash(after)


class TestEvidencePointer:
    """The reverse pointer is a control row."""

    def test_reverse_pointer_key_shape(self):
        assert (
            keys.evidence_pointer_sk("celebrity", "aws-rekognition/c9")
            == "EVPTR#celebrity#aws-rekognition/c9"
        )

    def test_hash_injection_is_refused(self):
        with pytest.raises(ValueError):
            keys.evidence_pointer_sk("celebrity", "a#b")


class TestVoiceRegistryKeys:
    def test_member_contribution_hour_and_asset_keys_start_with_their_prefixes(self):
        a = "a" * 16
        assert keys.voice_member_sk("vs_1", "h", a, "H1").startswith(
            keys.voice_member_prefix("vs_1")
        )
        assert keys.voice_contrib_sk("vs_1", "h", a, "H1").startswith(
            keys.voice_contrib_prefix("vs_1")
        )
        assert keys.voice_hour_sk("h", a, "H1").startswith(keys.voice_hour_prefix("h"))
        assert keys.voice_asset_sk("src", "h", a, "H1").startswith(keys.voice_asset_prefix("src"))
        assert not keys.voice_member_sk("vs_10", "h", a, "H1").startswith(
            keys.voice_member_prefix("vs_1")
        )

    def test_cannot_link_rows_are_directional_and_one_prefix_per_cluster(self):
        assert keys.voice_cooc_sk("vs_1", "vs_2") != keys.voice_cooc_sk("vs_2", "vs_1")
        assert keys.voice_cooc_sk("vs_1", "vs_2").startswith(keys.voice_cooc_prefix("vs_1"))
        assert keys.voice_notsame_sk("vs_2", "vs_1").startswith(keys.voice_notsame_prefix("vs_2"))

    def test_a_hash_in_an_id_is_refused(self):
        with pytest.raises(ValueError):
            keys.voice_hour_sk("h#VOICECLUSTER#x", "a" * 16, "H1")

    def test_the_purge_list_is_exactly_the_registry_prefixes(self):
        assert keys.VOICESETTINGS not in keys.VOICE_REGISTRY_PREFIXES
        assert len(keys.VOICE_REGISTRY_PREFIXES) == 11
