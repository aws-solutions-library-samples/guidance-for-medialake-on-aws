"""The manifest seam: what the sync ENGINE writes must be what the PROCESSOR reads.

WHY THIS FILE EXISTS SEPARATELY
The engine encodes object keys into an S3 Batch CSV manifest. The processor decodes
them back out of the batch task. Both sides had tests, both suites passed, and the
contract between them was still broken in production: the engine wrote RAW keys while
the processor decoded with ``unquote_plus``. Every object whose key contained a comma
or a newline broke the manifest structurally, and S3 Batch rejected the WHOLE thing
with ``InvalidManifestContent`` — for example 5,088 objects
discovered and 0 processed.

Testing each side in isolation could not catch that, because neither side was wrong
on its own terms. Only the seam was wrong. So this drives the real encoder into the
real decoder and asserts the key that reaches ``_process_object`` is byte-identical to
the key that came back from S3 — no mocked middle, no hand-written expectation of what
the encoding "should" look like.

It deliberately does NOT assert the encoding format. If someone later switches to a
different valid escaping, this test should keep passing; it pins the property that
matters (lossless round trip through both halves), not the mechanism.
"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

# Keys of the shapes that broke the manifest, including the two that took it
# down (the comma and the embedded newline) and the ones most likely to be
# mangled by a naive escaping (spaces, plus, percent, unicode, emoji).
CORPUS_KEYS = [
    "audio/speech/Sam_&_Jo_participant_compressed_audio.wav",
    "images/formats/file,comma.txt.png",
    "images/formats/file\nwithnewline.txt.png",
    "images/formats/file with spaces.txt.png",
    "images/formats/file  with   multiple    spaces.txt.png",
    "images/formats/folder with spaces_file with spaces.txt.png",
    "images/formats/aZ1!-_*'( )?&=+@}{[|^]~<#.png",
    "images/formats/040_unicode_file-émojis-_.txt.png",
    "images/formats/041_unicode_文件-中文.txt.png",
    "images/formats/042_unicode_файл-кириллица.txt.png",
    "images/formats/043_unicode_ファイル-日本語.txt.png",
    "images/formats/file-émojis-🎉.txt.png",
    "images/formats/☃️snowman.txt.png",
    "images/formats/already%20encoded%20looking.png",
    "images/formats/plus+sign.png",
    "models/gltf/scene.gltf",
    "synthetic/video_vp9.webm",
]


def _engine_output_for(keys: list[str]) -> dict[str, str]:
    """Run the REAL engine encoder and return ``{object key: body}`` it wrote."""
    from connectors.workers.sync.engine import handler as engine

    paginator = MagicMock()
    paginator.paginate.return_value = [
        {"Versions": [{"Key": k, "VersionId": "null", "IsLatest": True} for k in keys]}
    ]

    with (
        patch.object(engine, "REPORTS_BUCKET", "infra-bkt"),
        patch.object(engine, "SYNC_CHUNK_SIZE", 5),
        patch.object(engine, "s3_client") as mock_s3,
    ):
        mock_s3.get_paginator.return_value = paginator
        mock_s3.put_object.return_value = {"ETag": '"e"'}
        engine._generate_list_manifest("src-bkt", None, "job-1", "conn-1")
        return {
            c.kwargs["Key"]: c.kwargs["Body"].decode("utf-8")
            for c in mock_s3.put_object.call_args_list
        }


def _manifest_rows(written: dict[str, str]) -> list[str]:
    body = written["connector-sync/sync-manifests/conn-1/job-1/manifest.csv"]
    return [line for line in body.replace("\r\n", "\n").split("\n") if line.strip()]


class TestManifestSeam:
    def test_one_record_per_chunk_and_one_line_per_object(self):
        """The structural properties S3 Batch and the processor rely on.

        A key containing a newline used to split one record across two lines, which is
        what made the whole manifest invalid and blocked every other object. Chunk
        files are newline-separated too, so the same encoding has to hold there.
        """
        written = _engine_output_for(CORPUS_KEYS)
        rows = _manifest_rows(written)

        chunks = sorted(k for k in written if "/chunks/" in k)
        assert len(rows) == len(chunks) == -(-len(CORPUS_KEYS) // 5)
        for row in rows:
            assert row.count(",") == 1, f"record is not two fields: {row!r}"
        lines = [ln for k in chunks for ln in written[k].split("\n") if ln]
        assert len(lines) == len(CORPUS_KEYS)
        for line in lines:
            assert line.count("\t") == 1, f"line is not key and version: {line!r}"

    def test_the_processor_recovers_every_original_key(self):
        """End to end across the seam: engine encode -> S3 Batch task -> processor
        reads the chunk -> decode.

        The processor is driven through its real Lambda entry point so the decode under
        test is the one that actually runs, not a copy of it.
        """
        import io

        from connectors.workers.sync.processor import handler as processor

        written = _engine_output_for(CORPUS_KEYS)
        rows = _manifest_rows(written)

        # S3 Batch delivers each manifest row's Bucket and Key as the task.
        tasks = [
            {
                "taskId": f"t{i}",
                "s3Key": row.split(",", 1)[1],
                # Schema 2.0 names the bucket, not its ARN.
                "s3Bucket": row.split(",", 1)[0],
                "s3VersionId": None,
            }
            for i, row in enumerate(rows)
        ]
        event = {
            "invocationSchemaVersion": "2.0",
            "invocationId": "inv-1",
            "job": {
                "id": "batch-1",
                "userArguments": {
                    "connectorId": "conn-1",
                    "syncJobId": "job-1",
                    "bucketName": "src-bkt",
                    "targetQueueUrl": "https://sqs/q",
                    "tenantId": "default",
                    "manifestMode": "chunks",
                },
            },
            "tasks": tasks,
        }

        seen: list[str] = []

        def _capture(obj, *args, **kwargs):
            seen.append(obj["key"])
            return "new"

        def _get_object(Bucket, Key):  # noqa: N803 — boto3 keyword names
            assert Bucket == "infra-bkt"
            return {"Body": io.BytesIO(written[Key].encode("utf-8"))}

        with (
            patch.object(processor, "REPORTS_BUCKET", "infra-bkt"),
            patch.object(processor, "s3_client") as s3,
            patch.object(processor, "_process_object", side_effect=_capture),
            patch.object(processor, "_update_job_stats"),
        ):
            s3.get_object.side_effect = _get_object
            response = processor.handler(event, MagicMock())

        assert sorted(seen) == sorted(CORPUS_KEYS), (
            "the processor must recover each original key exactly. Missing: "
            f"{sorted(set(CORPUS_KEYS) - set(seen))!r}; unexpected: "
            f"{sorted(set(seen) - set(CORPUS_KEYS))!r}"
        )
        assert len(seen) == len(CORPUS_KEYS)
        # Every task accounted for, and every chunk succeeded.
        assert len(response["results"]) == len(rows)
        assert {r["resultCode"] for r in response["results"]} == {"Succeeded"}
        # The schema version is echoed (S3 Batch fails the whole invocation on a
        # mismatch even when the results say Succeeded).
        assert response["invocationSchemaVersion"] == "2.0"

    def test_a_key_that_looks_pre_encoded_is_not_double_decoded(self):
        """`already%20encoded%20looking.png` is a real key containing a literal '%'.

        If the encoder passed '%' through, the processor's decode would turn it into a
        space and the object would be looked up under a name that does not exist: a
        silent 404 per object rather than a loud manifest rejection, which is worse.
        """
        from urllib.parse import unquote

        original = "images/formats/already%20encoded%20looking.png"
        written = _engine_output_for([original])
        (chunk,) = [k for k in written if "/chunks/" in k]
        encoded = written[chunk].split("\n")[0].split("\t")[0]
        assert "%25" in encoded, f"the literal '%' must be escaped, got {encoded!r}"
        assert unquote(encoded) == original


# The second seam: processor -> relay -> connector Worker. The Worker parses the relayed
# message as an EventBridge S3 event and uses ``detail.object.key`` as is, because an
# EventBridge S3 event key is not URL-encoded (``S3Object`` in
# extensions/connectors/s3/<version>/src has no key decoder). A key the relay
# forwards must reach the Worker unchanged.
SECOND_SEAM_KEYS = [
    *CORPUS_KEYS,
    "images/formats/a&b_c=d_e+f.txt.png",
    "images/formats/literal%2Bplus.png",
    "images/formats/literal%20space.png",
    "images/formats/file\rwithcarriagereturn.txt.png",
    "C++/v1+v2 notes, 2026+.png",
]


def _worker_key(key: str) -> str:
    """The Worker's key handling: none, the EventBridge key is used as is."""
    return key


