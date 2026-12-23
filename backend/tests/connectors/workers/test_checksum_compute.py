"""Async CRC64NVME compute worker."""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import pytest
from aws_lambda_powertools.utilities.data_classes.sqs_event import SQSRecord

from connectors.workers.checksum_compute import handler as h
from tests._support.signing import RecordingSigner


def _record(**overrides):
    body = {
        "bucket": "b",
        "key": "dir/x.mp4",
        "storageLocation": {"provider": "s3", "uri": "s3://b/dir/x.mp4"},
        "connectorId": "c1",
        "tenantId": "t1",
        "region": "us-east-1",
    }
    body.update(overrides)
    return SQSRecord({"body": json.dumps(body)})


def _fake_crc(data: bytes, previous: int) -> int:
    """A stand-in running checksum: the byte count (awscrt is absent in tests)."""
    return previous + len(data)


def _fake_s3_with_chunks(chunks):
    body = MagicMock()
    body.iter_chunks.return_value = iter(chunks)
    s3 = MagicMock()
    s3.get_object.return_value = {"Body": body}
    return s3


class TestRecordHandler:
    def test_computes_and_reregisters(self):
        posts = []
        with (
            patch.object(h, "base_url_configured", return_value=True),
            patch.object(h, "service_url", return_value="https://assets.example/assets"),
            patch.object(h.boto3, "client", return_value=_fake_s3_with_chunks([b"abc", b"def"])),
            patch.object(h, "_crc_fn", return_value=_fake_crc),
            patch.object(
                h,
                "_post_assets_with_checksum",
                side_effect=lambda *a, **k: posts.append((a, k)) or 201,
            ),
        ):
            result = h.record_handler(_record())
        assert result["status"] == "computed"
        assert len(posts) == 1
        # checksum value threaded into the re-register
        assert posts[0][0][1] == h.crc64nvme_encode(6)

    def test_skips_when_crc_unavailable(self):
        with (
            patch.object(h, "base_url_configured", return_value=True),
            patch.object(h, "service_url", return_value="https://assets.example/assets"),
            patch.object(h.boto3, "client", return_value=_fake_s3_with_chunks([b"abc"])),
            patch.object(h, "_crc_fn", return_value=None),
            patch.object(h, "_post_assets_with_checksum") as post,
        ):
            result = h.record_handler(_record())
        # A NAMED terminal reason, not "skipped". Every hashing failure
        # used to end in the same absence — an asset with no hash — with nothing
        # saying which of five causes produced it. An absence cannot be alarmed on
        # and cannot be told apart from an asset registered two seconds ago.
        assert result["status"] == "terminal"
        assert result["reason"] == "crt_unavailable"
        assert result["hash_state"] == "unavailable"
        post.assert_not_called()  # no re-register when there is no digest

    def test_transient_s3_error_raises_for_retry(self):
        s3 = MagicMock()
        s3.get_object.side_effect = RuntimeError("throttled")

        # Consume the chunk stream (as the real CRC does) so the S3 read error surfaces;
        # the real awscrt CRC is not present in this environment, so drive iteration here.
        def _consume(chunks, **_kw):
            for _ in chunks:
                pass
            return "x"

        with (
            patch.object(h, "base_url_configured", return_value=True),
            patch.object(h, "service_url", return_value="https://assets.example/assets"),
            patch.object(h.boto3, "client", return_value=s3),
            patch.object(h, "_crc_fn", return_value=_fake_crc),
            pytest.raises(h.ChecksumComputeError),
        ):
            h.record_handler(_record())

    def test_no_reregister_when_asset_service_url_unset(self):
        with (
            patch.object(h, "base_url_configured", return_value=False),
            patch.object(h.boto3, "client", return_value=_fake_s3_with_chunks([b"abc"])),
            patch.object(h, "_crc_fn", return_value=_fake_crc),
            patch.object(h, "_post_assets_with_checksum") as post,
        ):
            result = h.record_handler(_record())
        # The most misleading of the five gaps. This used to report
        # `computed`: the digest WAS computed, was attached to nothing, and the
        # record claimed success. Nothing retried, because nothing had failed, so
        # the asset stayed hashless with a successful compute in its history.
        #
        # Terminal rather than retried: an unconfigured base URL does not fix
        # itself, so redriving would burn the retries and then DLQ the record with a
        # misleading "unreachable" story.
        assert result["status"] == "terminal"
        assert result["reason"] == "consumer_url_unconfigured"
        assert result["hash_state"] == "unavailable"
        post.assert_not_called()


