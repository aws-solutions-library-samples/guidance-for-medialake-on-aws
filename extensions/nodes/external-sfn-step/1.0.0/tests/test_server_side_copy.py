"""_server_side_copy + the node's own Lambda timeout: staging a multi-GB input.

The staging copy runs SYNCHRONOUSLY inside the task-token submit invocation,
before StartExecution, so how long it takes and how long the Lambda is allowed
to live are the same question.

History, because the first attempt at this got it backwards. 1.0.0 used boto3's
managed transfer at its default 8 MiB chunking; the reporter measured 14.5 s for
a 3.2 GB source and the node dying on larger ones inside a 30 s Lambda. The first
fix here replaced that with a single ``CopyObject`` for anything under 5 GiB, on
the assumption that one server-side request beats hundreds. Measurement on a real
4.37 GB ingest disproved it: the single CopyObject did not return inside the
~23 s of usable budget. ``CopyObject`` blocks until every byte is copied and
offers no parallelism, so it cannot be tuned; parallel part copies were the right
mechanism and the 8 MiB part size was the actual problem.

So these tests pin two things: parallel parts for anything sizeable with a part
size big enough to keep the request count low, and the node declaring a timeout
that a multi-GB copy can actually finish inside.
"""

from __future__ import annotations

from typing import Any

from handler import (
    _MULTIPART_CHUNK_BYTES,
    _MULTIPART_CONCURRENCY,
    _SINGLE_COPY_MAX_BYTES,
    _server_side_copy,
)


class FakeS3:
    """Records which copy path was taken and with what transfer config."""

    def __init__(self, size: int) -> None:
        self._size = size
        self.head_calls: list[dict[str, Any]] = []
        self.copy_object_calls: list[dict[str, Any]] = []
        self.managed_copy_calls: list[dict[str, Any]] = []

    def head_object(self, *, Bucket: str, Key: str) -> dict[str, Any]:
        self.head_calls.append({"Bucket": Bucket, "Key": Key})
        return {"ContentLength": self._size}

    def copy_object(self, *, CopySource: dict, Bucket: str, Key: str) -> dict[str, Any]:
        self.copy_object_calls.append(
            {"CopySource": CopySource, "Bucket": Bucket, "Key": Key}
        )
        return {}

    def copy(self, source: dict, dest_bucket: str, dest_key: str, Config: Any = None) -> None:
        self.managed_copy_calls.append(
            {"source": source, "dest_bucket": dest_bucket, "dest_key": dest_key, "config": Config}
        )


def _run(size: int) -> FakeS3:
    s3 = FakeS3(size)
    _server_side_copy(s3, "src-bkt", "path/to/object.mp4", "dst-bkt", "staged/object.mp4")
    return s3


def test_a_small_object_uses_one_copy_object() -> None:
    """Below the threshold multipart orchestration would only add overhead."""
    s3 = _run(8 * 1024**2)  # 8 MiB
    assert len(s3.copy_object_calls) == 1
    assert s3.managed_copy_calls == []
    call = s3.copy_object_calls[0]
    assert call["CopySource"] == {"Bucket": "src-bkt", "Key": "path/to/object.mp4"}
    assert call["Bucket"] == "dst-bkt"
    assert call["Key"] == "staged/object.mp4"


def test_object_at_the_threshold_still_uses_one_copy_object() -> None:
    s3 = _run(_SINGLE_COPY_MAX_BYTES)
    assert len(s3.copy_object_calls) == 1
    assert s3.managed_copy_calls == []


def test_the_measured_4_37gb_ingest_takes_the_parallel_path() -> None:
    """The regression that mattered: this size used to take a single CopyObject
    and not return inside the Lambda's budget."""
    s3 = _run(int(4.37 * 1024**3))
    assert s3.copy_object_calls == []
    assert len(s3.managed_copy_calls) == 1


def test_a_multi_gb_object_copies_in_parallel_parts() -> None:
    s3 = _run(3 * 1024**3)
    assert s3.copy_object_calls == []
    cfg = s3.managed_copy_calls[0]["config"]
    assert cfg is not None
    assert cfg.multipart_chunksize == _MULTIPART_CHUNK_BYTES
    assert cfg.max_concurrency == _MULTIPART_CONCURRENCY


def test_part_size_keeps_the_request_count_low() -> None:
    """8 MiB parts made a 4 GiB object ~560 round trips; that is the thing to avoid."""
    parts = 4 * 1024**3 / _MULTIPART_CHUNK_BYTES
    assert parts < 50, f"a 4 GiB object would be {parts:.0f} UploadPartCopy calls"
    # …but still enough parts to actually use the concurrency.
    assert parts > _MULTIPART_CONCURRENCY


def test_concurrency_is_above_the_boto_default() -> None:
    """The copy is server-side, so wall clock falls with concurrency, not bandwidth."""
    assert _MULTIPART_CONCURRENCY > 10


def test_every_path_reads_the_size_once() -> None:
    for size in (1024, 3 * 1024**3):
        s3 = _run(size)
        assert len(s3.head_calls) == 1


def test_the_node_declares_a_timeout_a_multi_gb_copy_can_finish_inside() -> None:
    """THE fix. Unset, the node inherited a 30 s Lambda, and a 4.37 GB staging
    copy only completed because the deterministic destination key makes it
    idempotent and the third retry found it done."""
    import json
    from pathlib import Path

    import handler as handler_module

    manifest = json.loads(
        (Path(handler_module.__file__).resolve().parents[1] / "node-manifest.json").read_text()
    )
    assert manifest["version"] == "1.0.0"
    timeout = manifest["compute"]["timeout_seconds"]
    assert timeout is not None, "an unset timeout falls back to the 30 s profile default"
    assert timeout >= 300
    # Lambda's own hard ceiling; the deployer clamps anything above it.
    assert timeout <= 900
