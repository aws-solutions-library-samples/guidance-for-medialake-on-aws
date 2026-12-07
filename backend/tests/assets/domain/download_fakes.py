"""In-memory fakes for the download ports (shared by the download tests)."""

from __future__ import annotations

import io
import threading
import zipfile
import zlib
from dataclasses import dataclass, field

from domain.download_jobs import DownloadLimits
from domain.download_ports import (
    AccessDeniedError,
    ObjectArchivedError,
    ObjectChangedError,
    ObjectMissingError,
    RetrievalRefused,
    UploadGoneError,
)
from domain.download_service import DownloadService, DownloadTarget
from domain.download_worker import DownloadWorker, WorkerDeps


class FakeRetrieval:
    """``RetrievalPort``: the connector Worker, which restores the object in the fake S3.

    ``refuse`` makes the connectors API refuse; ``lose`` drops the command (a Worker that
    failed, or a command lost on its queue), so S3 never starts a retrieval.
    """

    def __init__(self, storage) -> None:
        self.storage = storage
        self.requests: list[dict] = []
        self.refuse: RetrievalRefused | None = None
        self.lose = False

    def request(self, tenant_id, file, *, days, retrieval_tier, request_id):
        if self.refuse is not None:
            raise self.refuse
        self.requests.append(
            {
                "tenant_id": tenant_id,
                "bucket": file.bucket,
                "key": file.key,
                "object_version_id": file.object_version_id,
                "days": days,
                "retrieval_tier": retrieval_tier,
                "request_id": request_id,
            }
        )
        if not self.lose:
            self.storage.restore(
                file.bucket,
                file.key,
                days=days,
                tier=retrieval_tier,
                version_id=file.object_version_id,
            )


@dataclass
class FakeObject:
    data: bytes
    storage_class: str = "STANDARD"
    restore: str | None = None
    etag: str = ""
    content_type: str = "video/mp4"

    def __post_init__(self) -> None:
        if not self.etag:
            self.etag = f'"{zlib.crc32(self.data):08x}"'


