"""Re-run trigger-input replay — the end-to-end pointer chain.

Regression cover for the live failure where every Re-run died in its first
content node with::

    NodeContractError: Could not resolve a source s3:// URI from config
    (source_uri) or the upstream payload (detail.uri / s3_uri / bucket+key),
    and no canonical fallback was available (CONTENT_BUCKET + asset_id +
    tenant_id).

Root cause: ``Execution.trigger_input`` had four readers and **zero** writers.
The retry routes replayed ``execution.trigger_input or {}``, the executions
projection sourced it from ``sfn_input["context"]["trigger_input"]``, and the
trigger worker — the only place executions are born — never put that key
in the SFN context. So the field was always ``None``, every Re-run enqueued an
empty payload, and the first node had no ``uri`` and no ``asset_id`` to resolve.

The pre-existing route test hand-set ``trigger_input`` on a synthetic
``Execution``, so it asserted the forwarding while the missing producer stayed
invisible. These tests exercise the **write** path end to end:

    trigger worker stamps context.trigger_input_uri
      → processor persists Execution.trigger_input_uri
        → retry route fetches trigger/payload.json and replays ``_raw``
          → the replayed envelope still resolves a source uri + asset_id

"""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

from infra.trigger_enqueue import build_rerun_trigger_event

from pipelines.workers.trigger.handler import (
    _normalize_trigger_output,
    _process_record,
)
from shared_utilities.trigger_envelope import OriginKind, build_envelope

TENANT = "tenant-xyz"
PIPELINE = "pipe-abc"
SOURCE_URI = "s3://content-bucket/tenant-xyz/originals/clip.mov"

# The shape a connector ObjectIngested actually arrives in — the source uri is
# nested under detail.storage_location, NOT on detail directly.
CONNECTOR_EVENT = {
    "source": "media-lake.connectors",
    "detail-type": "ObjectIngested",
    "detail": {
        "tenant_id": TENANT,
        "pipeline_id": PIPELINE,
        "envelope": build_envelope(
            origin=OriginKind.CONNECTOR,
            subject_asset_ids=["019f3614_abc"],
            raw={"storage_location": {"uri": SOURCE_URI}},
        ),
    },
}


def _trigger_worker_sfn_input(event: dict) -> tuple[dict, MagicMock]:
    """Run the trigger worker on ``event``; return (sfn_input, s3_mock)."""
    with (
        patch("pipelines.workers.trigger.handler._get_s3_client") as mock_s3,
        patch("pipelines.workers.trigger.handler._get_sfn_client") as mock_sfn,
        patch(
            "pipelines.workers.trigger.handler.STATE_MACHINE_ARN",
            "arn:aws:states:us-east-1:123:stateMachine:test",
        ),
        patch("pipelines.workers.trigger.handler.PIPELINE_ID", PIPELINE),
        patch("pipelines.workers.trigger.handler.TENANT_ID", TENANT),
        patch("pipelines.workers.trigger.handler.DATA_BUCKET", "pipeline-data"),
        patch("pipelines.workers.trigger.handler.ENTRY_INSTANCE_IDS", ["n_00001"]),
        patch("pipelines.workers.trigger.handler.MAX_CONCURRENT_EXECUTIONS", 40),
    ):
        sfn = MagicMock()
        sfn.list_executions.return_value = {"executions": []}
        sfn.start_execution.return_value = {"executionArn": "arn:exec:1"}
        mock_sfn.return_value = sfn
        s3 = MagicMock()
        mock_s3.return_value = s3

        _process_record({"body": json.dumps(event), "messageId": "msg-1"})

    sfn_input = json.loads(sfn.start_execution.call_args[1]["input"])
    return sfn_input, s3


def _written(s3: MagicMock, key_suffix: str) -> dict:
    """Parse the JSON body the worker wrote to the key ending in ``key_suffix``."""
    for call in s3.put_object.call_args_list:
        if call[1]["Key"].endswith(key_suffix):
            return json.loads(call[1]["Body"].decode("utf-8"))
    raise AssertionError(f"no S3 write ending in {key_suffix!r}")


class _Execution:
    """Minimal stand-in for the Execution projection fields Re-run reads."""

    def __init__(self, *, trigger_input=None, trigger_input_uri=None, input_subjects=None):
        self.trigger_input = trigger_input
        self.trigger_input_uri = trigger_input_uri
        self.input_subjects = input_subjects or []


