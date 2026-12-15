"""A sync honours the connector's ``prefixFilter`` and counts what it leaves out as skipped.

On dev a connector filtered to 3 objects queued all 5,088 bucket objects; the Worker
skipped 5,085 of them, and the job still reported ``objects_created`` 5,086 because the
sync counts every object it relays as created.
"""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import pytest

from connectors.workers.sync.engine import handler as engine
from connectors.workers.sync.intake import handler as intake
from connectors.workers.sync.processor import handler as proc

FILTER = {"include": ["media/*.mp4", "docs/"], "exclude": ["media/tmp/*"]}


class TestScanPrefixes:
    def test_no_filter_lists_the_connector_prefix_as_before(self):
        assert engine._scan_prefixes("media/", None) == ["media/"]
        assert engine._scan_prefixes(None, None) == []
        assert engine._scan_prefixes(None, {"exclude": ["tmp/"]}) == []

    def test_include_patterns_list_from_their_literal_head(self):
        assert engine._scan_prefixes(None, FILTER) == ["media/", "docs/"]

    def test_heads_stay_inside_the_connector_prefix(self):
        got = engine._scan_prefixes("media/", {"include": ["media/a/*.mp4", "docs/", "me*"]})
        # "me*" has head "me": the connector prefix is the narrower listing.
        assert got == ["media/a/", "media/"]

    def test_a_pattern_with_no_literal_head_cannot_narrow(self):
        assert engine._scan_prefixes("p/", {"include": ["docs/", "*.mp4"]}) == ["p/"]
        assert engine._scan_prefixes(None, {"include": ["docs/", "*.mp4"]}) == []

    def test_too_many_prefixes_fall_back_to_the_connector_prefix(self):
        many = {"include": [f"d{i}/" for i in range(11)]}
        assert engine._scan_prefixes("", many) == []

    def test_includes_outside_the_connector_prefix_fall_back(self):
        assert engine._scan_prefixes("a/", {"include": ["b/"]}) == ["a/"]


def test_filter_argument_is_omitted_when_empty_or_too_long():
    assert engine._filter_argument(None) == ""
    assert engine._filter_argument({"include": [], "exclude": []}) == ""
    assert json.loads(engine._filter_argument(FILTER)) == FILTER
    assert engine._filter_argument({"include": ["x" * 2000]}) == ""


class TestGeneratedJobHonoursTheFilter:
    def test_batch_lists_only_the_include_prefixes_and_forwards_the_filter(self):
        with (
            patch.object(engine, "ACCOUNT_ID", "1"),
            patch.object(engine, "BATCH_ROLE_ARN", "arn:role"),
            patch.object(engine, "REPORTS_BUCKET", "infra"),
            patch.object(engine, "s3control") as s3control,
        ):
            s3control.create_job.return_value = {"JobId": "b-1"}
            engine._create_generated_batch_job(
                "src",
                None,
                "c-1",
                "t",
                "j-1",
                "https://q",
                "arn:fn",
                prefix_filter=FILTER,
            )
        kw = s3control.create_job.call_args.kwargs
        gen = kw["ManifestGenerator"]["S3JobManifestGenerator"]
        assert gen["Filter"] == {"KeyNameConstraint": {"MatchAnyPrefix": ["media/", "docs/"]}}
        sent = kw["Operation"]["LambdaInvoke"]["UserArguments"]["prefixFilter"]
        assert json.loads(sent) == FILTER

    def test_list_mode_keeps_only_keys_the_filter_allows(self):
        page = {
            "Versions": [
                {"Key": k, "VersionId": "v", "IsLatest": True}
                for k in ["media/a.mp4", "media/a.jpg", "media/tmp/b.mp4", "docs/x.txt", "other/y"]
            ]
        }
        with (
            patch.object(engine, "REPORTS_BUCKET", "infra"),
            patch.object(engine, "s3_client") as s3,
        ):
            s3.get_paginator.return_value.paginate.return_value = [page]
            s3.put_object.return_value = {"ETag": '"e"'}
            out = engine._generate_list_manifest("src", None, "j", "c", FILTER)
        assert out["count"] == 2