class FakeStorage:
    def __init__(self) -> None:
        self.objects: dict[tuple[str, str], FakeObject] = {}
        self.uploads: dict[str, dict] = {}
        self.restores: list[tuple[str, str, int | None, str]] = []
        self.copies = 0
        self.byte_reads = 0
        self.heads = 0
        #: (operation, key, version_id) for every source read, so a test can see a
        #: versioned download read the version it names.
        self.version_reads: list[tuple[str, str, str | None]] = []
        self.lists = 0
        self._lock = threading.Lock()

    def add(self, bucket: str, key: str, data: bytes, **kw) -> FakeObject:
        obj = FakeObject(data, **kw)
        self.objects[(bucket, key)] = obj
        return obj

    def _obj(self, bucket: str, key: str) -> FakeObject:
        try:
            return self.objects[(bucket, key)]
        except KeyError:
            raise ObjectMissingError(key) from None

    def _readable(self, obj: FakeObject) -> bool:
        return obj.storage_class not in ("GLACIER", "DEEP_ARCHIVE") or (
            obj.restore is not None and 'ongoing-request="false"' in obj.restore
        )

    def list_prefix(self, bucket, prefix, *, limit):
        self.lists += 1
        found = [
            {"key": k, "size": len(o.data), "etag": o.etag, "storage_class": o.storage_class}
            for (b, k), o in sorted(self.objects.items())
            if b == bucket and k.startswith(prefix) and not k.endswith("/")
        ]
        return found[:limit]

    def head(self, bucket, key, *, version_id=None):
        self.heads += 1
        self.version_reads.append(("head", key, version_id))
        if key.endswith("/"):
            # S3 answers a HEAD on a "folder" with 403 when the caller lacks ListBucket.
            raise AccessDeniedError(key)
        obj = self._obj(bucket, key)
        return {
            "size": len(obj.data),
            "etag": obj.etag,
            "content_type": obj.content_type,
            "last_modified": "2026-11-01T10:00:00Z",
            "storage_class": obj.storage_class,
            "restore": obj.restore,
            "archive_status": None,
        }

    def presign_get(self, bucket, key, *, filename, content_type, ttl_seconds, version_id=None):
        self.version_reads.append(("presign", key, version_id))
        suffix = f"&versionId={version_id}" if version_id else ""
        return (
            f"https://signed.example/{bucket}/{key}?fn={filename}&ttl={ttl_seconds}{suffix}",
            2_000_000_000,
        )

    def _check(self, obj: FakeObject, etag: str) -> None:
        if etag and etag != obj.etag:
            raise ObjectChangedError("changed")
        if not self._readable(obj):
            raise ObjectArchivedError("archived")

    def get_range(self, bucket, key, start, end, *, etag, version_id=None):
        self.version_reads.append(("range", key, version_id))
        obj = self._obj(bucket, key)
        self._check(obj, etag)
        with self._lock:
            self.byte_reads += end - start
        return obj.data[start:end]

    def get_object(self, bucket, key):
        return self._obj(bucket, key).data

    def crc32_range(self, bucket, key, start, end, *, etag, version_id=None):
        data = self.get_range(bucket, key, start, end, etag=etag, version_id=version_id)
        return zlib.crc32(data) & 0xFFFFFFFF

    def restore(self, bucket, key, *, days, tier, version_id=None):
        """What the connector Worker's ``RestoreObject`` does to the object (S3's side)."""
        obj = self._obj(bucket, key)
        if self._readable(obj) or obj.restore is not None:
            return
        obj.restore = 'ongoing-request="true"'
        self.restores.append((bucket, key, days, tier))

    def finish_restores(self) -> None:
        for obj in self.objects.values():
            if obj.restore == 'ongoing-request="true"':
                obj.restore = 'ongoing-request="false", expiry-date="Fri, 01 Jan 2027 00:00:00 GMT"'

    def put_object(self, bucket, key, body, *, content_type):
        return self.add(bucket, key, body, content_type=content_type).etag

    def delete_object(self, bucket, key):
        self.objects.pop((bucket, key), None)

    def delete_prefix(self, bucket, prefix):
        keys = [k for k in self.objects if k[0] == bucket and k[1].startswith(prefix)]
        for k in keys:
            del self.objects[k]
        return len(keys)

    def create_multipart(self, bucket, key, *, content_type, storage_class="STANDARD"):
        upload_id = f"up-{len(self.uploads) + 1}"
        self.uploads[upload_id] = {"bucket": bucket, "key": key, "parts": {}, "aborted": False}
        return upload_id

    def _upload(self, upload_id):
        up = self.uploads.get(upload_id)
        if up is None or up["aborted"]:
            raise UploadGoneError(upload_id)
        return up

    def upload_part(self, bucket, key, upload_id, number, body):
        up = self._upload(upload_id)
        with self._lock:
            up["parts"][number] = body
        return f'"p{number}"'

    def upload_part_copy(
        self,
        bucket,
        key,
        upload_id,
        number,
        *,
        source_bucket,
        source_key,
        start,
        end,
        etag,
        source_version_id=None,
    ):
        self.version_reads.append(("copy", source_key, source_version_id))
        obj = self._obj(source_bucket, source_key)
        self._check(obj, etag)
        up = self._upload(upload_id)
        with self._lock:
            up["parts"][number] = obj.data[start:end]
            self.copies += 1
        return f'"c{number}"'

    def complete_multipart(self, bucket, key, upload_id, parts):
        up = self._upload(upload_id)
        numbers = [n for n, _ in parts]
        assert numbers == sorted(up["parts"]), "every uploaded part must be completed, in order"
        self.add(
            bucket, key, b"".join(up["parts"][n] for n in numbers), content_type="application/zip"
        )
        del self.uploads[upload_id]

    def abort_multipart(self, bucket, key, upload_id):
        if upload_id in self.uploads:
            self.uploads[upload_id]["aborted"] = True


