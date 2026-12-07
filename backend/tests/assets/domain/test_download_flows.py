"""End-to-end download flows over in-memory ports: direct, zip, sidecars, restore, fan-out."""

from __future__ import annotations

import json

import pytest
from domain.download_jobs import (
    DownloadLimits,
    JobState,
    SelectionItem,
    parse_retrieval_request_id,
    retrieval_request_id,
)
from domain.download_ports import RetrievalRefused
from domain.download_service import (
    DownloadConflictError,
    DownloadForbiddenError,
    DownloadLimitError,
    DownloadNotFoundError,
    NothingToDownloadError,
)
from domain.download_worker import RETRIEVAL_START_GRACE_SECONDS

from tests.assets.domain.download_fakes import SRC, Ctx, World, legacy_restore_required_job


def _items(*ids, **kw):
    return [SelectionItem(asset_id=i, **kw) for i in ids]


class TestDirect:
    def test_single_hot_file_is_presigned_without_a_job(self) -> None:
        w = World()
        w.asset("a1", "Interview.mov", proxy=b"p" * 5)
        out = w.service.start(Ctx(), _items("a1"))
        assert out["mode"] == "direct"
        assert out["files"][0]["filename"] == "Interview (viewing).mp4"
        assert w.jobs.jobs == {} and w.queue.messages == []

    def test_always_job_makes_a_ready_direct_job_instead(self) -> None:
        """A pipeline step acting for the user has nowhere to put a URL minted now."""
        w = World()
        w.asset("a1", "Interview.mov", proxy=b"p" * 5)
        out = w.service.start(Ctx(), _items("a1"), always_job=True, archive_name="Social")
        assert out["mode"] == "job"
        job = out["job"]
        assert job["kind"] == "direct" and job["state"] == "ready"
        assert job["name"] == "Social"
        assert w.queue.messages == []  # nothing to restore, render or zip
        # The worker never sees this job, so the API announces it itself.
        ready = [e for e in w.events if type(e).__name__ == "DownloadReady"]
        assert len(ready) == 1 and ready[0].job_id == job["job_id"] and ready[0].kind == "direct"
        # The user mints when they click, as for a zip.
        minted = w.service.mint_urls(Ctx(), job["job_id"])
        assert minted["files"][0]["filename"] == "Interview (viewing).mp4"
        # A repeat hands the same ready job back.
        again = w.service.start(Ctx(), _items("a1"), always_job=True, archive_name="Social")
        assert again["reused"] is True and again["job"]["job_id"] == job["job_id"]

    def test_pinned_original_keeps_its_own_name(self) -> None:
        w = World()
        w.asset("a1", "Interview.mov", proxy=b"p")
        out = w.service.start(Ctx(), _items("a1", representation_id="a1-orig"))
        assert out["files"][0]["filename"] == "Interview.mov"

    def test_missing_asset_is_rejected_per_item(self) -> None:
        w = World()
        w.asset("a1", "One.mov")
        out = w.service.start(Ctx(), _items("a1", "nope"))
        assert out["mode"] == "direct"
        assert out["rejected"] == [
            {"asset_id": "nope", "code": "ASSET_NOT_FOUND", "reason": "asset not found"}
        ]

    def test_nothing_downloadable_is_an_error(self) -> None:
        with pytest.raises(NothingToDownloadError):
            World().service.start(Ctx(), _items("nope"))