def _intake_event(arguments):
    return {
        "invocationSchemaVersion": "2.0",
        "invocationId": "i",
        "job": {"id": "b", "userArguments": arguments},
        "tasks": [{"taskId": "t0", "s3Bucket": "src", "s3Key": "a/b.png"}],
    }


def test_intake_forwards_the_filter_on_each_queued_object():
    args = {"syncJobId": "j", "bucketName": "src", "prefixFilter": '{"include":["a/"]}'}
    with (
        patch.object(intake, "SYNC_WORK_QUEUE_URL", "https://q"),
        patch.object(intake, "sqs") as sqs,
        patch.object(intake, "dynamodb"),
    ):
        intake.handler(_intake_event(args), MagicMock())
    body = json.loads(sqs.send_message.call_args.kwargs["MessageBody"])
    assert body["prefixFilter"] == '{"include":["a/"]}'


def test_intake_message_is_unchanged_without_a_filter():
    with (
        patch.object(intake, "SYNC_WORK_QUEUE_URL", "https://q"),
        patch.object(intake, "sqs") as sqs,
        patch.object(intake, "dynamodb"),
    ):
        intake.handler(_intake_event({"syncJobId": "j", "bucketName": "src"}), MagicMock())
    assert "prefixFilter" not in json.loads(sqs.send_message.call_args.kwargs["MessageBody"])


class TestProcessorSkipsFilteredObjects:
    def test_a_filtered_out_object_is_skipped_not_created(self):
        objs = [{"key": "media/a.mp4"}, {"key": "other/b.png"}, {"key": "media/tmp/c.mp4"}]
        with patch.object(proc, "_process_object", return_value="new") as process:
            counts, failed, _ = proc._run_objects(
                objs, "c", "j", "src", "https://q", "t", prefix_filter=FILTER
            )
        assert counts["new"] == 1
        assert counts["skipped"] == 2
        assert failed == []
        process.assert_called_once()  # no catalog lookup or relay for the other two

    def test_no_filter_processes_every_object(self):
        with patch.object(proc, "_process_object", return_value="new"):
            counts, _, _ = proc._run_objects(
                [{"key": "x/a"}, {"key": "y/b"}], "c", "j", "src", "https://q", "t"
            )
        assert counts["new"] == 2

    @pytest.mark.parametrize("raw", [None, "", "not json", "[]", "{}"])
    def test_an_unusable_filter_argument_means_no_filter(self, raw):
        assert proc._parse_filter(raw) is None

    def test_queue_messages_carry_the_filter_to_the_stats(self):
        record = {
            "messageId": "m",
            "body": json.dumps(
                {
                    "syncJobId": "j",
                    "connectorId": "c",
                    "bucketName": "src",
                    "key": "other/b.png",
                    "prefixFilter": json.dumps({"include": ["media/"]}),
                }
            ),
        }
        with (
            patch.object(proc, "_process_object", return_value="new"),
            patch.object(proc, "_update_job_stats") as stats,
        ):
            proc._consume_work_queue({"Records": [record]})
        assert stats.call_args.kwargs["new"] == 0
        assert stats.call_args.kwargs["skipped"] == 1

    def test_batch_task_outside_the_filter_is_counted_skipped(self):
        event = {
            "invocationSchemaVersion": "2.0",
            "invocationId": "i",
            "job": {
                "id": "b",
                "userArguments": {
                    "connectorId": "c",
                    "syncJobId": "j",
                    "bucketName": "src",
                    "prefixFilter": json.dumps({"include": ["media/"]}),
                },
            },
            "tasks": [
                {"taskId": "t1", "s3Key": "media/a.png", "s3Bucket": "src"},
                {"taskId": "t2", "s3Key": "other/b.png", "s3Bucket": "src"},
            ],
        }
        with (
            patch.object(proc, "_process_object", return_value="new") as process,
            patch.object(proc, "_update_job_stats") as stats,
        ):
            proc.handler(event, MagicMock())
        assert process.call_count == 1
        assert stats.call_args.kwargs["new"] == 1
        assert stats.call_args.kwargs["skipped"] == 1