class FakeJobs:
    def __init__(self) -> None:
        self.jobs: dict[tuple[str, str], dict] = {}
        self.files: dict[tuple[str, str], dict[int, dict]] = {}
        self.waits: dict[tuple[str, str, int], int] = {}
        self.crcs: dict[tuple[str, str], dict[tuple[int, int], dict]] = {}
        self.parts: dict[tuple[str, str], dict[tuple[int, int], str]] = {}
        self.list_files_calls = 0
        self.claims: dict[tuple[str, str, str], str] = {}
        self.batched_crc_writes = 0
        self.renders: dict[tuple[str, str], dict[int, bool]] = {}
        self._lock = threading.Lock()

    def put_job(self, job, files):
        key = (job["tenant_id"], job["job_id"])
        self.jobs[key] = dict(job)
        self.files[key] = {f["index"]: dict(f) for f in files}

    def put_file(self, tenant_id, job_id, file):
        self.files[(tenant_id, job_id)][file["index"]] = dict(file)

    def get_job(self, tenant_id, job_id):
        job = self.jobs.get((tenant_id, job_id))
        return dict(job) if job else None

    def list_files(self, tenant_id, job_id):
        self.list_files_calls += 1
        return [dict(f) for f in self.files.get((tenant_id, job_id), {}).values()]

    def get_files(self, tenant_id, job_id, indexes):
        wanted = {int(i) for i in indexes}
        return [
            dict(f)
            for f in self.files.get((tenant_id, job_id), {}).values()
            if int(f["index"]) in wanted
        ]

    def update_job(self, tenant_id, job_id, updates, *, expect_states=None, add=None):
        with self._lock:
            job = self.jobs.get((tenant_id, job_id))
            if job is None or (expect_states and job.get("state") not in expect_states):
                return None
            for k, v in updates.items():
                if v is None:
                    job.pop(k, None)
                else:
                    job[k] = v
            for k, v in (add or {}).items():
                job[k] = int(job.get(k) or 0) + v
            return dict(job)

    def update_file(self, tenant_id, job_id, index, updates, *, wait_until=None, clear_wait=False):
        row = self.files[(tenant_id, job_id)][index]
        row.update(updates)
        if wait_until is not None:
            self.waits[(tenant_id, job_id, index)] = wait_until
        elif clear_wait:
            self.waits.pop((tenant_id, job_id, index), None)

    def _count(self, store, tenant_id, job_id, key, value, counter):
        with self._lock:
            bucket = store.setdefault((tenant_id, job_id), {})
            new = key not in bucket
            if new:
                bucket[key] = value
                job = self.jobs[(tenant_id, job_id)]
                job[counter] = int(job.get(counter) or 0) + 1
            return new, int(self.jobs[(tenant_id, job_id)].get(counter) or 0)

    def record_crc(self, tenant_id, job_id, index, range_index, crc, length):
        return self._count(
            self.crcs,
            tenant_id,
            job_id,
            (index, range_index),
            {"index": index, "range": range_index, "crc": crc, "length": length},
            "crc_done",
        )

    def record_crcs(self, tenant_id, job_id, results):
        self.batched_crc_writes += 1
        done = int((self.jobs.get((tenant_id, job_id)) or {}).get("crc_done") or 0)
        for r in results:
            _new, done = self.record_crc(
                tenant_id, job_id, r["index"], r["range"], r["crc"], r["length"]
            )
        return done

    def list_crcs(self, tenant_id, job_id):
        return list(self.crcs.get((tenant_id, job_id), {}).values())

    def record_part(self, tenant_id, job_id, volume, number, etag):
        return self._count(self.parts, tenant_id, job_id, (volume, number), etag, "parts_done")

    def list_parts(self, tenant_id, job_id, volume):
        return [
            (n, e) for (v, n), e in self.parts.get((tenant_id, job_id), {}).items() if v == volume
        ]

    def claim(self, tenant_id, job_id, flag):
        with self._lock:
            job = self.jobs.get((tenant_id, job_id))
            if job is None or job.get(f"claim_{flag}"):
                return False
            job[f"claim_{flag}"] = True
            return True

    def release(self, tenant_id, job_id, flag):
        with self._lock:
            job = self.jobs.get((tenant_id, job_id))
            if job is not None:
                job.pop(f"claim_{flag}", None)

    def list_by_owner(self, tenant_id, user_id, *, limit, cursor):
        rows = [
            j for (t, _), j in self.jobs.items() if t == tenant_id and j["owner_user_id"] == user_id
        ]
        rows.sort(key=lambda j: j["created_at"], reverse=True)
        return [dict(r) for r in rows[:limit]], None

    def get_selection_claim(self, tenant_id, user_id, key):
        return self.claims.get((tenant_id, user_id, key))

    def claim_selection(self, tenant_id, user_id, key, job_id, *, expected, expires_at):
        with self._lock:
            if self.claims.get((tenant_id, user_id, key)) != expected:
                return False
            self.claims[(tenant_id, user_id, key)] = job_id
            return True

    def find_ready_by_hash(self, tenant_id, user_id, selection):
        for (t, _), job in self.jobs.items():
            if (
                t == tenant_id
                and job["owner_user_id"] == user_id
                and job.get("selection_hash") == selection
                and job["state"] == "ready"
            ):
                return dict(job)
        return None

    def due_restore_waits(self, now, *, limit):
        out = []
        for (t, j, i), when in sorted(self.waits.items(), key=lambda kv: kv[1]):
            if when <= now:
                out.append({**self.files[(t, j)][i], "tenant_id": t, "job_id": j})
        return out[:limit]

    def stale_jobs(self, before, *, limit):
        return [
            dict(j)
            for j in self.jobs.values()
            if j["state"] in ("queued", "hashing", "assembling")
            and int(j.get("updated_at") or 0) < before
        ][:limit]

    def rendering_jobs(self, before, *, limit):
        return [
            dict(j)
            for j in self.jobs.values()
            if j["state"] == "rendering" and int(j.get("updated_at") or 0) < before
        ][:limit]

    def record_render(self, tenant_id, job_id, index, *, ok):
        self._count(
            self.renders, tenant_id, job_id, index, ok, "render_done" if ok else "render_failed"
        )
        job = self.jobs[(tenant_id, job_id)]
        return int(job.get("render_done") or 0), int(job.get("render_failed") or 0)

    def delete_file(self, tenant_id, job_id, index):
        self.files.get((tenant_id, job_id), {}).pop(index, None)

    def delete_job(self, tenant_id, job_id):
        self.jobs.pop((tenant_id, job_id), None)
        self.files.pop((tenant_id, job_id), None)


