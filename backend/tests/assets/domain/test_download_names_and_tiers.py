"""Download names and storage-tier classification."""

from __future__ import annotations

import pytest
from domain.download_names import (
    NameAllocator,
    content_disposition,
    sanitize_path,
    sanitize_segment,
)
from domain.storage_tier import (
    RetrievalTier,
    StorageTier,
    Tier,
    classify_head,
    classify_location,
    parse_retrieval_tier,
    restore_expired,
    storage_tier_for,
)


class TestNames:
    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            ("../../etc/passwd", "etc/passwd"),
            ("/abs/path.mov", "abs/path.mov"),
            ("a\\b\\c.txt", "a/b/c.txt"),
            ("..", "file"),
            ("", "file"),
        ],
    )
    def test_paths_cannot_escape_the_archive(self, raw: str, expected: str) -> None:
        assert sanitize_path(raw) == expected

    def test_forbidden_characters_and_reserved_names(self) -> None:
        assert sanitize_segment('a<b>:c"d|e?f*.mov') == "a_b__c_d_e_f_.mov"
        assert sanitize_segment("CON.txt") == "_CON.txt"
        assert sanitize_segment("  .hidden.  ") == "hidden"

    def test_long_names_keep_their_extension(self) -> None:
        name = sanitize_segment("x" * 400 + ".mov")
        assert name.endswith(".mov")
        assert len(name.encode()) <= 200

    def test_allocator_dedupes_case_insensitively(self) -> None:
        alloc = NameAllocator()
        assert alloc.allocate("Clip.mp4") == "Clip.mp4"
        assert alloc.allocate("clip.mp4") == "clip (2).mp4"
        assert alloc.allocate("CLIP.mp4") == "CLIP (3).mp4"
        assert alloc.allocate("dir/clip.mp4") == "dir/clip.mp4"

    def test_content_disposition_carries_utf8_and_an_ascii_fallback(self) -> None:
        value = content_disposition('Café "final".mov')
        assert value.startswith('attachment; filename="Cafe _final_.mov"')
        assert "filename*=UTF-8''Caf%C3%A9%20_final_.mov" in value


class TestTiers:
    @pytest.mark.parametrize(
        ("cls", "tier"),
        [
            ("STANDARD", Tier.HOT),
            (None, Tier.HOT),
            ("STANDARD_IA", Tier.HOT),
            ("INTELLIGENT_TIERING", Tier.HOT),
            ("GLACIER_IR", Tier.INSTANT),
            ("GLACIER", Tier.ARCHIVED),
            ("DEEP_ARCHIVE", Tier.ARCHIVED),
        ],
    )
    def test_classes(self, cls, tier) -> None:
        assert classify_head(cls).tier is tier

    def test_glacier_ir_needs_no_restore(self) -> None:
        info = classify_head("GLACIER_IR")
        assert info.readable and not info.needs_restore and info.retrieval_options() == []

    def test_restore_header_states(self) -> None:
        assert (
            classify_head("GLACIER", restore_header='ongoing-request="true"').tier is Tier.RESTORING
        )
        done = classify_head(
            "GLACIER",
            restore_header='ongoing-request="false", expiry-date="Fri, 21 Dec 2026 00:00:00 GMT"',
        )
        assert done.tier is Tier.RESTORED and done.readable
        assert done.restore_expiry == "Fri, 21 Dec 2026 00:00:00 GMT"

    def test_intelligent_tiering_archive_tiers(self) -> None:
        archive = classify_head("INTELLIGENT_TIERING", archive_status="ARCHIVE_ACCESS")
        assert archive.tier is Tier.ARCHIVED and not archive.restore_takes_days
        assert RetrievalTier.EXPEDITED in archive.retrieval_options()
        deep = classify_head("INTELLIGENT_TIERING", archive_status="DEEP_ARCHIVE_ACCESS")
        assert RetrievalTier.EXPEDITED not in deep.retrieval_options()

    def test_deep_archive_has_no_expedited(self) -> None:
        info = classify_head("DEEP_ARCHIVE")
        assert info.wait_minutes(RetrievalTier.EXPEDITED) is None
        assert info.wait_minutes(RetrievalTier.STANDARD) == (60, 720)
        assert info.restore_takes_days

    def test_stored_location_fallback(self) -> None:
        assert classify_location(
            {"storage_class": "GLACIER", "storage_status": "restore_completed"}
        ).readable
        assert classify_location(
            {"storage_class": "GLACIER", "storage_status": "available"}
        ).needs_restore

    def test_a_restore_status_on_a_stale_online_class_is_trusted(self) -> None:
        # The Worker records the class at registration; S3 only restores archived
        # objects, so a restore status proves the stored class is out of date.
        assert classify_location({"storage_status": "restore_initiated"}).tier is Tier.RESTORING
        assert classify_location({"storage_status": "restore_expired"}).tier is Tier.ARCHIVED
        assert classify_location({"storage_status": "restore_completed"}).readable

    def test_an_expired_restore_reads_as_offline_again(self) -> None:
        loc = {
            "storage_class": "DEEP_ARCHIVE",
            "storage_status": "restore_completed",
            "restore_expiry": "2026-01-02T00:00:00Z",
        }
        assert classify_location(loc, now_iso="2026-01-01T00:00:00Z").tier is Tier.RESTORED
        assert classify_location(loc, now_iso="2026-01-03T00:00:00Z").tier is Tier.ARCHIVED
        # No clock: the stored status is believed.
        assert classify_location(loc).tier is Tier.RESTORED

    def test_restore_expiry_understands_both_spellings(self) -> None:
        assert restore_expired("Fri, 21 Dec 2026 00:00:00 GMT", "2026-12-22T00:00:00Z")
        assert not restore_expired("Fri, 21 Dec 2026 00:00:00 GMT", "2026-12-20T00:00:00Z")
        assert not restore_expired("garbage", "2026-12-20T00:00:00Z")
        assert not restore_expired(None, "2026-12-20T00:00:00Z")

    def test_intelligent_tiering_access_tier_on_a_stored_location(self) -> None:
        archived = classify_location(
            {"storage_class": "INTELLIGENT_TIERING", "access_tier": "ARCHIVE_ACCESS"}
        )
        assert archived.tier is Tier.ARCHIVED and archived.family == "IT_ARCHIVE"
        assert archived.storage_tier is StorageTier.OFFLINE
        frequent = classify_location(
            {"storage_class": "INTELLIGENT_TIERING", "access_tier": "FREQUENT_ACCESS"}
        )
        assert frequent.readable and frequent.storage_tier is StorageTier.ONLINE

    def test_retrieval_parse(self) -> None:
        assert parse_retrieval_tier("bulk", default=RetrievalTier.STANDARD) is RetrievalTier.BULK
        assert parse_retrieval_tier(None, default=RetrievalTier.STANDARD) is RetrievalTier.STANDARD
        with pytest.raises(ValueError):
            parse_retrieval_tier("fast", default=RetrievalTier.STANDARD)