class _AssetService:
    """A scripted Asset Service behind ``_signed_call``: answers by method and URL
    fragment, and records every call so a test can read what was sent."""

    def __init__(self, answers: dict):
        self.answers = answers
        self.calls: list[dict] = []

    def __call__(self, method, url, *, tenant_id, region, body=None, idempotency_key=None):
        self.calls.append(
            {
                "method": method,
                "url": url,
                "body": body,
                "key": idempotency_key,
                "tenant": tenant_id,
            }
        )
        for (answer_method, fragment), answer in self.answers.items():
            if answer_method == method and fragment in url:
                if isinstance(answer, Exception):
                    raise answer
                return answer
        raise AssertionError(f"unexpected Asset Service call: {method} {url}")

    def posts(self) -> list[dict]:
        return [c for c in self.calls if c["method"] == "POST"]


def _service_url(path, sub_path=""):
    return f"https://api.example/v1/{path.strip('/')}" + (f"/{sub_path}" if sub_path else "")


LOCATION = {"rootId": "c1", "key": "shared/default/uploads/cut.edl"}


def _attach(service: _AssetService, size=530):
    with (
        patch.object(h, "_signed_call", service),
        patch.object(h, "service_url", side_effect=_service_url),
    ):
        return h._post_assets_with_checksum(
            LOCATION, "Y3JjNjQ=", "c1", "t1", "us-east-1", size=size
        )


class TestTheAttachIsARequestTheAssetServiceAccepts:
    """Every deferred checksum was refused with a 400 and dropped, because
    the re-POST had no ``classification`` and POST /assets requires one."""

    REGISTERED = {
        ("GET", "/assets/by-location"): (200, {"assetId": "a-1"}),
        ("GET", "/assets/a-1"): (200, {"assetId": "a-1", "assetType": "document"}),
        ("POST", "/assets"): (200, {"decision": "no_op", "hashAttached": True}),
    }

    def test_the_registered_assets_classification_and_the_size_are_sent(self):
        service = _AssetService(dict(self.REGISTERED))
        assert _attach(service) == 200

        lookup = service.calls[0]
        # The lookup names the connector's root and the key; no bucket or URI.
        assert "rootId=c1" in lookup["url"]
        assert "key=shared%2Fdefault%2Fuploads%2Fcut.edl" in lookup["url"]
        assert "storageUri" not in lookup["url"]
        [post] = service.posts()
        assert post["body"] == {
            "source": "connector",
            "storageLocation": LOCATION,
            "connectorId": "c1",
            "classification": {"mediaType": "document"},
            "checksum": {"algorithm": "CRC64NVME", "value": "Y3JjNjQ="},
            "size": 530,
        }
        assert post["key"]  # idempotent re-delivery
        assert {c["tenant"] for c in service.calls} == {"t1"}

    def test_an_unknown_size_is_left_out(self):
        service = _AssetService(dict(self.REGISTERED))
        _attach(service, size=None)
        assert "size" not in service.posts()[0]["body"]

    def test_a_location_not_registered_yet_redrives(self):
        """The Worker enqueues the compute before it registers the object, so "not
        found" means "not yet"."""
        service = _AssetService({("GET", "/assets/by-location"): (404, {})})
        with pytest.raises(h.ChecksumComputeError, match="not registered yet"):
            _attach(service)
        assert service.posts() == []

    def test_a_pending_duplicate_review_is_not_attached(self):
        service = _AssetService(
            {("GET", "/assets/by-location"): (200, {"assetId": None, "pendingReview": True})}
        )
        assert _attach(service) == 409
        assert service.posts() == []

    @pytest.mark.parametrize(
        ("answer", "expected"),
        [((403, {"error": {"message": "denied"}}), 403), ((200, {"assetId": "a-1"}), 422)],
    )
    def test_an_unreadable_media_type_is_terminal(self, answer, expected):
        service = _AssetService(
            {
                ("GET", "/assets/by-location"): (200, {"assetId": "a-1"}),
                ("GET", "/assets/a-1"): answer,
            }
        )
        assert _attach(service) == expected
        assert service.posts() == []

    def test_a_refused_post_is_returned_for_the_terminal_outcome(self):
        answers = dict(self.REGISTERED)
        answers[("POST", "/assets")] = (
            400,
            {"error": {"message": "classification: Field required"}},
        )
        assert _attach(_AssetService(answers)) == 400