class FakeRender:
    """In-memory MediaConvert. ``auto`` completes each job as it is submitted and queues
    the ``render_done`` message EventBridge would deliver."""

    def __init__(self, storage: FakeStorage, queue: FakeQueue) -> None:
        self.storage = storage
        self.queue = queue
        self.jobs: dict[str, dict] = {}
        self.by_token: dict[str, str] = {}
        self.auto = True
        self.reject: str | None = None
        self.fail_next: str | None = None
        self.cancelled: list[str] = []
        self.submits = 0

    def submit(self, settings, *, token, user_metadata):
        self.submits += 1
        if self.reject:
            from domain.download_ports import RenderRejectedError

            raise RenderRejectedError(self.reject)
        if token in self.by_token:
            return self.by_token[token]
        job_id = f"mc-{len(self.jobs) + 1}"
        self.by_token[token] = job_id
        self.jobs[job_id] = {
            "settings": settings,
            "metadata": dict(user_metadata),
            "status": "SUBMITTED",
            "error": "",
        }
        if self.auto:
            if self.fail_next:
                self.finish(job_id, ok=False, error=self.fail_next)
                self.fail_next = None
            else:
                self.finish(job_id)
        return job_id

    def output(self, job_id: str) -> tuple[str, str]:
        group = self.jobs[job_id]["settings"]["OutputGroups"][0]
        dest = group["OutputGroupSettings"]["FileGroupSettings"]["Destination"]
        ext = group["Outputs"][0]["Extension"]
        bucket, _, key = dest.removeprefix("s3://").partition("/")
        return bucket, f"{key}.{ext}"

    def finish(self, job_id: str, *, ok: bool = True, error: str = "", notify: bool = True):
        job = self.jobs[job_id]
        if ok:
            clip = job["settings"]["Inputs"][0]["InputClippings"][0]
            body = (
                f"CLIP {job['settings']['Inputs'][0]['FileInput']} "
                f"{clip['StartTimecode']}-{clip['EndTimecode']}"
            ).encode()
            bucket, key = self.output(job_id)
            self.storage.add(bucket, key, body)
            job["status"] = "COMPLETE"
        else:
            job["status"], job["error"] = "ERROR", error
        if notify:
            meta = job["metadata"]
            self.queue.messages.append(
                {
                    "type": "render_done",
                    "tenant_id": meta["tenant_id"],
                    "job_id": meta["download_job_id"],
                    "file_index": meta["file_index"],
                    "mc_job_id": job_id,
                }
            )

    def status(self, job_id):
        job = self.jobs[job_id]
        return job["status"], job["error"]

    def cancel(self, job_id):
        self.cancelled.append(job_id)
        if self.jobs[job_id]["status"] in ("SUBMITTED", "PROGRESSING"):
            self.jobs[job_id]["status"] = "CANCELED"