class TestStorageTiers:
    @pytest.mark.parametrize(
        ("cls", "access", "tier"),
        [
            ("STANDARD", None, StorageTier.ONLINE),
            (None, None, StorageTier.ONLINE),
            ("INTELLIGENT_TIERING", None, StorageTier.ONLINE),
            ("INTELLIGENT_TIERING", "FREQUENT_ACCESS", StorageTier.ONLINE),
            ("INTELLIGENT_TIERING", "ARCHIVE_INSTANT_ACCESS", StorageTier.ONLINE),
            ("INTELLIGENT_TIERING", "ARCHIVE_ACCESS", StorageTier.OFFLINE),
            ("INTELLIGENT_TIERING", "DEEP_ARCHIVE_ACCESS", StorageTier.OFFLINE),
            ("STANDARD_IA", None, StorageTier.NEARLINE),
            ("ONEZONE_IA", None, StorageTier.NEARLINE),
            ("GLACIER_IR", None, StorageTier.NEARLINE),
            ("GLACIER", None, StorageTier.OFFLINE),
            ("DEEP_ARCHIVE", None, StorageTier.OFFLINE),
            ("SOMETHING_NEW", None, StorageTier.ONLINE),
        ],
    )
    def test_class_to_storage_tier(self, cls, access, tier) -> None:
        assert storage_tier_for(cls, access) is tier

    def test_tier_info_carries_the_storage_tier(self) -> None:
        assert classify_head("GLACIER").storage_tier is StorageTier.OFFLINE
        assert classify_head("GLACIER_IR").storage_tier is StorageTier.NEARLINE
        assert (
            classify_head("INTELLIGENT_TIERING", archive_status="ARCHIVE_ACCESS").storage_tier
            is StorageTier.OFFLINE
        )


class TestVariantLabel:
    def test_reads_the_aspect_ratio_the_register_step_writes(self) -> None:
        from domain.download_jobs import variant_label

        assert variant_label({"aspectRatio": "9x16"}) == "9x16"
        assert variant_label({"aspect_ratio": "1.91x1"}) == "1.91x1"
        # Never a ':' in a file name (Windows), and nothing but name-safe characters.
        assert variant_label({"aspectRatio": "16:9"}) == "16x9"
        assert variant_label({"aspectRatio": " 4x5 / odd"}) == "4x5odd"
        assert variant_label({"aspectRatio": ""}) == ""
        assert variant_label({"height": 1080}) == ""
        assert variant_label(None) == ""
        assert variant_label({"aspectRatio": 9}) == ""

    def test_names_carry_the_variant_only_for_copies(self) -> None:
        from domain.download_jobs import file_name_for, folder_name_for

        assert (
            file_name_for(
                title="Clip.mp4",
                key="k/reframe_9x16.mp4",
                purpose="proxy/reframe",
                is_original=False,
                variant="9x16",
            )
            == "Clip (reframe 9x16).mp4"
        )
        assert (
            file_name_for(
                title="Clip.mp4",
                key="k/Clip.mp4",
                purpose="source/original",
                is_original=True,
                variant="9x16",
            )
            == "Clip.mp4"
        )
        assert (
            folder_name_for(
                title="Clip.mp4",
                key="k/x",
                purpose="still/filmstrip",
                is_original=False,
                variant="1x1",
            )
            == "Clip (filmstrip 1x1)"
        )