class TestSignedCall:
    """Only transient failures redrive; every other status reaches the caller with the
    service's own explanation."""

    @staticmethod
    def _call(urlopen):
        with (
            patch("botocore.session.Session"),
            patch("shared_utilities.service_signing.sign_platform_request", RecordingSigner()),
            patch.object(h.urllib.request, "urlopen", urlopen),
        ):
            return h._signed_call(
                "POST", "https://api.example/v1/assets", tenant_id="t1", region="us-east-1", body={}
            )

    @staticmethod
    def _http_error(code, payload):
        import io
        import urllib.error

        return urllib.error.HTTPError(
            "https://api.example/v1/assets",
            code,
            "error",
            {},
            io.BytesIO(json.dumps(payload).encode()),
        )

    @pytest.mark.parametrize("code", [429, 500, 503])
    def test_throttling_and_server_errors_redrive(self, code):
        with pytest.raises(h.ChecksumComputeError):
            self._call(MagicMock(side_effect=self._http_error(code, {})))

    def test_a_refusal_comes_back_with_its_reason(self):
        status, body = self._call(
            MagicMock(side_effect=self._http_error(400, {"error": {"message": "nope"}}))
        )
        assert status == 400
        assert h._error_text(body) == "nope"

    def test_a_success_is_unwrapped_from_the_envelope(self):
        response = MagicMock(status=200)
        response.read.return_value = json.dumps({"data": {"decision": "no_op"}}).encode()
        response.__enter__.return_value = response
        assert self._call(MagicMock(return_value=response)) == (200, {"decision": "no_op"})


def test_the_record_handler_sends_the_objects_size():
    """The size is what lets the Asset Service tell changed bytes (a new version) from a
    hash it should attach, for a location registered without one."""
    s3 = _fake_s3_with_chunks([b"abc"])
    s3.get_object.return_value["ContentLength"] = 530

    def _consume(chunks, **_kw):
        for _ in chunks:
            pass
        return "Y3JjNjQ="

    with (
        patch.object(h, "base_url_configured", return_value=True),
        patch.object(h.boto3, "client", return_value=s3),
        patch.object(h, "_crc_fn", return_value=_fake_crc),
        patch.object(h, "_post_assets_with_checksum", return_value=200) as post,
    ):
        assert h.record_handler(_record())["status"] == "computed"
    assert post.call_args.kwargs["size"] == 530


