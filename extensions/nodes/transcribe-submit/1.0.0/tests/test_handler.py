"""Unit tests for the transcribe-submit node handler (1.0.0).

This node's whole job is to start a provider job and hand back a handle that
``wait-for-async-job`` can park on. So the invariants worth pinning are the ones
whose violation strands an execution rather than failing it:

* **``event_source`` must be exactly ``media-lake.models``.** The completion router
  classifies events by source against a fixed registry, and there is no
  EventBridge rule for a source outside it. A typo here does not error — the
  execution simply waits out its full timeout. It is the Models Service's own
  source rather than ``aws.transcribe`` because the job is submitted through
  ``POST /v1/models/invoke`` with ``async=true``, so the service polls the provider
  and announces the terminal state itself.
* **The handle must carry a non-empty ``job_id``.** The wait node would otherwise
  register a pending job nothing can ever match.
* **The submit must not wait.** No sleep, no loop — the pause is the task token's
  job, not a Lambda's.
* **``metadata`` must carry the asset id.** It is the only channel that survives
  the pause; the trigger payload is out of scope by the time the transcript is
  read, so an asset id missing here cannot be recovered downstream.
* **An ``s3://`` URI, not a presigned URL.** Batch transcription reads the object
  from S3 itself, so a presigned https URL is rejected here rather than sent and
  failed minutes later by the provider.
"""

from __future__ import annotations

import importlib.util
import logging
import os
import sys

import pytest
from node_middleware import NodeContext, NodeInput

# Load under a node-unique module name: every node ships a top-level ``handler``
# module and Python caches that name in sys.modules, so a combined test session
# would otherwise bind this suite to whichever node imported first.
_HANDLER_PATH = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src", "handler.py"))
_MODULE_NAME = "transcribe_submit_handler_1_0_0"
_spec = importlib.util.spec_from_file_location(_MODULE_NAME, _HANDLER_PATH)
assert _spec is not None and _spec.loader is not None
h = importlib.util.module_from_spec(_spec)
sys.modules[_MODULE_NAME] = h
_spec.loader.exec_module(h)


#: A job name in the grammar the Models Service mints — tenant-carrying.
JOB_ID = "mltx.dC0x.0123456789abcdef0123456789abcdef"

#: What presign-url emits: the presigned URL AND the underlying S3 URI.
PRESIGN_OUTPUT = {
    "url": "https://derived.s3.amazonaws.com/proxy.mp3?X-Amz-Signature=deadbeef",
    "uri": "s3://ml2-dev-derived/tenant/default/assets/a-1/proxy.mp3",
    "bucket": "ml2-dev-derived",
    "key": "tenant/default/assets/a-1/proxy.mp3",
    "asset_id": "a-1",
    "purpose": "viewing_proxy",
    "media_kind": "audio",
    "skipped": False,
}


class _FakeModels:
    """Records transcribe() calls and answers with a canned submission.

    Deliberately does NOT implement ``get_job()``: if this node ever read the job
    it just created, the test fails with an AttributeError rather than the node
    quietly collecting a job that cannot possibly be finished yet.
    """

    def __init__(self, response: dict | None = None, error: Exception | None = None) -> None:
        self.calls: list[dict] = []
        self._response = (
            response
            if response is not None
            else {
                "jobId": JOB_ID,
                "status": "queued",
                "statusUrl": f"/v1/models/jobs/{JOB_ID}",
                "estimatedCompletionSeconds": 60,
                # What the alias RESOLVED to. The submit response carries this so
                # the handle records the model that actually ran rather than the
                # alias, which can be re-pointed before the transcript is read.
                "provider": {
                    "id": "aws-transcribe",
                    "modelId": "batch",
                    "region": "us-east-1",
                },
            }
        )
        self._error = error

    def transcribe(
        self,
        model,
        audio_url=None,
        *,
        audio_s3_uri=None,
        regions=None,
        language=None,
        translate=False,
        diarize=False,
        max_speakers=None,
        metadata=None,
        async_=False,
    ):
        self.calls.append(
            {
                "model": model,
                "audio_url": audio_url,
                "audio_s3_uri": audio_s3_uri,
                "language": language,
                "translate": translate,
                "diarize": diarize,
                "max_speakers": max_speakers,
                "metadata": metadata,
                "async_": async_,
            }
        )
        if self._error is not None:
            raise self._error
        return self._response