class TestRelayWorkerSeam:
    def test_the_worker_does_not_decode_the_key(self):
        """Pins the assumption ``_worker_key`` makes about the shipped Worker."""
        from pathlib import Path

        connectors = Path(__file__).resolve().parents[4] / "extensions/connectors/s3"
        latest = max(
            (p for p in connectors.iterdir() if (p / "src/handler.py").is_file()),
            key=lambda p: tuple(int(x) for x in p.name.split(".")),
        )
        # 1.1.0 splits the handler into modules: the key is read in object_ingest and friends.
        source = "\n".join(p.read_text() for p in sorted((latest / "src").glob("*.py")))
        assert "def decode_key" not in source
        assert "unquote" not in source

    def test_a_synced_key_reaches_the_worker_byte_identical(self):
        """Engine chunk -> processor decode -> relay -> Worker decode, end to end."""
        import json

        from connectors.workers.sync.processor import handler as processor
        from connectors.workers.sync.relay import handler as relay

        written = _engine_output_for(SECOND_SEAM_KEYS)
        chunk_body = "\n".join(written[k] for k in sorted(written) if "/chunks/" in k)
        task = {
            "s3Bucket": "infra-bkt",
            "s3Key": "connector-sync/sync-manifests/conn-1/job-1/chunks/c.tsv",
        }
        with (
            patch.object(processor, "REPORTS_BUCKET", "infra-bkt"),
            patch.object(processor, "s3_client") as s3,
        ):
            s3.get_object.return_value = {"Body": MagicMock(read=lambda: chunk_body.encode())}
            objs = processor._read_chunk(task, "conn-1", "job-1")

        worker_keys: list[str] = []
        with patch.object(relay, "sqs") as mock_sqs:
            for obj in objs:
                record = MagicMock()
                record.body = json.dumps(
                    {
                        "connectorId": "conn-1",
                        "jobId": "job-1",
                        "bucketName": "b",
                        "targetQueueUrl": "https://sqs/q",
                        "object": obj,
                    }
                )
                relay.record_handler(record)
                sent = json.loads(mock_sqs.send_message.call_args.kwargs["MessageBody"])
                worker_keys.append(_worker_key(sent["detail"]["object"]["key"]))

        assert worker_keys == SECOND_SEAM_KEYS, "\n".join(
            f"  sent {a!r} -> worker saw {b!r}"
            for a, b in zip(SECOND_SEAM_KEYS, worker_keys, strict=False)
            if a != b
        )