class TestObjectVersion:
    """The compute hashes the version the Worker registered (asset-versions V4b)."""

    def test_reads_and_reregisters_the_enqueued_version(self):
        s3 = _fake_s3_with_chunks([b"abc"])
        posts = []
        with (
            patch.object(h, "base_url_configured", return_value=True),
            patch.object(h.boto3, "client", return_value=s3),
            patch.object(h, "_crc_fn", return_value=_fake_crc),
            patch.object(
                h,
                "_post_assets_with_checksum",
                side_effect=lambda *a, **k: posts.append(k) or 201,
            ),
        ):
            h.record_handler(_record(versionId="v-7"))
        assert s3.get_object.call_args.kwargs["VersionId"] == "v-7"
        assert posts[0]["version_id"] == "v-7"

    def test_an_unversioned_message_reads_the_key(self):
        s3 = _fake_s3_with_chunks([b"abc"])
        with (
            patch.object(h, "base_url_configured", return_value=True),
            patch.object(h.boto3, "client", return_value=s3),
            patch.object(h, "_crc_fn", return_value=_fake_crc),
            patch.object(h, "_post_assets_with_checksum", return_value=201),
        ):
            h.record_handler(_record())
        assert "VersionId" not in s3.get_object.call_args.kwargs


# ---------------------------------------------------------------------------
# Resumable hashing and held versions (hashless versions)
# ---------------------------------------------------------------------------


class _Clock:
    """A Lambda context whose time left drops by ``step`` ms per call."""

    def __init__(self, start: int, step: int) -> None:
        self.left = start
        self.step = step

    def get_remaining_time_in_millis(self) -> int:
        self.left -= self.step
        return self.left


def _s3_serving(data: bytes, chunk: int = 4):
    """A fake S3 that honours ``Range: bytes=N-`` on ``data``."""
    s3 = MagicMock()

    def _get(**kw):
        start = int(kw["Range"].split("=")[1].rstrip("-")) if "Range" in kw else 0
        rest = data[start:]
        body = MagicMock()
        body.iter_chunks.side_effect = lambda chunk_size: iter(
            [rest[i : i + chunk] for i in range(0, len(rest), chunk)]
        )
        return {"Body": body, "ContentLength": len(rest), "ETag": '"e-1"'}

    s3.get_object.side_effect = _get
    return s3


class TestResumableHash:
    def test_a_hash_that_would_time_out_continues_from_its_offset(self, monkeypatch):
        data = b"0123456789abcdef"
        s3 = _s3_serving(data)
        sent = MagicMock()
        monkeypatch.setattr(
            h, "CHECKSUM_COMPUTE_QUEUE_URL", "https://sqs.us-east-1.amazonaws.com/1/q"
        )
        monkeypatch.setitem(h._invocation, "context", _Clock(start=200_000, step=60_000))
        with (
            patch.object(h, "base_url_configured", return_value=True),
            patch.object(h.boto3, "client", return_value=s3),
            patch.object(h, "_sqs", return_value=sent),
            patch.object(h, "_crc_fn", return_value=_fake_crc),
            patch.object(h, "_post_assets_with_checksum", return_value=201) as post,
        ):
            first = h.record_handler(_record(versionId="v-1"))
            assert first["status"] == "continued"
            continuation = json.loads(sent.send_message.call_args.kwargs["MessageBody"])
            stamp = sent.send_message.call_args.kwargs["MessageAttributes"]["tenant_id"]
            assert stamp["StringValue"] == (continuation.get("tenantId") or "PLATFORM")
            progress = continuation["progress"]
            assert progress["target"] == "current"
            assert 0 < progress["offset"] < len(data)
            assert progress["size"] == len(data)

            # The next invocation has time to spare and finishes from the offset.
            monkeypatch.setitem(h._invocation, "context", _Clock(start=10**9, step=1))
            done = h.record_handler(SQSRecord({"body": json.dumps(continuation)}))
        assert done["status"] == "computed"
        assert s3.get_object.call_args.kwargs["Range"] == f"bytes={progress['offset']}-"
        assert s3.get_object.call_args.kwargs["VersionId"] == "v-1"
        # The running CRC over both invocations equals one pass over the whole object.
        assert post.call_args.args[1] == h.crc64nvme_encode(len(data))
        assert post.call_args.kwargs["size"] == len(data)

    def test_an_unversioned_object_is_pinned_by_its_etag_between_invocations(self, monkeypatch):
        s3 = _s3_serving(b"0123456789")
        continuation = {
            "bucket": "b",
            "key": "dir/x.mp4",
            "progress": {"target": "current", "offset": 4, "crc": 4, "size": 10, "etag": '"e-1"'},
        }
        with (
            patch.object(h, "base_url_configured", return_value=True),
            patch.object(h.boto3, "client", return_value=s3),
            patch.object(h, "_crc_fn", return_value=_fake_crc),
            patch.object(h, "_post_assets_with_checksum", return_value=201) as post,
        ):
            h.record_handler(SQSRecord({"body": json.dumps(continuation)}))
        assert s3.get_object.call_args.kwargs["IfMatch"] == '"e-1"'
        assert post.call_args.args[1] == h.crc64nvme_encode(10)

    def test_an_object_overwritten_mid_hash_is_superseded(self):
        from botocore.exceptions import ClientError

        s3 = MagicMock()
        s3.get_object.side_effect = ClientError(
            {"Error": {"Code": "PreconditionFailed"}}, "GetObject"
        )
        with (
            patch.object(h, "base_url_configured", return_value=True),
            patch.object(h.boto3, "client", return_value=s3),
            patch.object(h, "_crc_fn", return_value=_fake_crc),
            patch.object(h, "_post_assets_with_checksum") as post,
        ):
            assert h.record_handler(_record())["status"] == "superseded"
        post.assert_not_called()

    def test_without_its_own_queue_the_hash_never_pauses(self, monkeypatch):
        monkeypatch.setattr(h, "CHECKSUM_COMPUTE_QUEUE_URL", "")
        monkeypatch.setitem(h._invocation, "context", _Clock(start=1, step=1))
        with (
            patch.object(h, "base_url_configured", return_value=True),
            patch.object(h.boto3, "client", return_value=_s3_serving(b"abcdefgh")),
            patch.object(h, "_crc_fn", return_value=_fake_crc),
            patch.object(h, "_post_assets_with_checksum", return_value=201),
        ):
            assert h.record_handler(_record())["status"] == "computed"