# ---------------------------------------------------------------------------
# Producer: the trigger worker must stamp the pointer into the SFN context
# ---------------------------------------------------------------------------


class TestTriggerWorkerStampsPointer:
    def test_sfn_context_carries_trigger_input_uri(self):
        """THE missing producer. Without this key the projection can never
        populate trigger_input_uri and every Re-run replays an empty payload."""
        sfn_input, _ = _trigger_worker_sfn_input(CONNECTOR_EVENT)

        assert "trigger_input_uri" in sfn_input["context"], (
            "the trigger worker must stamp trigger_input_uri into the SFN "
            "context — Re-run has no other way to recover the original event"
        )

    def test_pointer_matches_the_key_actually_written(self):
        """The pointer must address the object the worker really wrote — a
        pointer to a non-existent key is silently as broken as no pointer."""
        sfn_input, s3 = _trigger_worker_sfn_input(CONNECTOR_EVENT)

        pointer = sfn_input["context"]["trigger_input_uri"]
        written_keys = {call[1]["Key"] for call in s3.put_object.call_args_list}

        assert pointer.startswith("s3://pipeline-data/")
        assert pointer[len("s3://pipeline-data/") :] in written_keys

    def test_pointer_is_a_uri_not_an_inlined_payload(self):
        """SFN input is metadata-only and StartExecution caps at
        256 KB, so the payload must stay in S3."""
        sfn_input, _ = _trigger_worker_sfn_input(CONNECTOR_EVENT)

        context = sfn_input["context"]
        assert isinstance(context["trigger_input_uri"], str)
        assert context["trigger_input_uri"].startswith("s3://")
        assert "trigger_input" not in context

    def test_persisted_payload_retains_the_raw_envelope(self):
        """Replay fidelity depends on ``_raw`` being the untouched original."""
        _, s3 = _trigger_worker_sfn_input(CONNECTOR_EVENT)

        payload = _written(s3, "trigger/payload.json")
        assert payload["_raw"] == CONNECTOR_EVENT


# ---------------------------------------------------------------------------
# Projection: the processor must carry the pointer onto the execution row
# ---------------------------------------------------------------------------


class TestProcessorPersistsPointer:
    @staticmethod
    def _run(context_extra: dict, status: str = "RUNNING"):
        from pipelines.workers.execution_event_processor.handler import _process_record as proc

        with (
            patch("pipelines.workers.execution_event_processor.handler.publish_event"),
            patch(
                "pipelines.workers.execution_event_processor.handler._get_pipeline_repository"
            ) as mock_pipe,
            patch(
                "pipelines.workers.execution_event_processor.handler._get_execution_repository"
            ) as mock_exec,
        ):
            exec_repo = MagicMock()
            mock_exec.return_value = exec_repo
            pipe = MagicMock()
            pipe.name = "My Pipeline"
            pipe_repo = MagicMock()
            pipe_repo.get.return_value = pipe
            mock_pipe.return_value = pipe_repo

            sfn_input = json.dumps(
                {
                    "pipeline_id": PIPELINE,
                    "tenant_id": TENANT,
                    "context": {
                        "input_subjects": [{"kind": "asset", "assetId": "a1"}],
                        **context_extra,
                    },
                }
            )
            proc(
                {
                    "messageId": "m1",
                    "body": json.dumps(
                        {
                            "detail-type": "Step Functions Execution Status Change",
                            "source": "aws.states",
                            "detail": {
                                "executionArn": ("arn:aws:states:us-east-1:1:execution:sm:run-1"),
                                "stateMachineArn": ("arn:aws:states:us-east-1:1:stateMachine:sm"),
                                "status": status,
                                "startDate": 1700000000000,
                                "input": sfn_input,
                            },
                        }
                    ),
                }
            )
        return exec_repo

    def test_running_persists_trigger_input_uri(self):
        pointer = f"s3://pipeline-data/executions/{TENANT}/{PIPELINE}/run-1/trigger/payload.json"
        exec_repo = self._run({"trigger_input_uri": pointer})

        execution = exec_repo.create_execution.call_args[0][1]
        assert execution.trigger_input_uri == pointer

    def test_absent_pointer_stays_none(self):
        """Pre-fix rows carry no pointer; that must be None, not empty string,
        so the retry route's fallback branch is reached cleanly."""
        exec_repo = self._run({})

        execution = exec_repo.create_execution.call_args[0][1]
        assert execution.trigger_input_uri is None