class _CapturingLogger(logging.Logger):
    def __init__(self) -> None:
        super().__init__("capture")
        self.records: list[tuple[str, dict]] = []

    def info(self, msg, *args, **kwargs):  # noqa: D102
        self.records.append((str(msg), kwargs.get("extra") or {}))


def _run(
    config: dict,
    data: dict | None = None,
    *,
    models: _FakeModels | None = None,
    logger=None,
):
    fake_models = models if models is not None else _FakeModels()
    ctx = NodeContext(
        pipeline_id="p-1",
        execution_id="e-1",
        correlation_id="c-1",
        tenant_id="t-1",
        node_id="transcribe-submit",
        instance_id="n_submit01",
        version="1.1.0",
        node_run_id="nr-1",
        config=config,
        models=fake_models,
        logger=logger or logging.getLogger("test"),
        data_bucket="data-bucket",
        execution_prefix="executions/t-1/p-1/e-1/",
    )
    out = h.handler.__wrapped__(ctx, NodeInput(data=data or {}))
    return out, fake_models


# ---------------------------------------------------------------------------
# The async_job_handle contract
# ---------------------------------------------------------------------------


def test_emits_the_job_handle_wait_for_async_job_consumes():
    out, _ = _run({}, PRESIGN_OUTPUT)

    assert out.data["event_source"] == "media-lake.models"
    assert out.data["job_id"] == JOB_ID
    assert isinstance(out.data["metadata"], dict)


def test_event_source_matches_the_completion_registry_exactly():
    """A source outside the router's registry has no EventBridge rule, so a typo
    does not fail the step — it strands the execution until its deadline."""
    assert h.EVENT_SOURCE == "media-lake.models"
    out, _ = _run({}, PRESIGN_OUTPUT)
    assert out.data["event_source"] == h.EVENT_SOURCE


def test_metadata_carries_what_survives_the_pause():
    """The trigger payload is out of scope by the time the transcript is read, so
    anything the reader needs has to be here."""
    out, _ = _run({}, PRESIGN_OUTPUT)
    metadata = out.data["metadata"]

    assert metadata["asset_id"] == "a-1"
    assert metadata["model_id"] == "aws-transcribe/batch"
    assert metadata["language"] == "en-US"
    assert metadata["translate"] is False
    assert metadata["audio_s3_uri"] == PRESIGN_OUTPUT["uri"]


def test_an_empty_job_id_is_a_failure_not_a_handle():
    """A handle with no id would register a pending job nothing can match."""
    models = _FakeModels({"status": "processing"})
    with pytest.raises(RuntimeError, match="returned no jobId"):
        _run({}, PRESIGN_OUTPUT, models=models)


def test_status_is_restated_in_data_because_templates_cannot_read_the_envelope():
    out, _ = _run({}, PRESIGN_OUTPUT)
    assert out.data["status"] == "submitted"
    assert out.data["skipped"] is False


# ---------------------------------------------------------------------------
# Input resolution
# ---------------------------------------------------------------------------


def test_s3_uri_falls_back_to_the_upstream_presign_uri():
    """The presign → submit pairing: wire the two nodes and it works unconfigured."""
    _, models = _run({}, PRESIGN_OUTPUT)
    assert models.calls[0]["audio_s3_uri"] == PRESIGN_OUTPUT["uri"]


def test_configured_s3_uri_wins_over_the_upstream():
    _, models = _run({"audioS3Uri": "s3://explicit/a.mp3"}, PRESIGN_OUTPUT)
    assert models.calls[0]["audio_s3_uri"] == "s3://explicit/a.mp3"


@pytest.mark.parametrize("key", ["uri", "s3_uri", "audio_s3_uri"])
def test_upstream_uri_is_read_from_any_of_the_conventional_keys(key):
    _, models = _run({}, {key: "s3://bucket/a.mp3", "asset_id": "a-1"})
    assert models.calls[0]["audio_s3_uri"] == "s3://bucket/a.mp3"


def test_asset_id_falls_back_to_upstream_then_detail():
    out, _ = _run({}, {"uri": "s3://b/a.mp3", "asset_id": "a-flat"})
    assert out.data["asset_id"] == "a-flat"

    out2, _ = _run({}, {"uri": "s3://b/a.mp3", "detail": {"asset_id": "a-detail"}})
    assert out2.data["asset_id"] == "a-detail"