CONNECTOR_QUEUE = "https://sqs.us-east-1.amazonaws.com/1/m2-dev-connector-c1-ingestion"
EVENT = {"source": "aws.s3", "detail": {"object": {"key": "dir/x.mp4"}}}


def _held(**replay):
    return _record(
        versionId="v-2",
        replay={"queueUrl": CONNECTOR_QUEUE, "body": EVENT, "priorHashed": True, **replay},
    )


class TestHeldVersion:
    def test_the_event_goes_back_to_its_connector_with_the_checksum(self):
        sqs = MagicMock()
        with (
            patch.object(h, "base_url_configured", return_value=True),
            patch.object(h.boto3, "client", return_value=_s3_serving(b"abcdef")),
            patch.object(h, "_sqs", return_value=sqs),
            patch.object(h, "_crc_fn", return_value=_fake_crc),
            patch.object(h, "_post_assets_with_checksum") as post,
        ):
            assert h.record_handler(_held())["status"] == "replayed"
        # Only the Worker's registration decides a held version and starts pipelines.
        post.assert_not_called()
        kwargs = sqs.send_message.call_args.kwargs
        assert kwargs["QueueUrl"] == CONNECTOR_QUEUE
        body = json.loads(kwargs["MessageBody"])
        assert body["detail"] == EVENT["detail"]
        assert body["_checksum"] == {
            "algorithm": "CRC64NVME",
            "value": h.crc64nvme_encode(6),
            "versionId": "v-2",
            "size": 6,
        }

    def test_a_hashless_replaced_version_is_hashed_and_attached_first(self):
        sqs = MagicMock()
        order = []
        with (
            patch.object(h, "base_url_configured", return_value=True),
            patch.object(h.boto3, "client", return_value=_s3_serving(b"abcdef")),
            patch.object(h, "_sqs", return_value=sqs),
            patch.object(h, "_crc_fn", return_value=_fake_crc),
            patch.object(
                h,
                "_post_assets_with_checksum",
                side_effect=lambda *a, **k: order.append(("attach", k["version_id"])) or 200,
            ),
        ):
            sqs.send_message.side_effect = lambda **k: order.append(("replay", None))
            h.record_handler(_held(priorObjectVersionId="v-1", priorHashed=False))
        assert order == [("attach", "v-1"), ("replay", None)]

    def test_an_unreadable_held_version_comes_back_without_a_checksum(self):
        from botocore.exceptions import ClientError

        s3 = MagicMock()
        s3.get_object.side_effect = ClientError({"Error": {"Code": "AccessDenied"}}, "GetObject")
        sqs = MagicMock()
        with (
            patch.object(h, "base_url_configured", return_value=True),
            patch.object(h.boto3, "client", return_value=s3),
            patch.object(h, "_sqs", return_value=sqs),
            patch.object(h, "_crc_fn", return_value=_fake_crc),
        ):
            assert h.record_handler(_held())["status"] == "terminal"
        body = json.loads(sqs.send_message.call_args.kwargs["MessageBody"])
        assert body["_checksum"] == {"unavailable": True}

    def test_a_transient_read_failure_on_a_held_version_retries(self):
        s3 = MagicMock()
        s3.get_object.side_effect = RuntimeError("throttled")
        with (
            patch.object(h, "base_url_configured", return_value=True),
            patch.object(h.boto3, "client", return_value=s3),
            patch.object(h, "_sqs") as sqs,
            patch.object(h, "_crc_fn", return_value=_fake_crc),
            pytest.raises(h.ChecksumComputeError),
        ):
            h.record_handler(_held())
        sqs.assert_not_called()

    def test_without_awscrt_the_held_event_is_returned_not_lost(self):
        sqs = MagicMock()
        with (
            patch.object(h, "_sqs", return_value=sqs),
            patch.object(h, "_crc_fn", return_value=None),
        ):
            assert h.record_handler(_held())["reason"] == "crt_unavailable"
        assert json.loads(sqs.send_message.call_args.kwargs["MessageBody"])["_checksum"] == {
            "unavailable": True
        }


