"""The proxy mirror: exactly the proxies, idempotent, and stale copies removed."""

from __future__ import annotations

import boto3
import pytest
from infra.kb_source_mirror import mirror_tenant_proxies
from moto import mock_aws

SRC = "derived"
DST = "supplemental"


@pytest.fixture
def s3():
    with mock_aws():
        c = boto3.client("s3", region_name="us-east-1")
        c.create_bucket(Bucket=SRC)
        c.create_bucket(Bucket=DST)
        yield c


def _put(s3, key, body=b"x"):
    s3.put_object(Bucket=SRC, Key=key, Body=body)


def _mirror_keys(s3):
    return sorted(
        o["Key"] for o in s3.list_objects_v2(Bucket=DST, Prefix="kb-source/").get("Contents", [])
    )


class TestSelection:
    def test_only_proxies_are_mirrored_never_tiles_or_sidecars(self, s3):
        base = "tenant/t-1/assets/a1/representations/r1/v1/"
        for name in (
            "proxy.mp4",
            "proxy.mp3",
            "proxy.webp",
            "thumb-320.webp",
            "thumb-640.jpg",
            "thumbnails.vtt",
            "sprite.jpg",
            "captions.itt",
        ):
            _put(s3, base + name)
        _put(s3, "tenant/t-OTHER/assets/z/representations/r/v1/proxy.mp4")  # another tenant
        r = mirror_tenant_proxies(
            tenant_id="t-1", source_bucket=SRC, target_bucket=DST, include_images=True, s3=s3
        )
        assert _mirror_keys(s3) == [
            "kb-source/t-1/assets/a1/representations/r1/proxy.mp3",
            "kb-source/t-1/assets/a1/representations/r1/proxy.mp4",
            "kb-source/t-1/assets/a1/representations/r1/proxy.webp",
        ]
        assert (r.scanned, r.selected, r.copied, r.deleted) == (8, 3, 3, 0)

    def test_images_can_be_left_out(self, s3):
        base = "tenant/t-1/assets/a1/representations/r1/v1/"
        _put(s3, base + "proxy.mp4")
        _put(s3, base + "proxy.webp")
        mirror_tenant_proxies(
            tenant_id="t-1", source_bucket=SRC, target_bucket=DST, include_images=False, s3=s3
        )
        assert _mirror_keys(s3) == ["kb-source/t-1/assets/a1/representations/r1/proxy.mp4"]


class TestIdempotenceAndDeletion:
    def test_unchanged_objects_are_not_recopied(self, s3):
        _put(s3, "tenant/t-1/assets/a1/representations/r1/v1/proxy.mp4", b"v1")
        first = mirror_tenant_proxies(
            tenant_id="t-1", source_bucket=SRC, target_bucket=DST, include_images=True, s3=s3
        )
        second = mirror_tenant_proxies(
            tenant_id="t-1", source_bucket=SRC, target_bucket=DST, include_images=True, s3=s3
        )
        assert (first.copied, first.unchanged) == (1, 0)
        assert (second.copied, second.unchanged) == (0, 1)

    def test_a_changed_object_is_recopied(self, s3):
        key = "tenant/t-1/assets/a1/representations/r1/v1/proxy.mp4"
        _put(s3, key, b"v1")
        mirror_tenant_proxies(
            tenant_id="t-1", source_bucket=SRC, target_bucket=DST, include_images=True, s3=s3
        )
        _put(s3, key, b"v2-different")
        r = mirror_tenant_proxies(
            tenant_id="t-1", source_bucket=SRC, target_bucket=DST, include_images=True, s3=s3
        )
        assert r.copied == 1
        assert (
            s3.get_object(Bucket=DST, Key="kb-source/t-1/assets/a1/representations/r1/proxy.mp4")[
                "Body"
            ].read()
            == b"v2-different"
        )

    def test_a_deleted_source_removes_its_mirror(self, s3):
        """So the KB's dataDeletionPolicy: DELETE drops it on the next sync."""
        _put(s3, "tenant/t-1/assets/a1/representations/r1/v1/proxy.mp4")
        _put(s3, "tenant/t-1/assets/a2/representations/r2/v1/proxy.mp4")
        mirror_tenant_proxies(
            tenant_id="t-1", source_bucket=SRC, target_bucket=DST, include_images=True, s3=s3
        )
        s3.delete_object(Bucket=SRC, Key="tenant/t-1/assets/a2/representations/r2/v1/proxy.mp4")
        r = mirror_tenant_proxies(
            tenant_id="t-1", source_bucket=SRC, target_bucket=DST, include_images=True, s3=s3
        )
        assert r.deleted == 1
        assert _mirror_keys(s3) == ["kb-source/t-1/assets/a1/representations/r1/proxy.mp4"]