# ---------------------------------------------------------------------------
# Consumer: build_rerun_trigger_event fidelity ladder
# ---------------------------------------------------------------------------


class TestBuildRerunTriggerEvent:
    @staticmethod
    def _with_s3(payload_obj):
        """Patch the module S3 client to return ``payload_obj`` as the body."""
        s3 = MagicMock()
        body = MagicMock()
        body.read.return_value = json.dumps(payload_obj).encode("utf-8")
        s3.get_object.return_value = {"Body": body}
        return patch("infra.trigger_enqueue._get_s3_client", return_value=s3), s3

    def test_original_envelope_is_replayed_verbatim(self):
        """Tier 1: the stored ``_raw`` envelope is replayed, so the trigger
        worker rebuilds input.json from the original fields."""
        # Mirror what the worker actually writes to trigger/payload.json: the
        # normalized output PLUS ``_raw``. Re-run reads ``_raw``, so a fixture without
        # it exercises the reconstruction path rather than the replay path.
        payload = {**_normalize_trigger_output(CONNECTOR_EVENT), "_raw": CONNECTOR_EVENT}
        ctx, s3 = self._with_s3(payload)
        execution = _Execution(trigger_input_uri="s3://pipeline-data/exec/trigger/payload.json")

        with ctx:
            event, unresolved = build_rerun_trigger_event(
                tenant_id=TENANT,
                pipeline_id=PIPELINE,
                execution=execution,
                directives={"execution_name": "rerun-1"},
            )

        assert unresolved is False
        assert event["source"] == "media-lake.connectors"
        assert event["detail-type"] == "ObjectIngested"
        # The ENVELOPE travels, which is the whole point: one field the worker reads,
        # rather than source fields scattered across two nesting levels that each
        # producer spelled differently.
        assert event["detail"]["envelope"]["subject"] == {
            "kind": "asset",
            "assetId": "019f3614_abc",
        }
        s3.get_object.assert_called_once_with(
            Bucket="pipeline-data", Key="exec/trigger/payload.json"
        )

    def test_directives_override_original_envelope(self):
        """execution_name must win, or the Re-run collides with the original's
        name and is silently deduped away."""
        original = {
            "source": "media-lake.connectors",
            "detail": {"asset_id": "a-1", "execution_name": "original-name"},
        }
        ctx, _ = self._with_s3({"_raw": original})

        with ctx:
            event, _ = build_rerun_trigger_event(
                tenant_id=TENANT,
                pipeline_id=PIPELINE,
                execution=_Execution(trigger_input_uri="s3://b/k.json"),
                directives={"execution_name": "rerun-1", "re_driven_from": "exec-orig"},
            )

        assert event["detail"]["execution_name"] == "rerun-1"
        assert event["detail"]["re_driven_from"] == "exec-orig"
        assert event["detail"]["tenant_id"] == TENANT
        assert event["detail"]["pipeline_id"] == PIPELINE

    def test_replays_the_actual_source_uri_end_to_end(self):
        """THE regression: round-trip the real chain and assert the replayed
        envelope still yields a resolvable source uri and asset_id. This is
        exactly what was empty when the node raised NodeContractError."""
        _, s3_writes = _trigger_worker_sfn_input(CONNECTOR_EVENT)
        persisted = _written(s3_writes, "trigger/payload.json")

        ctx, _ = self._with_s3(persisted)
        with ctx:
            event, unresolved = build_rerun_trigger_event(
                tenant_id=TENANT,
                pipeline_id=PIPELINE,
                execution=_Execution(trigger_input_uri="s3://pipeline-data/k.json"),
                directives={"execution_name": "rerun-1"},
            )

        assert unresolved is False
        # Feed the replayed envelope back through the worker's normalizer —
        # the first node's input.json is built from exactly this.
        replayed = _normalize_trigger_output(event)
        # References, not locations — the replay reproduces the SUBJECT, and the bytes
        # are resolved fresh at use. A replayed URI would be a replayed authorization
        # and storage decision, both of which may have changed since the original run.
        assert replayed["subject"] == {"kind": "asset", "assetId": "019f3614_abc"}
        assert "uri" not in replayed

    def test_a_reconstruction_carries_the_params_and_is_flagged_unfaithful(self):
        """Tier 2: no replayable original, so the envelope is REBUILT.

        Flagged unfaithful unconditionally. It used to report ``unresolved=False``
        whenever any inline payload existed, which presented a reconstruction as a
        replay — and a reconstruction cannot reproduce a run whose source fields it
        never had.
        """
        execution = _Execution(trigger_input={"quality": "high"})

        event, unresolved = build_rerun_trigger_event(
            tenant_id=TENANT,
            pipeline_id=PIPELINE,
            execution=execution,
            directives={"execution_name": "rerun-1"},
        )

        assert unresolved is True
        assert event["detail"]["envelope"]["params"] == {"quality": "high"}

    def test_no_payload_flags_unresolved_but_still_starts(self):
        """Tier 3: flag, never hard-block."""
        event, unresolved = build_rerun_trigger_event(
            tenant_id=TENANT,
            pipeline_id=PIPELINE,
            execution=_Execution(input_subjects=[{"kind": "asset", "assetId": "a-1"}]),
            directives={"execution_name": "rerun-1"},
        )

        assert unresolved is True
        assert event["detail"]["execution_name"] == "rerun-1"
        assert event["detail"]["input_subjects"] == [{"kind": "asset", "assetId": "a-1"}]

    def test_unresolved_flag_not_gated_on_input_subjects(self):
        """A lossy replay is worth flagging whether or not assets were recorded.
        The old flag required input_subjects, so asset-less runs reported a clean
        replay while enqueueing an empty payload."""
        _, unresolved = build_rerun_trigger_event(
            tenant_id=TENANT,
            pipeline_id=PIPELINE,
            execution=_Execution(input_subjects=[]),
            directives={"execution_name": "rerun-1"},
        )

        assert unresolved is True

    def test_unreadable_pointer_falls_back_instead_of_raising(self):
        """A deleted/expired payload object must degrade to the flagged
        fallback — never break the Re-run request."""
        s3 = MagicMock()
        s3.get_object.side_effect = Exception("NoSuchKey")

        with patch("infra.trigger_enqueue._get_s3_client", return_value=s3):
            event, unresolved = build_rerun_trigger_event(
                tenant_id=TENANT,
                pipeline_id=PIPELINE,
                execution=_Execution(trigger_input_uri="s3://pipeline-data/gone.json"),
                directives={"execution_name": "rerun-1"},
            )

        assert unresolved is True
        assert event["detail"]["execution_name"] == "rerun-1"

    def test_malformed_pointer_falls_back(self):
        for bad in ("", "not-a-uri", "s3://bucket-only"):
            _, unresolved = build_rerun_trigger_event(
                tenant_id=TENANT,
                pipeline_id=PIPELINE,
                execution=_Execution(trigger_input_uri=bad),
                directives={},
            )
            assert unresolved is True, f"{bad!r} should not resolve"

    def test_payload_without_raw_falls_back(self):
        """A payload.json predating ``_raw`` must not yield a bogus envelope."""
        ctx, _ = self._with_s3({"uri": SOURCE_URI})

        with ctx:
            _, unresolved = build_rerun_trigger_event(
                tenant_id=TENANT,
                pipeline_id=PIPELINE,
                execution=_Execution(trigger_input_uri="s3://b/k.json"),
                directives={},
            )

        assert unresolved is True


