from infra import keys


def test_asset_pk():
    assert keys.asset_pk("t1", "a1") == "TENANT#t1#ASSET#a1"


def test_sort_keys():
    assert keys.sk_meta_core() == "META#CORE"
    assert keys.sk_representation("rep1") == "REP#rep1#META"
    assert keys.sk_component("rep1", "c1") == "REP#rep1#COMP#c1"
    assert keys.sk_location("rep1", "c1", "l1") == "REP#rep1#COMP#c1#LOC#l1"
    assert keys.sk_relationship("USES", "a2") == "REL#USES#a2"


def test_gsi1_keys():
    assert keys.gsi1_location("t1", "s3", "s3://b/k") == "TENANT#t1#LOC#s3#s3://b/k"
    assert keys.gsi1_hash("t1", "CRC64NVME", "deadbeef") == "TENANT#t1#HASH#CRC64NVME:deadbeef"
    assert keys.gsi1_refasset("t1", "a2") == "TENANT#t1#REFASSET#a2"


def test_rephist_keys():
    # Representation versions are their own partition, keyed by storage order then id.
    assert keys.rephist_pk("t1", "a1") == "TENANT#t1#ASSET#a1#REPHIST"
    assert (
        keys.sk_rephist("rep-abc", "2026-01-01T00:00:00Z#00000A", "01J")
        == "rep-abc#2026-01-01T00:00:00Z#00000A#01J"
    )
    assert keys.sk_rephist("rep-abc", "2026-01-01T00:00:00Z#", "01J").startswith(
        keys.sk_rephist_prefix("rep-abc")
    )
    # The trailing '#' keeps rep-1's versions out of rep-10's prefix.
    assert not keys.sk_rephist("rep-10", "2026-01-01T00:00:00Z#", "01J").startswith(
        keys.sk_rephist_prefix("rep-1")
    )
    # Storage order: an earlier object modified time sorts first.
    assert keys.sk_rephist("rep-abc", "2026-01-01T00:00:00Z#", "01Z") < keys.sk_rephist(
        "rep-abc", "2026-02-01T00:00:00Z#", "01A"
    )


def test_emb_keys():
    # Embedded blocks are their own partition, keyed by version id; parts share the prefix.
    assert keys.emb_pk("t1", "a1") == "TENANT#t1#ASSET#a1#EMB"
    assert keys.sk_emb_block("rep1", "01J", "exif") == "rep1#01J#exif"
    assert keys.sk_emb_part("rep1", "01J", "exif", 3) == "rep1#01J#exif#P3"
    assert keys.sk_emb_part("rep1", "01J", "exif", 3).startswith(
        keys.sk_emb_part_prefix("rep1", "01J", "exif")
    )
    assert keys.sk_emb_block("rep1", "01J", "exif").startswith(
        keys.sk_emb_version_prefix("rep1", "01J")
    )


def test_repstate_keys():
    # Restore and placement requests and derivative slots sit on REPSTATE.
    assert keys.repstate_pk("t1", "a1") == "TENANT#t1#ASSET#a1#REPSTATE"
    assert keys.sk_restore_request("rep1") == "rep1#RESTORE"
    assert keys.sk_placement_request("rep1") == "rep1#TIER"
    assert keys.sk_derivative_slot("rep1", "01J") == "rep1#SRC#01J"
    assert keys.sk_derivative_slot("rep1", "01J").startswith(keys.sk_derivative_slot_prefix("rep1"))


def test_no_version_or_request_row_is_in_the_rep_range():
    # get_asset_tree reads begins_with REP# without a filter: only META, COMP and LOC
    # rows may live there.
    for sk in (
        keys.sk_rephist("rep1", "2026-01-01T00:00:00Z#", "01J"),
        keys.sk_emb_block("rep1", "01J", "exif"),
        keys.sk_restore_request("rep1"),
        keys.sk_placement_request("rep1"),
        keys.sk_derivative_slot("rep1", "01J"),
    ):
        assert not sk.startswith("REP#"), sk


def test_lane_families_are_disjoint():
    # On a lane partition the chunk read (begins_with C#) must never pick up history,
    # version, pending or summary items, and a chunk's continuation part is told apart.
    chunk = keys.sk_chunk(29353334)
    assert chunk.startswith(keys.sk_chunk_prefix()) and keys.is_chunk_base_sk(chunk)
    assert not keys.is_chunk_base_sk(keys.sk_chunk_part(29353334, 1))
    for other in (
        keys.sk_history(29353334, 41),
        keys.sk_version(41),
        keys.sk_append(42),
        keys.sk_pending(43),
        keys.sk_pending_rows(43, 29353334),
        keys.sk_sum_hour(489222),
        keys.sk_sum_day(20384),
        keys.sk_lane_state(),
    ):
        assert not other.startswith(keys.sk_chunk_prefix()), other