def test_config_asset_id_wins_over_the_payload():
    out, _ = _run({"assetId": "a-cfg"}, PRESIGN_OUTPUT)
    assert out.data["asset_id"] == "a-cfg"


def test_missing_s3_uri_raises_and_names_the_presign_pairing():
    with pytest.raises(ValueError, match="no audio S3 URI available"):
        _run({}, {})


def test_only_the_presigned_url_upstream_is_not_enough():
    """Batch transcription reads S3 directly, so the presign node's ``url`` is not
    a usable input — only its ``uri`` is. The error names both facts."""
    with pytest.raises(ValueError, match="no audio S3 URI available"):
        _run({}, {"url": PRESIGN_OUTPUT["url"], "asset_id": "a-1"})
    with pytest.raises(ValueError, match="presigned https URL cannot be used"):
        _run({}, {"url": PRESIGN_OUTPUT["url"], "asset_id": "a-1"})


def test_a_configured_https_url_is_rejected_not_submitted():
    """Sending it would be accepted by the API and fail inside the provider
    minutes later, with the cause several steps away."""
    with pytest.raises(ValueError, match="must be an s3:// URI"):
        _run({"audioS3Uri": PRESIGN_OUTPUT["url"]}, {})


def test_unresolved_variable_in_the_uri_raises():
    """A literal '{{...}}' would be submitted as a URI and come back as an opaque
    provider rejection far from the real cause."""
    with pytest.raises(ValueError, match="unresolved variable"):
        _run({"audioS3Uri": "{{nodes.presign.output.uri}}"}, {})


# ---------------------------------------------------------------------------
# Model, language, translation
# ---------------------------------------------------------------------------


def test_model_override_wins_over_the_picker():
    _, models = _run(
        {"model": "aws-transcribe/batch", "modelOverride": "default-transcribe-async"},
        PRESIGN_OUTPUT,
    )
    assert models.calls[0]["model"] == "default-transcribe-async"


def test_blank_model_falls_back_to_the_default():
    _, models = _run({"model": ""}, PRESIGN_OUTPUT)
    assert models.calls[0]["model"] == h.DEFAULT_MODEL


def test_provenance_records_the_model_that_actually_ran_not_the_alias():
    """An alias can be re-pointed; the handle must say which model was invoked."""
    out, _ = _run({"modelOverride": "default-transcribe-async"}, PRESIGN_OUTPUT)
    assert out.data["model_id"] == "aws-transcribe/batch"


def test_provenance_falls_back_to_the_configured_reference():
    models = _FakeModels({"jobId": JOB_ID, "status": "processing", "provider": {}})
    out, _ = _run({"model": "aws-transcribe/batch"}, PRESIGN_OUTPUT, models=models)
    assert out.data["model_id"] == "aws-transcribe/batch"


def test_language_defaults_to_an_explicit_code_never_auto_detect():
    """Load-bearing: with automatic identification Amazon Transcribe emits
    'Language Identification State Change' instead of the job-state-change event
    the completion rule matches, so the transcript would succeed while the
    execution sat parked until its timeout."""
    _, models = _run({}, PRESIGN_OUTPUT)
    assert models.calls[0]["language"] == "en-US"
    assert h.DEFAULT_LANGUAGE == "en-US"


def test_a_blank_configured_language_still_resolves_to_the_default():
    _, models = _run({"language": ""}, PRESIGN_OUTPUT)
    assert models.calls[0]["language"] == "en-US"


def test_configured_language_is_forwarded():
    _, models = _run({"language": "fr-CA"}, PRESIGN_OUTPUT)
    assert models.calls[0]["language"] == "fr-CA"


def test_translate_flag_is_forwarded_for_the_service_to_accept_or_reject():
    _, models = _run({"translate": True}, PRESIGN_OUTPUT)
    assert models.calls[0]["translate"] is True


# ---------------------------------------------------------------------------
# Wiring errors
# ---------------------------------------------------------------------------


def test_missing_models_client_raises():
    ctx = NodeContext(
        pipeline_id="p-1",
        execution_id="e-1",
        correlation_id="c-1",
        tenant_id="t-1",
        node_id="transcribe-submit",
        instance_id="n-1",
        version="1.0.0",
        config={},
        models=None,
        logger=logging.getLogger("test"),
    )
    with pytest.raises(RuntimeError, match="ctx.models is not configured"):
        h.handler.__wrapped__(ctx, NodeInput(data=PRESIGN_OUTPUT))