class FakeCutter:
    """Writes a marker naming what was cut (kind, source, frame, box, pages)."""

    def __init__(self, storage: FakeStorage) -> None:
        self.storage = storage
        self.calls: list[dict] = []
        self.fail: str | None = None
        self.transient = 0

    def cut(self, spec, *, source_bucket, source_key, output_bucket, output_key, content_type):
        from domain.download_ports import CutError

        self.calls.append({"spec": spec, "source": source_key, "output": output_key})
        if self.transient:
            self.transient -= 1

            class Retry(CutError):
                permanent = False

            raise Retry("throttled")
        if self.fail:
            raise CutError(self.fail)
        self.storage._obj(source_bucket, source_key)  # the source must exist
        marker = " ".join(
            str(x)
            for x in (
                spec["kind"],
                source_key,
                spec.get("frame", ""),
                spec.get("box", ""),
                spec.get("page_start", ""),
                spec.get("page_end", ""),
            )
        )
        self.storage.add(output_bucket, output_key, marker.encode(), content_type=content_type)


@dataclass
class FakeQueue:
    messages: list[dict] = field(default_factory=list)

    def send_many(self, messages):
        self.messages.extend(messages)

    def drain(self, worker, *, max_steps: int = 10_000) -> int:
        steps = 0
        while self.messages and steps < max_steps:
            worker.handle(self.messages.pop(0))
            steps += 1
        return steps


class FakeAssets:
    """A tiny asset tree: one representation per (asset, rep) with components + locations."""

    def __init__(self) -> None:
        self.cores: dict[str, dict] = {}
        self.reps: dict[str, list[dict]] = {}
        self.subtrees: dict[tuple[str, str], list[dict]] = {}
        self.location_updates: list[tuple[str, dict]] = []

    def add_asset(
        self, asset_id: str, title: str, reps: list[dict], *, asset_type: str = "video"
    ) -> None:
        self.cores[asset_id] = {
            "asset_id": asset_id,
            "title": title,
            "asset_type": asset_type,
            "metadata": {"descriptive": {"title": title}},
        }
        self.reps[asset_id] = []
        for rep in reps:
            rep_row = {
                "entity_type": "representation",
                "representation_id": rep["id"],
                "purposes": rep["purposes"],
                "structure": rep.get("structure", "single_file"),
                "status": "active",
                "version": 1,
            }
            if rep.get("technical") is not None:
                rep_row["technical"] = rep["technical"]
            self.reps[asset_id].append(rep_row)
            rows = []
            for i, comp in enumerate(rep["components"]):
                cid = f"{rep['id']}-c{i}"
                rows.append(
                    {
                        "entity_type": "component",
                        "component_id": cid,
                        "role": comp.get("role", "primary"),
                        "size_bytes": comp.get("size", 0),
                    }
                )
                rows.append(
                    {
                        "entity_type": "location",
                        "component_id": cid,
                        "location_id": f"{cid}-l",
                        "uri": comp["uri"],
                        "storage_class": comp.get("storage_class", "STANDARD"),
                        "storage_status": "available",
                    }
                )
            self.subtrees[(asset_id, rep["id"])] = rows

    def find_meta_core(self, tenant_id, asset_id):
        return self.cores.get(asset_id)

    def list_representations(self, tenant_id, asset_id):
        return list(self.reps.get(asset_id, []))

    def get_representation(self, tenant_id, asset_id, rep_id):
        return next(
            (r for r in self.reps.get(asset_id, []) if r["representation_id"] == rep_id), None
        )

    def get_representation_subtree(self, tenant_id, asset_id, rep_id):
        return list(self.subtrees.get((asset_id, rep_id), []))

    def get_representation_version(self, *a, **k):
        return None

    def list_meta_aliases(self, tenant_id, asset_id):
        return []

    def list_locations(self, tenant_id, asset_id):
        return [
            r
            for (a, _), rows in self.subtrees.items()
            if a == asset_id
            for r in rows
            if r["entity_type"] == "location"
        ]

    def update_location(self, tenant_id, asset_id, rep_id, comp_id, loc_id, updates):
        self.location_updates.append((loc_id, dict(updates)))
        return updates

    def update_representation(self, *a, **k):
        return {}

    def update_meta_core(self, *a, **k):
        return {}