class TestCopyBudget:
    """A pass that runs out of time hands the rest to the next one — and says so.

    Sequential copies of 700–900 MB proxies blew the worker's 300 s timeout after two or three, the runtime killed the
    function mid-copy, and the ingestion job that follows a complete mirror never ran.
    """

    def _seed(self, s3, n: int) -> None:
        for i in range(n):
            _put(s3, f"tenant/t-1/assets/a{i}/representations/r/v1/proxy.mp4", f"v{i}".encode())

    def test_a_complete_pass_reports_nothing_remaining(self, s3):
        self._seed(s3, 5)

        r = mirror_tenant_proxies(
            tenant_id="t-1", source_bucket=SRC, target_bucket=DST, include_images=True, s3=s3
        )

        assert r.copied == 5
        assert r.remaining == 0
        assert r.complete is True

    def test_an_exhausted_budget_stops_copying_and_reports_the_rest(self, s3, monkeypatch):
        self._seed(s3, 6)
        # A clock that is already past any deadline: every copy sees the budget spent.
        # `max(budget, 1.0)` means the deadline is at least one second out, so the clock
        # has to jump, not merely start late.
        from infra import kb_source_mirror

        ticks = iter([0.0] + [10_000.0] * 100)
        monkeypatch.setattr(kb_source_mirror.time, "monotonic", lambda: next(ticks))

        r = mirror_tenant_proxies(
            tenant_id="t-1",
            source_bucket=SRC,
            target_bucket=DST,
            include_images=True,
            s3=s3,
            budget_seconds=1.0,
        )

        assert r.copied == 0
        assert r.remaining == 6
        assert r.complete is False

    def test_the_next_pass_resumes_where_the_last_stopped(self, s3, monkeypatch):
        self._seed(s3, 4)
        from infra import kb_source_mirror

        # First pass: budget already gone — nothing copies.
        ticks = iter([0.0] + [10_000.0] * 100)
        monkeypatch.setattr(kb_source_mirror.time, "monotonic", lambda: next(ticks))
        first = mirror_tenant_proxies(
            tenant_id="t-1", source_bucket=SRC, target_bucket=DST, include_images=True, s3=s3
        )
        assert first.remaining == 4

        # Second pass with a real clock: copies everything the first left behind, and
        # nothing it did not — the ETag skip is what makes the passes add up.
        monkeypatch.undo()
        second = mirror_tenant_proxies(
            tenant_id="t-1", source_bucket=SRC, target_bucket=DST, include_images=True, s3=s3
        )
        assert second.copied == 4
        assert second.remaining == 0
        assert len(_mirror_keys(s3)) == 4

    def test_stale_copies_are_kept_until_the_mirror_is_complete(self, s3, monkeypatch):
        """Deleting mid-way would leave the prefix neither the old corpus nor the new."""
        _put(s3, "tenant/t-1/assets/old/representations/r/v1/proxy.mp4", b"old")
        mirror_tenant_proxies(
            tenant_id="t-1", source_bucket=SRC, target_bucket=DST, include_images=True, s3=s3
        )
        s3.delete_object(Bucket=SRC, Key="tenant/t-1/assets/old/representations/r/v1/proxy.mp4")
        self._seed(s3, 3)

        from infra import kb_source_mirror

        ticks = iter([0.0] + [10_000.0] * 100)
        monkeypatch.setattr(kb_source_mirror.time, "monotonic", lambda: next(ticks))
        partial = mirror_tenant_proxies(
            tenant_id="t-1", source_bucket=SRC, target_bucket=DST, include_images=True, s3=s3
        )

        assert partial.complete is False
        assert partial.deleted == 0
        assert "kb-source/t-1/assets/old/representations/r/proxy.mp4" in _mirror_keys(s3)


class TestPurgedAssets:
    """A permanently deleted asset leaves its proxies in Derived; the KB must drop them."""

    def _two_assets(self, s3):
        for a in ("live", "purged"):
            _put(s3, f"tenant/t-1/assets/{a}/representations/r/v1/proxy.mp4")

    def test_a_proxy_of_an_asset_that_no_longer_exists_is_not_mirrored(self, s3):
        self._two_assets(s3)
        r = mirror_tenant_proxies(
            tenant_id="t-1",
            source_bucket=SRC,
            target_bucket=DST,
            include_images=True,
            s3=s3,
            live_asset_ids={"live"},
        )
        assert _mirror_keys(s3) == ["kb-source/t-1/assets/live/representations/r/proxy.mp4"]
        assert r.selected == 1

    def test_an_existing_mirror_copy_of_a_purged_asset_is_removed(self, s3):
        """Seen on a test deployment: 76 copies of 38 purged programmes, re-embedded every sync."""
        self._two_assets(s3)
        mirror_tenant_proxies(
            tenant_id="t-1", source_bucket=SRC, target_bucket=DST, include_images=True, s3=s3
        )  # before the purge
        assert len(_mirror_keys(s3)) == 2
        r = mirror_tenant_proxies(
            tenant_id="t-1",
            source_bucket=SRC,
            target_bucket=DST,
            include_images=True,
            s3=s3,
            live_asset_ids={"live"},
        )
        assert _mirror_keys(s3) == ["kb-source/t-1/assets/live/representations/r/proxy.mp4"]
        assert r.deleted == 1

    def test_liveness_is_asked_once_about_exactly_the_candidates(self, s3):
        """Bounded by the Derived listing, not a tenant enumeration."""
        self._two_assets(s3)
        asked = []

        def liveness(ids):
            asked.append(set(ids))
            return {"live"}

        mirror_tenant_proxies(
            tenant_id="t-1",
            source_bucket=SRC,
            target_bucket=DST,
            include_images=True,
            s3=s3,
            liveness=liveness,
        )
        assert asked == [{"live", "purged"}]
        assert _mirror_keys(s3) == ["kb-source/t-1/assets/live/representations/r/proxy.mp4"]

    def test_liveness_answering_unknown_keeps_the_key_layout_behaviour(self, s3):
        self._two_assets(s3)
        mirror_tenant_proxies(
            tenant_id="t-1",
            source_bucket=SRC,
            target_bucket=DST,
            include_images=True,
            s3=s3,
            liveness=lambda _ids: None,
        )
        assert len(_mirror_keys(s3)) == 2

    def test_none_means_unknown_and_keeps_the_key_layout_behaviour(self, s3):
        """An unreadable index must never read as 'every asset is gone' and wipe the corpus."""
        self._two_assets(s3)
        mirror_tenant_proxies(
            tenant_id="t-1",
            source_bucket=SRC,
            target_bucket=DST,
            include_images=True,
            s3=s3,
            live_asset_ids=None,
        )
        assert len(_mirror_keys(s3)) == 2