def test_submission_errors_propagate_for_the_retry_policy():
    """A 503 from the Models Service must reach the node's retry policy, not be
    swallowed into a handle that waits on a job which was never created."""
    models = _FakeModels(error=RuntimeError("Models Service returned status 503"))
    with pytest.raises(RuntimeError, match="503"):
        _run({}, PRESIGN_OUTPUT, models=models)


# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------


def test_journal_records_the_submission():
    log = _CapturingLogger()
    _run({}, PRESIGN_OUTPUT, logger=log)

    events = [e for _, e in log.records if e.get("journal_event") == h.JOURNAL_SUBMITTED]
    assert len(events) == 1
    assert events[0]["job_id"] == JOB_ID
    assert events[0]["asset_id"] == "a-1"
    assert events[0]["tenant_id"] == "t-1"


def test_the_presigned_url_is_never_logged():
    """The presigned URL is a bearer credential; the upstream node keeps it out of
    its own logs and this node must not undo that. It is present in the input
    payload even though this node does not use it."""
    log = _CapturingLogger()
    _run({}, PRESIGN_OUTPUT, logger=log)

    for msg, extra in log.records:
        assert "X-Amz-Signature" not in msg
        for value in extra.values():
            assert "X-Amz-Signature" not in str(value)


# ---------------------------------------------------------------------------
# Packaging invariants
# ---------------------------------------------------------------------------


def _handler_source() -> str:
    with open(_HANDLER_PATH, encoding="utf-8") as fh:
        return fh.read()


def test_handler_holds_no_provider_sdk_or_credentials():
    """Provider access goes through ctx.models so no key or AWS client is in
    reach of a pipeline node."""
    source = _handler_source()
    for forbidden in (
        "boto3",
        "start_transcription_job",
        "StartTranscriptionJob",
        "api_key",
        "apiKey",
        "requests.post",
    ):
        assert forbidden not in source, f"handler must not reference {forbidden!r}"


def test_handler_is_a_pure_producer():
    """Every metadata mutation is one of the two dedicated metadata nodes,
    visible in the DAG."""
    source = _handler_source()
    assert "MetadataWriteClient" not in source
    assert "metadata_write" not in source
    assert "ctx.events" not in source
    assert "ctx.http" not in source
    assert "/v1/assets" not in source


def test_handler_never_waits():
    """The pause belongs to the task token, not to this Lambda.

    Checks the CODE, not the prose — the docstring discusses waiting in words.
    """
    import ast

    tree = ast.parse(_handler_source())
    calls = {ast.unparse(node.func) for node in ast.walk(tree) if isinstance(node, ast.Call)}
    for forbidden in ("time.sleep", "asyncio.sleep", "sleep"):
        assert forbidden not in calls, f"handler must not call {forbidden!r}"
    assert not any(isinstance(node, ast.While) for node in ast.walk(tree)), (
        "handler must not contain a loop that could wait on the provider"
    )
    assert "get_job" not in _handler_source(), (
        "reading the job here would find it unfinished — that is the reader node's job"
    )


# ---------------------------------------------------------------------------
# 1.1.0 — speaker labels
# ---------------------------------------------------------------------------


def test_diarization_is_off_by_default():
    _, models = _run({}, PRESIGN_OUTPUT)
    assert models.calls[0]["diarize"] is False
    assert models.calls[0]["max_speakers"] is None


def test_diarization_and_the_speaker_bound_are_forwarded():
    _, models = _run({"diarize": True, "maxSpeakers": "6"}, PRESIGN_OUTPUT)
    assert models.calls[0]["diarize"] is True
    assert models.calls[0]["max_speakers"] == 6


@pytest.mark.parametrize("bound", ["0", "99", "many"])
def test_a_nonsensical_bound_is_dropped_not_fatal(bound):
    _, models = _run({"diarize": True, "maxSpeakers": bound}, PRESIGN_OUTPUT)
    assert models.calls[0]["max_speakers"] is None


def test_the_bound_is_ignored_without_diarization():
    _, models = _run({"maxSpeakers": "4"}, PRESIGN_OUTPUT)
    assert models.calls[0]["max_speakers"] is None