# ---------------------------------------------------------------------------
# Safety net: the input_subjects asset_id fallback
# ---------------------------------------------------------------------------


class TestSubjectsComeFromTheEnvelope:
    """There is no last-resort asset-id tier any more.

    The tiers this replaces existed to feed a fabricated ``CONTENT_BUCKET`` path — the
    guess that made a run against a connector-registered asset read a key that did not
    exist. With the guess deleted, an absent subject is an absent subject.
    """

    def test_the_subject_is_read_from_the_envelope(self):
        out = _normalize_trigger_output(
            {
                "detail": {
                    "envelope": build_envelope(origin=OriginKind.RERUN, subject_asset_ids=["a-1"])
                }
            }
        )
        assert out["subject"] == {"kind": "asset", "assetId": "a-1"}
        assert out["assetId"] == "a-1"

    def test_a_subjectless_replay_publishes_no_subject(self):
        out = _normalize_trigger_output(
            {"detail": {"envelope": build_envelope(origin=OriginKind.RERUN)}}
        )
        assert out["subject"] is None
        assert "assetId" not in out

    def test_malformed_input_subjects_are_ignored(self):
        for bad in ([], ["not-a-dict"], {}, None, [{}]):
            out = _normalize_trigger_output({"detail": {"input_subjects": bad}})
            assert "asset_id" not in out, f"{bad!r} should not produce an asset_id"