class Ctx:
    def __init__(
        self, tenant_id="t1", user_id="u1", permissions=("assets:download", "assets:restore")
    ):
        self.tenant_id = tenant_id
        self.user_id = user_id
        self._perms = set(permissions)

    def has_permission(self, permission: str) -> bool:
        return permission in self._perms


SRC = "ingest-bucket"
OUT = "downloads-bucket"


def legacy_restore_required_job(world, ctx, items) -> str:
    """A job in ``restore_required``, as created before restores were confirmed up front.

    Start the selection with a tier, then roll the job back to awaiting a decision and drop
    the restore message it queued. Such jobs may still exist and must stay confirmable.
    """
    out = world.service.start(ctx, items, restore_tier="Standard")
    job_id = out["job"]["job_id"]
    world.jobs.update_job(
        ctx.tenant_id, job_id, {"state": "restore_required", "restore_tier": None}
    )
    world.queue.messages.clear()
    world.jobs.claims.clear()
    return job_id


class World:
    def __init__(self, limits: DownloadLimits | None = None) -> None:
        self.storage = FakeStorage()
        self.jobs = FakeJobs()
        self.queue = FakeQueue()
        self.assets = FakeAssets()
        self.events: list = []
        self.now = 1_800_000_000.0
        self.limits = limits or DownloadLimits()
        target = DownloadTarget(bucket=OUT)
        ids = iter(f"job{i}" for i in range(1, 100))
        self.service = DownloadService(
            assets_repo=self.assets,
            jobs=self.jobs,
            storage=self.storage,
            queue=self.queue,
            target=target,
            limits=self.limits,
            clock=lambda: self.now,
            new_id=lambda: next(ids),
            publish=self.events.append,
        )
        self.render = FakeRender(self.storage, self.queue)
        self.cutter = FakeCutter(self.storage)
        # One queue stands in for both: the cut Lambda runs the same DownloadWorker steps.
        self.retrieval = FakeRetrieval(self.storage)
        self.worker = DownloadWorker(
            WorkerDeps(
                retrieval=self.retrieval,
                render=self.render,
                cut_queue=self.queue,
                cutter=self.cutter,
                jobs=self.jobs,
                storage=self.storage,
                queue=self.queue,
                target=target,
                limits=self.limits,
                assets_repo=self.assets,
                publish=self.events.append,
                clock=lambda: self.now,
            )
        )

    def asset(
        self,
        asset_id: str,
        title: str,
        *,
        files: dict[str, bytes] | None = None,
        purposes=("source/original",),
        storage_class: str = "STANDARD",
        proxy: bytes | None = None,
        technical: dict | None = None,
        proxy_technical: dict | None = None,
        asset_type: str = "video",
    ) -> None:
        files = files or {f"{asset_id}/{title}": b"x" * 10}
        components = []
        for key, data in files.items():
            self.storage.add(SRC, key, data, storage_class=storage_class)
            components.append(
                {
                    "uri": f"s3://{SRC}/{key}",
                    "size": len(data),
                    "storage_class": storage_class,
                    "role": f"track/{len(components)}",
                }
            )
        reps = [
            {
                "id": f"{asset_id}-orig",
                "purposes": list(purposes),
                "structure": "single_file" if len(files) == 1 else "package",
                "components": components,
                "technical": technical,
            }
        ]
        if proxy is not None:
            key = f"{asset_id}/proxy.mp4"
            self.storage.add(SRC, key, proxy)
            reps.append(
                {
                    "id": f"{asset_id}-proxy",
                    "purposes": ["proxy/viewing"],
                    "components": [{"uri": f"s3://{SRC}/{key}", "size": len(proxy)}],
                    "technical": proxy_technical,
                }
            )
        self.assets.add_asset(asset_id, title, reps, asset_type=asset_type)

    def zip_of(self, job_id: str) -> zipfile.ZipFile:
        job = self.jobs.get_job("t1", job_id)
        key = job["volumes"][0]["key"]
        return zipfile.ZipFile(io.BytesIO(self.storage.objects[(OUT, key)].data))