def test_sk_meta_versioning_keys():
    # META#NS# shares the META# prefix with META#CORE — exact literals matter.
    # Version numbers are zero-padded (ported) so the SK range
    # sorts numerically in the DB as well as via the client-side sort.
    # because get_asset_tree excludes these rows by entity_type, not SK range.
    assert keys.sk_meta_version("dc", 1) == "META#NS#dc#VERSION#000000000001"
    assert keys.sk_meta_version("dc", 10) == "META#NS#dc#VERSION#000000000010"
    # Zero-padding makes lexical SK order == numeric version order (2 < 10).
    assert keys.sk_meta_version("dc", 2) < keys.sk_meta_version("dc", 10)
    assert keys.sk_meta_alias("dc") == "META#NS#dc#ALIAS"
    assert not keys.sk_meta_core().startswith("META#NS#")


def test_locptr_keys():
    # Strongly-consistent base-table identity pointer (supersedes LOC#-for-identity).
    assert keys.locptr_pk("t1", "s3", "s3://b/k.mp4") == "TENANT#t1#LOCPTR#s3#s3://b/k.mp4"
    assert keys.sk_locptr() == "LOCPTR"


def test_hashclaim_keys():
    # Per-connector within-connector concurrent-duplicate content claim.
    assert keys.hashclaim_pk("t1", "conn-1", "deadbeef") == "TENANT#t1#HASHCLAIM#conn-1#deadbeef"
    assert keys.sk_hashclaim() == "HASHCLAIM"


def test_review_candidate_keys():
    # Dedicated duplicate-review store, tenant-partitioned.
    assert keys.review_candidate_pk("t1", "drc-1") == "TENANT#t1#REVIEW#drc-1"
    assert keys.sk_review_candidate() == "CANDIDATE"
    assert keys.gsi1_review("t1") == "TENANT#t1#REVIEW"


class TestLaneKeys:
    """A lane has its own partition; its sort keys sort by time."""

    def test_lane_pk_is_outside_the_asset_partition_and_round_trips(self):
        from infra import keys

        pk = keys.lane_pk("t1", "a1", "audio.transcript")
        assert pk == "TENANT#t1#ASSET#a1#LANE#audio.transcript"
        assert pk != keys.asset_pk("t1", "a1")
        assert keys.lane_identity_from_pk(pk) == ("t1", "a1", "audio.transcript")
        assert keys.lane_identity_from_pk(keys.asset_pk("t1", "a1")) is None

    def test_chunk_history_and_summary_keys_sort_numerically(self):
        from infra import keys

        assert keys.sk_chunk(29_888_641) < keys.sk_chunk(29_888_642) < keys.sk_chunk(10**12)
        assert keys.sk_history(5, 41) < keys.sk_history(5, 42) < keys.sk_history(6, 1)
        assert keys.sk_history(5, 42).startswith(keys.sk_history_prefix(5))
        assert keys.sk_sum_hour(498_144) < keys.sk_sum_hour(498_145)
        assert keys.sk_sum_day(20_756) < keys.sk_sum_day(20_757)
        assert (
            keys.sk_pending_rows(43, 7) < keys.sk_pending_rows(43, 8) < keys.sk_pending_rows(44, 0)
        )
        assert keys.sk_version(41) < keys.sk_version(42)
        assert keys.sk_append(1) == "VA#000000000001"

    def test_chunk_parts_and_the_base_item_are_told_apart(self):
        from infra import keys

        base, part = keys.sk_chunk(7), keys.sk_chunk_part(7, 2)
        assert (
            part.startswith(base)
            and keys.is_chunk_base_sk(base)
            and not keys.is_chunk_base_sk(part)
        )
        assert (
            keys.chunk_of_sk(base)
            == keys.chunk_of_sk(part)
            == keys.chunk_of_sk(keys.sk_history(7, 3))
            == 7
        )

    def test_families_do_not_collide(self):
        from infra import keys

        prefixes = [
            keys.sk_chunk_prefix(),
            keys.sk_history_prefix(0)[:2],
            keys.sk_version_prefix(),
            keys.sk_append_prefix(),
            keys.sk_pending_prefix(),
            keys.sk_pending_rows_prefix(0)[:2],
            keys.sk_sum_hour_prefix(),
            keys.sk_sum_day_prefix(),
            keys.sk_lane_state(),
        ]
        for a in prefixes:
            for b in prefixes:
                if a != b:
                    assert not (a.startswith(b) and b != "SUM#"), (a, b)
        assert keys.sk_lane_directory("audio.transcript") == "LANE#audio.transcript"
        assert keys.rephist_pk("t1", "a1").endswith("#REPHIST") and keys.emb_pk(
            "t1", "a1"
        ).endswith("#EMB")