class TestZip:
    def test_several_assets_zip_in_process_with_unique_names(self) -> None:
        w = World()
        w.asset("a1", "Clip.mov", files={"k/a1.mov": b"one" * 100})
        w.asset("a2", "clip.mov", files={"k/a2.mov": b"two" * 100})
        out = w.service.start(Ctx(), _items("a1", "a2"))
        assert out["mode"] == "job" and out["job"]["state"] == "queued"
        w.queue.drain(w.worker)
        job = w.jobs.get_job("t1", out["job"]["job_id"])
        assert job["state"] == "ready"
        with w.zip_of(job["job_id"]) as zf:
            assert zf.testzip() is None
            assert sorted(zf.namelist()) == ["Clip.mov", "clip (2).mov"]
        assert [type(e).__name__ for e in w.events] == ["DownloadReady"]
        # scratch is gone; the CRC is cached on both Locations for next time
        assert not any(k[1].startswith("work/") for k in w.storage.objects)
        assert {u[0] for u in w.assets.location_updates if "zip_crc32" in u[1]} == {
            "a1-orig-c0-l",
            "a2-orig-c0-l",
        }

    def test_multi_component_asset_zips_into_a_folder(self) -> None:
        w = World()
        w.asset("a1", "Package.mxf", files={"p/video.mxf": b"v" * 50, "p/audio.wav": b"a" * 30})
        out = w.service.start(Ctx(), _items("a1"))
        w.queue.drain(w.worker)
        with w.zip_of(out["job"]["job_id"]) as zf:
            assert sorted(zf.namelist()) == ["Package/audio.wav", "Package/video.mxf"]

    def _filmstrip(self, w: World, frames: int = 3) -> None:
        """The shape the video pipeline registers: a WebVTT index plus ONE folder Location."""
        prefix = "a1/strip/v1/"
        for i in range(frames):
            w.storage.add(
                SRC, f"{prefix}frame_.{i:07d}.jpg", bytes([i]) * 40, content_type="image/jpeg"
            )
        w.storage.add(SRC, f"{prefix}thumbnails.vtt", b"WEBVTT\n", content_type="text/vtt")
        w.assets.add_asset(
            "a1",
            "Clip.mp4",
            [
                {
                    "id": "strip",
                    "purposes": ["still/filmstrip"],
                    "structure": "frame_sequence",
                    "components": [
                        {"uri": f"s3://{SRC}/{prefix}thumbnails.vtt", "role": "index"},
                        {"uri": f"s3://{SRC}/{prefix}", "role": "frames"},
                    ],
                }
            ],
        )

    def test_frame_sequence_prefix_location_is_listed_not_headed(self) -> None:
        w = World()
        self._filmstrip(w)
        out = w.service.start(Ctx(), _items("a1", representation_id="strip"))
        assert out["mode"] == "job", out
        assert out["rejected"] == []
        w.queue.drain(w.worker)
        with w.zip_of(out["job"]["job_id"]) as zf:
            names = sorted(zf.namelist())
            assert zf.read(next(n for n in names if n.endswith("0000002.jpg"))) == bytes([2]) * 40
        folder = names[0].split("/")[0]
        assert all(n.startswith(f"{folder}/") for n in names), names
        # The index file lives under the prefix too, but appears once, not twice.
        assert sum(n.endswith("thumbnails.vtt") for n in names) == 1, names
        assert len(names) == 4, names

    def test_listed_frames_are_not_headed_one_by_one(self) -> None:
        # Found on a test deployment: 1,895 HEADs took 9.8 s of the API's 29 s budget.
        w = World()
        self._filmstrip(w, frames=40)
        w.storage.heads = 0
        out = w.service.start(Ctx(), _items("a1", representation_id="strip"))
        assert out["mode"] == "job"
        assert w.storage.heads <= 1, "only the non-listed index component needs a HEAD"
        w.queue.drain(w.worker)
        with w.zip_of(out["job"]["job_id"]) as zf:
            assert len(zf.namelist()) == 41

    def test_archived_listed_frames_are_still_headed(self) -> None:
        w = World()
        self._filmstrip(w, frames=3)
        for (bucket, key), obj in w.storage.objects.items():
            if key.endswith(".jpg"):
                obj.storage_class = "GLACIER"
        out = w.service.start(Ctx(), _items("a1", representation_id="strip"))
        assert out["mode"] == "restore_required"
        assert out["archived_count"] == 3

    def test_an_oversized_folder_selection_fails_fast_before_any_head(self) -> None:
        w = World(DownloadLimits(max_job_files=10))
        self._filmstrip(w, frames=30)
        w.storage.heads = 0
        with pytest.raises(DownloadLimitError):
            w.service.start(Ctx(), _items("a1", representation_id="strip"))
        assert w.storage.heads == 0

    def test_empty_frame_prefix_is_rejected_as_absent(self) -> None:
        w = World()
        w.assets.add_asset(
            "a1",
            "Clip.mp4",
            [
                {
                    "id": "strip",
                    "purposes": ["still/filmstrip"],
                    "structure": "frame_sequence",
                    "components": [{"uri": f"s3://{SRC}/a1/none/", "role": "frames"}],
                }
            ],
        )
        with pytest.raises(NothingToDownloadError) as err:
            w.service.start(Ctx(), _items("a1", representation_id="strip"))
        assert err.value.details["rejected"][0]["code"] == "BYTES_UNAVAILABLE"

    def test_metadata_sidecar_is_included(self) -> None:
        w = World()
        w.asset("a1", "Interview.mov")
        out = w.service.start(Ctx(), _items("a1"), include_metadata=True)
        assert out["mode"] == "job", "a sidecar turns even one file into a zip"
        w.queue.drain(w.worker)
        with w.zip_of(out["job"]["job_id"]) as zf:
            assert sorted(zf.namelist()) == ["Interview.metadata.json", "Interview.mov"]
            doc = json.loads(zf.read("Interview.metadata.json"))
        assert doc["asset"]["asset_id"] == "a1"
        assert doc["files"][0]["archivePath"] == "Interview.mov"
        assert "bucket" not in json.dumps(doc).lower()

    def test_scale_tier_fans_out_and_fans_in(self) -> None:
        limits = DownloadLimits(fast_tier_max_files=0)
        w = World(limits)
        big = bytes(range(256)) * (160 * 1024)  # 40 MiB → copy parts
        w.asset("a1", "Big.mov", files={"k/big.mov": big})
        w.asset("a2", "Small.mov", files={"k/small.mov": b"s" * 1000})
        out = w.service.start(Ctx(), _items("a1", "a2"))
        steps = w.queue.drain(w.worker)
        assert steps > 3, "plan, crc, assemble and parts each ran as their own message"
        job = w.jobs.get_job("t1", out["job"]["job_id"])
        assert job["state"] == "ready"
        assert w.storage.copies >= 1
        with w.zip_of(job["job_id"]) as zf:
            assert zf.read("Big.mov") == big

    def test_many_small_files_fan_out_in_few_crc_messages_without_full_scans(self) -> None:
        # Found on a test deployment: a 1,895-file job sent 474 CRC messages, each reading all 1,895
        # file rows, and DynamoDB throttled the job's partition.
        from domain import download_worker as dw

        w = World(DownloadLimits(fast_tier_max_files=0))
        for i in range(150):
            w.asset(f"a{i}", f"F{i}.txt", files={f"k/{i}.txt": bytes([i % 256]) * 50})
        out = w.service.start(Ctx(), _items(*[f"a{i}" for i in range(150)]))
        w.worker.handle(w.queue.messages.pop(0))  # plan: fans out the CRC messages
        crc_msgs = [m for m in w.queue.messages if m["type"] == "crc"]
        assert len(crc_msgs) == -(-150 // dw.CRC_RANGES_PER_MESSAGE)
        before = w.jobs.list_files_calls
        for m in crc_msgs:
            w.worker.handle(m)
        assert w.jobs.list_files_calls == before, "a CRC step must read only its own files"
        assert w.jobs.batched_crc_writes == len(crc_msgs), "one counter write per message"
        w.queue.messages = [m for m in w.queue.messages if m["type"] != "crc"]
        w.queue.drain(w.worker)
        job = w.jobs.get_job("t1", out["job"]["job_id"])
        assert job["state"] == "ready"
        with w.zip_of(job["job_id"]) as zf:
            assert zf.read("F7.txt") == bytes([7]) * 50

    def test_crc_batches_respect_the_byte_budget(self) -> None:
        from domain import download_worker as dw

        gib = dw.CRC_RANGE_BYTES
        ranges = [{"index": i, "range": 0, "start": 0, "end": gib} for i in range(9)]
        batches = dw._batch_ranges(ranges)
        assert [len(b) for b in batches] == [4, 4, 1]
        tiny = [{"index": i, "range": 0, "start": 0, "end": 10} for i in range(130)]
        assert [len(b) for b in dw._batch_ranges(tiny)] == [64, 64, 2]

    def test_redelivered_messages_do_not_double_count(self) -> None:
        w = World(DownloadLimits(fast_tier_max_files=0))
        w.asset("a1", "A.mov", files={"k/a": b"a" * 100})
        w.asset("a2", "B.mov", files={"k/b": b"b" * 100})
        w.service.start(Ctx(), _items("a1", "a2"))
        delivered = []
        while w.queue.messages:
            msg = w.queue.messages.pop(0)
            delivered.append(msg)
            w.worker.handle(msg)
            w.worker.handle(msg)  # at-least-once delivery
        job = next(iter(w.jobs.jobs.values()))
        assert job["state"] == "ready"
        assert int(job["parts_done"]) == int(job["parts_total"])

    def test_identical_ready_selection_is_reused(self) -> None:
        w = World()
        w.asset("a1", "A.mov")
        w.asset("a2", "B.mov")
        first = w.service.start(Ctx(), _items("a1", "a2"))
        w.queue.drain(w.worker)
        again = w.service.start(Ctx(), _items("a2", "a1"))
        assert again["reused"] is True and again["job"]["job_id"] == first["job"]["job_id"]

    def test_changed_source_fails_the_job_loudly(self) -> None:
        w = World()
        w.asset("a1", "A.mov")
        w.asset("a2", "B.mov")
        out = w.service.start(Ctx(), _items("a1", "a2"))
        w.storage.objects[(SRC, "a1/A.mov")].etag = '"replaced"'
        w.queue.drain(w.worker)
        job = w.jobs.get_job("t1", out["job"]["job_id"])
        assert job["state"] == "failed" and job["error_code"] == "OBJECT_CHANGED"
        assert [type(e).__name__ for e in w.events] == ["DownloadFailed"]


class TestRestore:
    def test_archived_selection_asks_first_and_creates_nothing_until_confirmed(self) -> None:
        w = World()
        w.asset("a1", "Cold.mov", storage_class="GLACIER")
        w.asset("a2", "Hot.mov")
        out = w.service.start(Ctx(), _items("a1", "a2"))
        assert out["mode"] == "restore_required"
        assert {t["tier"] for t in out["restore"]["tiers"]} == {"Expedited", "Standard", "Bulk"}
        assert (out["archived_count"], out["file_count"]) == (1, 2)
        # Found on a test deployment: every cancelled restore dialog left a "Needs restore" job.
        assert w.jobs.jobs == {} and w.queue.messages == []
        assert w.service.start(Ctx(), _items("a1", "a2"))["mode"] == "restore_required"
        assert w.jobs.jobs == {}

        job = w.service.start(Ctx(), _items("a1", "a2"), restore_tier="Expedited")["job"]
        assert job["state"] == "restoring"
        w.queue.drain(w.worker)
        assert w.storage.restores == [(SRC, "a1/Cold.mov", 7, "Expedited")]
        assert [type(e).__name__ for e in w.events] == ["DownloadRestoreStarted"]
        assert w.events[0].eta_max_minutes == 5
        # The connector Worker retrieves it, and it is the Worker's Location PATCH
        # that records restore_initiated on the asset; the download writes no Location.
        [asked] = w.retrieval.requests
        assert asked["request_id"] == f"dl-{job['job_id']}-0"
        assert (asked["days"], asked["retrieval_tier"]) == (7, "Expedited")
        assert not any(
            u.get("storage_status") == "restore_initiated" for _, u in w.assets.location_updates
        )

        w.now += 120
        assert w.worker.sweep()["restored"] == 0
        w.storage.finish_restores()
        w.now += 120
        result = w.worker.sweep()
        assert result["restored"] == 1 and result["advanced"] == 1
        w.queue.drain(w.worker)
        assert w.jobs.get_job("t1", job["job_id"])["state"] == "ready"
        assert [type(e).__name__ for e in w.events][-1] == "DownloadReady"

    def test_direct_restore_mints_urls_only_when_clicked(self) -> None:
        w = World()
        w.asset("a1", "Cold.mov", storage_class="DEEP_ARCHIVE")
        out = w.service.start(Ctx(), _items("a1"), restore_tier="Standard")
        job_id = out["job"]["job_id"]
        assert out["job"]["state"] == "restoring" and out["job"]["kind"] == "direct"
        with pytest.raises(DownloadConflictError):
            w.service.mint_urls(Ctx(), job_id)
        w.queue.drain(w.worker)
        assert w.storage.restores[0][3] == "Standard"
        w.storage.finish_restores()
        w.now += 3600
        w.worker.sweep()
        assert w.jobs.get_job("t1", job_id)["state"] == "ready"
        urls = w.service.mint_urls(Ctx(), job_id)
        assert urls["files"][0]["filename"] == "Cold.mov"

    def test_restore_needs_the_restore_permission(self) -> None:
        w = World()
        w.asset("a1", "Cold.mov", storage_class="GLACIER")
        viewer = Ctx(permissions=("assets:download",))
        # Seeing the decision needs no restore permission; making it does.
        assert w.service.start(viewer, _items("a1"))["mode"] == "restore_required"
        assert w.jobs.jobs == {}
        with pytest.raises(DownloadForbiddenError):
            w.service.start(viewer, _items("a1"), restore_tier="Standard")
        legacy = legacy_restore_required_job(w, Ctx(), _items("a1"))
        with pytest.raises(DownloadForbiddenError):
            w.service.confirm_restore(viewer, legacy, tier="Standard")

    def test_a_legacy_restore_required_job_can_still_be_confirmed(self) -> None:
        w = World()
        w.asset("a1", "Cold.mov", storage_class="GLACIER")
        job_id = legacy_restore_required_job(w, Ctx(), _items("a1"))
        w.service.confirm_restore(Ctx(), job_id, tier="Bulk")
        w.queue.drain(w.worker)
        assert w.storage.restores[-1][3] == "Bulk"

    def test_deep_archive_offers_no_expedited(self) -> None:
        w = World()
        w.asset("a1", "Cold.mov", storage_class="DEEP_ARCHIVE")
        w.asset("a2", "Colder.mov", storage_class="GLACIER")
        out = w.service.start(Ctx(), _items("a1", "a2"))
        assert {t["tier"] for t in out["restore"]["tiers"]} == {"Standard", "Bulk"}


class TestOwnershipAndLifecycle:
    def test_other_users_cannot_see_a_job(self) -> None:
        w = World()
        w.asset("a1", "A.mov")
        w.asset("a2", "B.mov")
        out = w.service.start(Ctx(), _items("a1", "a2"))
        with pytest.raises(DownloadNotFoundError):
            w.service.get(Ctx(user_id="someone-else"), out["job"]["job_id"])

    def test_list_mint_and_remove(self) -> None:
        w = World()
        w.asset("a1", "A.mov")
        w.asset("a2", "B.mov")
        out = w.service.start(Ctx(), _items("a1", "a2"), archive_name="My pick.zip")
        w.queue.drain(w.worker)
        listed = w.service.list(Ctx())
        assert [j["job_id"] for j in listed["items"]] == [out["job"]["job_id"]]
        urls = w.service.mint_urls(Ctx(), out["job"]["job_id"])
        assert urls["files"][0]["filename"] == "My pick.zip"
        assert "key" not in listed["items"][0]["volumes"][0]
        removed = w.service.cancel(Ctx(), out["job"]["job_id"])
        assert removed["removed"] is True
        assert w.service.list(Ctx())["items"] == []

    def test_cancel_an_active_job_aborts_its_upload(self) -> None:
        w = World(DownloadLimits(fast_tier_max_files=0))
        w.asset("a1", "A.mov")
        w.asset("a2", "B.mov")
        out = w.service.start(Ctx(), _items("a1", "a2"))
        while w.queue.messages and w.queue.messages[0]["type"] != "parts":
            w.worker.handle(w.queue.messages.pop(0))
        w.service.cancel(Ctx(), out["job"]["job_id"])
        w.queue.drain(w.worker)
        job = w.jobs.get_job("t1", out["job"]["job_id"])
        assert job["state"] == "cancelled"
        assert all(u["aborted"] for u in w.storage.uploads.values())

    def test_expired_ready_job_reads_as_expired(self) -> None:
        w = World()
        w.asset("a1", "A.mov")
        w.asset("a2", "B.mov")
        out = w.service.start(Ctx(), _items("a1", "a2"))
        w.queue.drain(w.worker)
        w.now += 6 * 86_400
        assert w.service.get(Ctx(), out["job"]["job_id"])["state"] == JobState.EXPIRED.value
        with pytest.raises(DownloadConflictError):
            w.service.mint_urls(Ctx(), out["job"]["job_id"])

    def test_stalled_job_is_failed_by_the_sweep(self) -> None:
        w = World(DownloadLimits(fast_tier_max_files=0))
        w.asset("a1", "A.mov")
        w.asset("a2", "B.mov")
        out = w.service.start(Ctx(), _items("a1", "a2"))
        w.queue.messages.clear()  # the plan message was lost to the DLQ
        w.now += 3600
        assert w.worker.sweep()["failed"] == 1
        assert w.jobs.get_job("t1", out["job"]["job_id"])["state"] == "failed"


class TestVariantNames:
    """Copies of ONE purpose on one asset must be told apart by what differs — the ratio.

    Found on a dev account: a social-reframe batch zipped `Clip (reframe).mp4` and
    `Clip (reframe) (2).mp4`; nothing said which was the vertical and which the square.
    """

    def _reframes(self, w: World, *, ratios=("9x16", "1x1")) -> None:
        reps = []
        for ratio in ratios:
            key = f"a1/rf-{ratio}/v1/reframe_{ratio}.mp4"
            w.storage.add(SRC, key, ratio.encode() * 4, content_type="video/mp4")
            reps.append(
                {
                    "id": f"rf-{ratio}",
                    "purposes": ["proxy/reframe"],
                    "components": [{"uri": f"s3://{SRC}/{key}", "size": len(ratio) * 4}],
                    "technical": {
                        "aspectRatio": ratio,
                        "height": 1920,
                        "reframe": {"aspectRatio": ratio},
                    },
                }
            )
        w.assets.add_asset("a1", "Clip.mp4", reps)

    def test_each_ratio_is_named_in_the_zip(self) -> None:
        w = World()
        self._reframes(w)
        items = [
            SelectionItem(asset_id="a1", representation_id="rf-9x16"),
            SelectionItem(asset_id="a1", representation_id="rf-1x1"),
        ]
        out = w.service.start(Ctx(), items, always_job=True, archive_name="Social")
        assert out["rejected"] == [], out
        w.queue.drain(w.worker)
        with w.zip_of(out["job"]["job_id"]) as zf:
            names = sorted(zf.namelist())
        assert names == ["Clip (reframe 1x1).mp4", "Clip (reframe 9x16).mp4"], names

    def test_a_copy_without_a_ratio_keeps_the_old_name(self) -> None:
        w = World()
        w.asset("a1", "Interview.mov", proxy=b"p" * 5)
        out = w.service.start(Ctx(), _items("a1"))
        assert out["files"][0]["filename"] == "Interview (viewing).mp4"


class TestVersionedSource:
    """A location that names an S3 object version is read at that version (plan V2)."""

    def _versioned(self, w, asset_id: str) -> None:
        for row in w.assets.subtrees[(asset_id, f"{asset_id}-orig")]:
            if row["entity_type"] == "location":
                row["object_version_id"] = "v-1"

    def test_a_direct_download_is_signed_for_the_version(self) -> None:
        w = World()
        w.asset("a1", "One.mov")
        self._versioned(w, "a1")
        out = w.service.start(Ctx(), _items("a1", representation_id="a1-orig"))
        assert out["mode"] == "direct"
        assert out["files"][0]["url"].endswith("&versionId=v-1")
        assert ("presign", "a1/One.mov", "v-1") in w.storage.version_reads

    def test_a_zip_reads_every_source_range_at_the_version(self) -> None:
        w = World()
        w.asset("a1", "One.mov", files={"k/a1.mov": b"one" * 100})
        w.asset("a2", "Two.mov", files={"k/a2.mov": b"two" * 100})
        self._versioned(w, "a1")
        w.service.start(
            Ctx(),
            [
                SelectionItem(asset_id="a1", representation_id="a1-orig"),
                SelectionItem(asset_id="a2", representation_id="a2-orig"),
            ],
        )
        w.queue.drain(w.worker)
        reads = [r for r in w.storage.version_reads if r[0] in ("range", "copy", "head")]
        assert {v for op, key, v in reads if key == "k/a1.mov"} == {"v-1"}
        assert {v for op, key, v in reads if key == "k/a2.mov"} == {None}


class TestRetrievalThroughTheConnector:
    """Download retrievals go through the connector Worker: the command, a refusal,
    and a retrieval S3 never started."""

    def _restoring(self, w: World) -> str:
        w.asset("a1", "Cold.mov", storage_class="GLACIER")
        job = w.service.start(Ctx(), _items("a1"), restore_tier="Standard")["job"]
        assert job["state"] == "restoring"
        return job["job_id"]

    def test_a_refused_retrieval_fails_the_job_with_the_connectors_code(self) -> None:
        w = World()
        w.retrieval.refuse = RetrievalRefused("CONNECTOR_NOT_PROVISIONED", "no queue")
        job_id = self._restoring(w)

        w.queue.drain(w.worker)

        job = w.jobs.get_job("t1", job_id)
        assert job["state"] == "failed"
        assert job["error_code"] == "CONNECTOR_NOT_PROVISIONED"
        assert "Cold.mov" in job["error_message"] and "no queue" in job["error_message"]
        assert w.storage.restores == []

    def test_a_retrieval_s3_never_started_fails_the_job_after_the_grace(self) -> None:
        w = World()
        w.retrieval.lose = True
        job_id = self._restoring(w)
        w.queue.drain(w.worker)
        [row] = w.jobs.list_files("t1", job_id)
        assert row["restore_requested_at"] == int(w.now)

        # Within the grace the Worker may simply not have run yet.
        w.now += RETRIEVAL_START_GRACE_SECONDS - 60
        w.worker.sweep()
        assert w.jobs.get_job("t1", job_id)["state"] == "restoring"

        w.now += 120
        w.worker.sweep()
        job = w.jobs.get_job("t1", job_id)
        assert job["state"] == "failed"
        assert job["error_code"] == "DOWNLOAD_RETRIEVAL_NOT_STARTED"

    def test_a_retrieval_in_progress_is_never_failed_for_taking_long(self) -> None:
        w = World()
        job_id = self._restoring(w)
        w.queue.drain(w.worker)

        w.now += 6 * 3600
        w.worker.sweep()

        assert w.jobs.get_job("t1", job_id)["state"] == "restoring"

    def test_a_file_asked_for_before_the_upgrade_keeps_waiting(self) -> None:
        w = World()
        w.retrieval.lose = True
        job_id = self._restoring(w)
        w.queue.drain(w.worker)
        # A file requested by the old in-process RestoreObject carries no request time.
        w.jobs.files[("t1", job_id)][0].pop("restore_requested_at")

        w.now += 3 * RETRIEVAL_START_GRACE_SECONDS
        w.worker.sweep()

        assert w.jobs.get_job("t1", job_id)["state"] == "restoring"

    def test_a_redelivered_restore_step_asks_once(self) -> None:
        w = World()
        job_id = self._restoring(w)
        w.queue.drain(w.worker)

        w.worker.restore("t1", job_id, {})

        assert len(w.retrieval.requests) == 1


class TestRetrievalFailureReport:
    """The connector Worker's refusal, routed back as ``retrieval_failed`` (gap 1)."""

    def _restoring(self, w: World) -> str:
        w.asset("a1", "Cold.mov", storage_class="GLACIER")
        job = w.service.start(Ctx(), _items("a1"), restore_tier="Standard")["job"]
        w.queue.drain(w.worker)
        return job["job_id"]

    def test_it_fails_the_job_at_once_with_s3s_error(self) -> None:
        w = World()
        job_id = self._restoring(w)

        w.worker.handle(
            {
                "type": "retrieval_failed",
                "tenant_id": "t1",
                "job_id": job_id,
                "index": 0,
                "error": "AccessDenied",
                "detail": "Access Denied",
            }
        )

        job = w.jobs.get_job("t1", job_id)
        assert job["state"] == "failed"
        assert job["error_code"] == "DOWNLOAD_RETRIEVAL_FAILED"
        assert "Cold.mov" in job["error_message"]
        assert "AccessDenied (Access Denied)" in job["error_message"]

    def test_a_report_for_a_file_no_longer_waiting_is_ignored(self) -> None:
        w = World()
        job_id = self._restoring(w)
        w.storage.finish_restores()
        w.now += 3600
        w.worker.sweep()  # the file is restored and the job moves on

        w.worker.handle(
            {"type": "retrieval_failed", "tenant_id": "t1", "job_id": job_id, "index": 0}
        )

        assert w.jobs.get_job("t1", job_id)["state"] != "failed"

    def test_a_report_for_an_unknown_file_is_ignored(self) -> None:
        w = World()
        job_id = self._restoring(w)

        w.worker.handle(
            {"type": "retrieval_failed", "tenant_id": "t1", "job_id": job_id, "index": 9}
        )

        assert w.jobs.get_job("t1", job_id)["state"] == "restoring"


@pytest.mark.parametrize(
    ("request_id", "parsed"),
    [
        ("dl-279097e8a3a74a6389aac5f284acafdb-3", ("279097e8a3a74a6389aac5f284acafdb", 3)),
        ("dl-a-b-c-12", ("a-b-c", 12)),
        ("tr-abc", None),
        ("dl-", None),
        ("dl-job", None),
        ("dl-job-x", None),
    ],
)
def test_retrieval_request_ids_round_trip(request_id, parsed) -> None:
    assert parse_retrieval_request_id(request_id) == parsed
    if parsed:
        assert retrieval_request_id(*parsed) == request_id