def test_a_held_version_on_its_last_attempt_is_returned_without_a_checksum():
    s3 = MagicMock()
    s3.get_object.side_effect = RuntimeError("throttled")
    sqs = MagicMock()
    record = SQSRecord(
        {
            "body": _held().body,
            "attributes": {"ApproximateReceiveCount": str(h.REPLAY_LAST_ATTEMPT)},
        }
    )
    with (
        patch.object(h, "base_url_configured", return_value=True),
        patch.object(h.boto3, "client", return_value=s3),
        patch.object(h, "_sqs", return_value=sqs),
        patch.object(h, "_crc_fn", return_value=_fake_crc),
    ):
        assert h.record_handler(record)["status"] == "terminal"
    assert json.loads(sqs.send_message.call_args.kwargs["MessageBody"])["_checksum"] == {
        "unavailable": True
    }


class TestTheLocationIsTheConnectorsRoot:
    """Whatever shape the enqueuing connector sent, the attach names root and key."""

    @pytest.mark.parametrize(
        ("sent", "expected"),
        [
            (None, {"rootId": "c1", "key": "dir/x.mp4"}),
            (
                {"provider": "s3", "uri": "s3://b/dir/x.mp4", "locator": {"versionId": "v1"}},
                {"rootId": "c1", "key": "dir/x.mp4", "objectVersionId": "v1"},
            ),
            (
                {
                    "rootId": "c1",
                    "key": "dir/x.mp4",
                    "objectVersionId": "v2",
                    "storageClass": "GLACIER",
                },
                {
                    "rootId": "c1",
                    "key": "dir/x.mp4",
                    "objectVersionId": "v2",
                    "storageClass": "GLACIER",
                },
            ),
        ],
    )
    def test_root_location(self, sent, expected):
        assert h._root_location(sent, "c1", "dir/x.mp4") == expected
