"""Lineage-event emission tests.

Validates that the decorator emits ``NodeRunStarted`` / ``NodeRunCompleted``
on every invocation (success and failure), that ``node_run_id`` is minted
per invocation and consistent across the Started/Completed pair, that the
pipeline identity carries exactly one of ``pipelineVersion`` / ``draftId``,
and — when the contract library is present — that every emitted envelope
validates against ``contracts/events/*.schema.json`` (the middleware's CI
conformance path).
"""

from __future__ import annotations

import contextlib
import json
import uuid
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from medialake_node_core.events import (
    EventPublisher,
    NodeRunCompleted,
    NodeRunStarted,
    build_pipeline_identity,
)
from node_middleware import (
    NodeContext,
    NodeExecutionError,
    NodeInput,
    NodeOutput,
    NodePermanentError,
    node_handler,
)

from .conftest import (
    CONTENT_BUCKET,
    EXECUTION_ID,
    INSTANCE_ID,
    PIPELINE_ID,
    STEP_NAME,
    TENANT_ID,
    seed_input,
)

_CONTRACTS_EVENTS_DIR = Path(__file__).resolve().parents[2].parent / "contracts" / "events"


# ---------------------------------------------------------------------------
# Event capture helper
# ---------------------------------------------------------------------------


def _read_s3_json(s3_client: Any, uri: str) -> Any:
    """Read an ``s3://`` URI back as JSON (test helper)."""
    _, _, rest = uri.partition("s3://")
    bucket, _, key = rest.partition("/")
    body = s3_client.get_object(Bucket=bucket, Key=key)["Body"].read()
    return json.loads(body)


class _Recorder:
    """Captures the lineage events the decorator publishes."""

    def __init__(self) -> None:
        self.events: list[NodeRunStarted | NodeRunCompleted] = []

    def __call__(self, ctx: Any, event: NodeRunStarted | NodeRunCompleted) -> None:
        self.events.append(event)

    @property
    def started(self) -> list[NodeRunStarted]:
        return [e for e in self.events if isinstance(e, NodeRunStarted)]

    @property
    def completed(self) -> list[NodeRunCompleted]:
        return [e for e in self.events if isinstance(e, NodeRunCompleted)]


@pytest.fixture()
def recorder():
    rec = _Recorder()
    with patch("node_middleware.decorator._publish_lineage_event", side_effect=rec):
        yield rec


# ---------------------------------------------------------------------------
# Schema conformance helper — jsonschema optional
# ---------------------------------------------------------------------------


def _make_validator(schema_file: str):
    jsonschema = pytest.importorskip("jsonschema")
    try:
        from referencing import Registry, Resource
    except ImportError:  # pragma: no cover
        pytest.skip("referencing not installed")

    schema = json.loads((_CONTRACTS_EVENTS_DIR / schema_file).read_text())
    resources = [(schema["$id"], Resource.from_contents(schema))]
    # Every shared-definitions file (common, provenance, ...), under its $id and
    # its bare relative name so plain relative $refs resolve too.
    for defs_path in sorted(_CONTRACTS_EVENTS_DIR.glob("*.defs.schema.json")):
        defs = json.loads(defs_path.read_text())
        resources.append((defs["$id"], Resource.from_contents(defs)))
        resources.append((defs_path.name, Resource.from_contents(defs)))
    registry = Registry().with_resources(resources)
    return jsonschema.Draft202012Validator(schema, registry=registry)


def _assert_schema_valid(event: NodeRunStarted | NodeRunCompleted) -> None:
    if not _CONTRACTS_EVENTS_DIR.exists():
        pytest.skip("contracts/events not present")
    schema_file = (
        "node-run-started.schema.json"
        if isinstance(event, NodeRunStarted)
        else "node-run-completed.schema.json"
    )
    validator = _make_validator(schema_file)
    errors = list(validator.iter_errors(event.to_envelope()))
    assert not errors, [e.message for e in errors]


# ---------------------------------------------------------------------------
# Emission on success
# ---------------------------------------------------------------------------


class TestEmissionOnSuccess:
    def test_started_and_completed_emitted(
        self,
        s3_client: Any,
        base_event: dict[str, Any],
        lambda_context,
        recorder: _Recorder,
    ) -> None:
        seed_input(s3_client)

        @node_handler
        def execute(ctx: NodeContext, inputs: NodeInput) -> dict[str, Any]:
            return {"ok": True}

        result = execute(base_event, lambda_context)
        assert result["status"] == "completed"

        assert len(recorder.started) == 1
        assert len(recorder.completed) == 1
        assert recorder.completed[0].status == "succeeded"

    def test_node_run_id_minted_and_consistent(
        self,
        s3_client: Any,
        base_event: dict[str, Any],
        lambda_context,
        recorder: _Recorder,
    ) -> None:
        """node_run_id is a fresh UUID (not the execution id) shared by the pair."""
        seed_input(s3_client)
        captured: dict[str, Any] = {}

        @node_handler
        def execute(ctx: NodeContext, inputs: NodeInput) -> dict[str, Any]:
            captured["node_run_id"] = ctx.node_run_id
            return {}

        execute(base_event, lambda_context)

        started, completed = recorder.started[0], recorder.completed[0]
        assert started.node_run_id == completed.node_run_id == captured["node_run_id"]
        # It's a real UUID and NOT the execution id.
        uuid.UUID(started.node_run_id)
        assert started.node_run_id != EXECUTION_ID
        assert started.pipeline_run_id == EXECUTION_ID

    def test_node_run_id_unique_per_invocation(
        self,
        s3_client: Any,
        base_event: dict[str, Any],
        lambda_context,
        recorder: _Recorder,
    ) -> None:
        seed_input(s3_client)

        @node_handler
        def execute(ctx: NodeContext, inputs: NodeInput) -> dict[str, Any]:
            return {}

        execute(base_event, lambda_context)
        execute(base_event, lambda_context)

        ids = {e.node_run_id for e in recorder.started}
        assert len(ids) == 2

    def test_events_are_self_contained(
        self,
        s3_client: Any,
        base_event: dict[str, Any],
        lambda_context,
        recorder: _Recorder,
    ) -> None:
        """Events carry the full identity, no external lookups needed."""
        seed_input(s3_client)

        @node_handler
        def execute(ctx: NodeContext, inputs: NodeInput) -> dict[str, Any]:
            return {}

        execute(base_event, lambda_context)

        for event in (recorder.started[0], recorder.completed[0]):
            detail = event.to_detail()
            assert detail["tenant_id"] == TENANT_ID
            assert detail["node_instance_id"] == INSTANCE_ID
            assert detail["pipeline_run_id"] == EXECUTION_ID
            assert detail["node_id"] == "send-email"
            assert detail["node_version"] == "1.0.0"
            assert detail["pipeline"]["pipelineId"] == PIPELINE_ID
            assert detail["pipeline"]["manifestDigest"].startswith("sha256:")
            assert detail["correlation_id"]

    def test_emitted_events_validate_against_contract_schemas(
        self,
        s3_client: Any,
        base_event: dict[str, Any],
        lambda_context,
        recorder: _Recorder,
    ) -> None:
        """Emissions conform to contracts/events golden schemas."""
        seed_input(s3_client)

        @node_handler
        def execute(ctx: NodeContext, inputs: NodeInput) -> dict[str, Any]:
            return {"ok": True}

        execute(base_event, lambda_context)

        _assert_schema_valid(recorder.started[0])
        _assert_schema_valid(recorder.completed[0])


# ---------------------------------------------------------------------------
# Step identity — the step-row join key (step_name) and its ATTEMPT#
# discriminator (attempt == redrive epoch, NOT the in-state retry counter)
# ---------------------------------------------------------------------------


class TestStepIdentity:
    """Every NodeRun event must name its own SFN step and redrive epoch.

    Without ``step_name`` the step-I/O ingest consumer can only write the
    node-run pointer row, so the step row never receives its
    ``node_instance_id`` / log-group coordinates and per-step log queries
    silently return an empty result. And if ``attempt`` tracked the in-state
    retry counter instead of the redrive epoch, the I/O writer would target a
    different ``ATTEMPT#`` row than the lifecycle writer and every step row
    would be half-populated.
    """

    def test_step_name_rides_both_events(
        self,
        s3_client: Any,
        base_event: dict[str, Any],
        lambda_context,
        recorder: _Recorder,
    ) -> None:
        seed_input(s3_client)

        @node_handler
        def execute(ctx: NodeContext, inputs: NodeInput) -> dict[str, Any]:
            return {}

        execute(base_event, lambda_context)

        assert recorder.started[0].step_name == STEP_NAME
        assert recorder.completed[0].step_name == STEP_NAME
        # And the handler can see it on the context.
        assert recorder.started[0].step_name != INSTANCE_ID

    def test_attempt_is_the_redrive_epoch(
        self,
        s3_client: Any,
        base_event: dict[str, Any],
        lambda_context,
        recorder: _Recorder,
    ) -> None:
        seed_input(s3_client)
        base_event["context"]["redrive_epoch"] = 2

        @node_handler
        def execute(ctx: NodeContext, inputs: NodeInput) -> dict[str, Any]:
            return {}

        execute(base_event, lambda_context)

        assert recorder.started[0].attempt == 2
        assert recorder.completed[0].attempt == 2

    def test_in_state_retry_does_not_move_attempt(
        self,
        s3_client: Any,
        base_event: dict[str, Any],
        lambda_context,
        recorder: _Recorder,
    ) -> None:
        """An SFN Retry must not shift the step row this run writes to."""
        seed_input(s3_client)
        base_event["context"]["retry_attempt"] = 3

        @node_handler
        def execute(ctx: NodeContext, inputs: NodeInput) -> dict[str, Any]:
            return {}

        execute(base_event, lambda_context)

        assert recorder.started[0].attempt == 0
        assert recorder.started[0].retry_count == 3
        assert recorder.completed[0].retry_count == 3

    def test_step_identity_events_validate_against_schemas(
        self,
        s3_client: Any,
        base_event: dict[str, Any],
        lambda_context,
        recorder: _Recorder,
    ) -> None:
        """attempt=0 + retry_count must still satisfy the wire contract."""
        seed_input(s3_client)
        base_event["context"]["retry_attempt"] = 1

        @node_handler
        def execute(ctx: NodeContext, inputs: NodeInput) -> dict[str, Any]:
            return {}

        execute(base_event, lambda_context)

        _assert_schema_valid(recorder.started[0])
        _assert_schema_valid(recorder.completed[0])


# ---------------------------------------------------------------------------
# Observability coordinates — the step row must be self-describing
# ---------------------------------------------------------------------------


class TestObservabilityCoordinates:
    """The run reports WHERE its logs and documents live.

    Reverse-engineering a node's log group from the pipeline deploy manifest
    only ever worked for Lambda-backed nodes, and required a step row that had
    already been joined to a node instance id. Reporting the coordinates on the
    events instead makes the step row self-describing and works for container
    and external-SFN steps too.
    """

    def test_log_location_rides_both_events(
        self,
        s3_client: Any,
        base_event: dict[str, Any],
        lambda_context,
        recorder: _Recorder,
    ) -> None:
        seed_input(s3_client)

        @node_handler
        def execute(ctx: NodeContext, inputs: NodeInput) -> dict[str, Any]:
            return {}

        execute(base_event, lambda_context)

        for event in (recorder.started[0], recorder.completed[0]):
            assert event.log_group == lambda_context.log_group_name
            assert event.log_stream == lambda_context.log_stream_name
            assert event.lambda_request_id == lambda_context.aws_request_id

    def test_log_group_prefers_reserved_env_var(
        self,
        s3_client: Any,
        base_event: dict[str, Any],
        lambda_context,
        recorder: _Recorder,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The runtime env var wins — it is also settable by non-Lambda runtimes."""
        seed_input(s3_client)
        monkeypatch.setenv("AWS_LAMBDA_LOG_GROUP_NAME", "/aws/lambda/from-env")

        @node_handler
        def execute(ctx: NodeContext, inputs: NodeInput) -> dict[str, Any]:
            return {}

        execute(base_event, lambda_context)
        assert recorder.started[0].log_group == "/aws/lambda/from-env"

    def test_missing_log_location_is_empty_not_an_error(
        self,
        s3_client: Any,
        base_event: dict[str, Any],
        recorder: _Recorder,
    ) -> None:
        """A runtime with no log coordinates must still run and emit events."""
        seed_input(s3_client)

        class _Bare:
            def get_remaining_time_in_millis(self) -> int:
                return 600_000

        @node_handler
        def execute(ctx: NodeContext, inputs: NodeInput) -> dict[str, Any]:
            return {}

        result = execute(base_event, _Bare())
        assert result["status"] == "completed"
        assert recorder.started[0].log_group is None

    def test_completed_reports_written_document_uris(
        self,
        s3_client: Any,
        base_event: dict[str, Any],
        lambda_context,
        recorder: _Recorder,
    ) -> None:
        """Only roles actually written are reported (entry node → input too)."""
        seed_input(s3_client)

        @node_handler
        def execute(ctx: NodeContext, inputs: NodeInput) -> dict[str, Any]:
            return {"ok": True}

        execute(base_event, lambda_context)

        documents = recorder.completed[0].document_uris or {}
        assert documents["output"].endswith(f"nodes/{INSTANCE_ID}/output.json")
        assert documents["metadata"].endswith(f"nodes/{INSTANCE_ID}/metadata.json")
        # This fixture seeds an entry-node input.json, so the role is present.
        assert documents["input"].endswith(f"nodes/{INSTANCE_ID}/input.json")

    def test_downstream_node_reports_no_input_document(
        self,
        s3_client: Any,
        base_event: dict[str, Any],
        lambda_context,
        recorder: _Recorder,
    ) -> None:
        """A node with no own input.json must NOT claim an input document.

        Downstream nodes assemble their input from upstream output.json
        documents, so reporting an input role for them would make the reader
        offer an Input view that resolves to nothing.
        """

        @node_handler
        def execute(ctx: NodeContext, inputs: NodeInput) -> dict[str, Any]:
            return {}

        # No seed_input() — nothing at this node's own input.json key.
        execute(base_event, lambda_context)

        documents = recorder.completed[0].document_uris or {}
        assert "input" not in documents
        assert "output" in documents

    def test_byte_artifacts_are_typed_and_sized(
        self,
        s3_client: Any,
        base_event: dict[str, Any],
        lambda_context,
        recorder: _Recorder,
    ) -> None:
        """A generated artifact carries its real content type, not octet-stream.

        This is what lets the UI pick a viewer by what the artifact IS instead
        of guessing from a filename extension.
        """
        seed_input(s3_client)
        payload = b"\x00\x01\x02fake-png-bytes"

        @node_handler
        def execute(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
            return NodeOutput(data={}, artifacts={"thumbnail.png": payload})

        execute(base_event, lambda_context)

        artifacts = recorder.completed[0].artifacts or []
        record = next(a for a in artifacts if a["name"] == "thumbnail.png")
        assert record["content_type"] == "image/png"
        assert record["size_bytes"] == len(payload)
        assert record["s3_uri"].endswith(f"nodes/{INSTANCE_ID}/artifacts/thumbnail.png")

    def test_by_reference_artifacts_are_recorded_without_guessed_type(
        self,
        s3_client: Any,
        base_event: dict[str, Any],
        lambda_context,
        recorder: _Recorder,
    ) -> None:
        """A URI artifact's bytes live elsewhere — type/size are the reader's job."""
        seed_input(s3_client)
        uri = "s3://derived-media-test/tenant-abc/proxies/proxy_720.mp4"

        @node_handler
        def execute(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
            return NodeOutput(data={}, artifacts={"proxy_video": uri})

        execute(base_event, lambda_context)

        artifacts = recorder.completed[0].artifacts or []
        record = next(a for a in artifacts if a["name"] == "proxy_video")
        assert record["s3_uri"] == uri
        assert "content_type" not in record
        assert "size_bytes" not in record

    def test_resolved_config_is_persisted_on_success(
        self,
        s3_client: Any,
        base_event: dict[str, Any],
        lambda_context,
        recorder: _Recorder,
    ) -> None:
        """The config the handler ACTUALLY ran with is recoverable."""
        seed_input(s3_client)

        @node_handler
        def execute(ctx: NodeContext, inputs: NodeInput) -> dict[str, Any]:
            return {}

        execute(base_event, lambda_context)

        config_uri = (recorder.completed[0].document_uris or {})["config"]
        assert config_uri.endswith(f"nodes/{INSTANCE_ID}/resolved-config.json")
        body = _read_s3_json(s3_client, config_uri)
        assert body == base_event["context"]["config"]

    def test_resolved_config_is_persisted_on_failure(
        self,
        s3_client: Any,
        base_event: dict[str, Any],
        lambda_context,
        recorder: _Recorder,
    ) -> None:
        """A failed step is exactly when "what did this resolve to?" matters."""
        seed_input(s3_client)

        @node_handler
        def execute(ctx: NodeContext, inputs: NodeInput) -> dict[str, Any]:
            raise NodeExecutionError("boom")

        with pytest.raises(Exception):
            execute(base_event, lambda_context)

        documents = recorder.completed[0].document_uris or {}
        assert "config" in documents
        # ...and the error document is reported alongside it.
        assert documents["error"].endswith(f"nodes/{INSTANCE_ID}/error.json")

    def test_resolved_config_never_persists_secret_plaintext(
        self,
        s3_client: Any,
        secrets_client: Any,
        base_event: dict[str, Any],
        lambda_context,
        recorder: _Recorder,
    ) -> None:
        """Secrets are written in reference form; the value never reaches S3."""
        seed_input(s3_client)
        secrets_client.create_secret(Name="api/key", SecretString="s3cret-value")
        base_event["context"]["config"] = {"token": "{{secrets.api/key}}"}

        @node_handler
        def execute(ctx: NodeContext, inputs: NodeInput) -> dict[str, Any]:
            # The handler still sees the real value in memory.
            assert ctx.config["token"] == "s3cret-value"
            return {}

        execute(base_event, lambda_context)

        config_uri = (recorder.completed[0].document_uris or {})["config"]
        body = _read_s3_json(s3_client, config_uri)
        assert body == {"token": "secret://api/key"}

    def test_coordinate_bearing_events_validate_against_schemas(
        self,
        s3_client: Any,
        base_event: dict[str, Any],
        lambda_context,
        recorder: _Recorder,
    ) -> None:
        seed_input(s3_client)

        @node_handler
        def execute(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
            return NodeOutput(data={}, artifacts={"clip.mp4": b"bytes"})

        execute(base_event, lambda_context)

        _assert_schema_valid(recorder.started[0])
        _assert_schema_valid(recorder.completed[0])


# ---------------------------------------------------------------------------
# Emission on failure
# ---------------------------------------------------------------------------


class TestEmissionOnFailure:
    def test_completed_failed_with_error_class(
        self,
        s3_client: Any,
        base_event: dict[str, Any],
        lambda_context,
        recorder: _Recorder,
    ) -> None:
        seed_input(s3_client)

        @node_handler
        def execute(ctx: NodeContext, inputs: NodeInput) -> dict[str, Any]:
            raise ValueError("bad media")

        with pytest.raises(Exception, match="bad media"):
            execute(base_event, lambda_context)

        assert len(recorder.started) == 1
        completed = recorder.completed[0]
        assert completed.status == "failed"
        assert completed.error is not None
        assert completed.error["code"] == "NodePermanentError"
        assert completed.error["retryable"] is False
        assert completed.error["detail"]["classified"] is True
        assert completed.node_run_id == recorder.started[0].node_run_id
        _assert_schema_valid(completed)

    def test_unclassified_failure_is_honestly_labeled(
        self,
        s3_client: Any,
        base_event: dict[str, Any],
        lambda_context,
        recorder: _Recorder,
    ) -> None:
        """The catch-all goes on the wire transient-capped with classified=false."""
        seed_input(s3_client)

        @node_handler
        def execute(ctx: NodeContext, inputs: NodeInput) -> dict[str, Any]:
            raise RuntimeError("mystery")

        with pytest.raises(NodeExecutionError):
            execute(base_event, lambda_context)

        completed = recorder.completed[0]
        assert completed.status == "failed"
        # Wire code is pinned to the six-class enum; honesty lives in detail.
        assert completed.error["code"] == "NodeTransientError"
        assert completed.error["detail"]["classified"] is False
        assert completed.error["detail"]["class"] == "NodeExecutionError"
        _assert_schema_valid(completed)

    def test_no_completed_event_swallowed_on_failure(
        self,
        s3_client: Any,
        base_event: dict[str, Any],
        lambda_context,
        recorder: _Recorder,
    ) -> None:
        """Even when the handler raises, both lifecycle events are emitted."""
        seed_input(s3_client)

        @node_handler
        def execute(ctx: NodeContext, inputs: NodeInput) -> dict[str, Any]:
            raise ConnectionError("net down")

        with pytest.raises(Exception, match="net down"):
            execute(base_event, lambda_context)

        assert len(recorder.started) == 1
        assert len(recorder.completed) == 1


# ---------------------------------------------------------------------------
# Pipeline identity (exactly one of pipelineVersion / draftId)
# ---------------------------------------------------------------------------


class TestPipelineIdentity:
    def test_exactly_one_of_version_or_draft_rejected_when_both(self) -> None:
        with pytest.raises(ValueError, match="exactly one"):
            build_pipeline_identity(
                "pipe-1",
                manifest_digest="sha256:" + "0" * 64,
                pipeline_version=3,
                draft_id="draft-9",
            )

    def test_version_only(self) -> None:
        identity = build_pipeline_identity(
            "pipe-1",
            manifest_digest="sha256:" + "0" * 64,
            pipeline_version=3,
        )
        wire = identity.to_dict()
        assert wire["pipelineVersion"] == 3
        assert "draftId" not in wire

    def test_draft_only(self) -> None:
        identity = build_pipeline_identity(
            "pipe-1",
            manifest_digest="sha256:" + "0" * 64,
            draft_id="draft-9",
        )
        wire = identity.to_dict()
        assert wire["draftId"] == "draft-9"
        assert "pipelineVersion" not in wire

    def test_neither_defaults_to_unknown_version(self) -> None:
        """Legacy start paths without identity still emit schema-valid events."""
        identity = build_pipeline_identity("pipe-1")
        wire = identity.to_dict()
        assert wire["pipelineVersion"] == "unknown"
        assert "draftId" not in wire
        assert wire["manifestDigest"].startswith("sha256:")

    def test_fallback_digest_is_deterministic(self) -> None:
        a = build_pipeline_identity("pipe-1").manifest_digest
        b = build_pipeline_identity("pipe-1").manifest_digest
        c = build_pipeline_identity("pipe-2").manifest_digest
        assert a == b
        assert a != c

    def test_decorator_threads_draft_identity(
        self,
        s3_client: Any,
        base_event: dict[str, Any],
        lambda_context,
        recorder: _Recorder,
    ) -> None:
        seed_input(s3_client)
        base_event["context"]["manifest_digest"] = "sha256:" + "a" * 64
        base_event["context"]["draft_id"] = "draft-42"

        @node_handler
        def execute(ctx: NodeContext, inputs: NodeInput) -> dict[str, Any]:
            return {}

        execute(base_event, lambda_context)

        wire = recorder.started[0].to_detail()["pipeline"]
        assert wire == {
            "pipelineId": PIPELINE_ID,
            "manifestDigest": "sha256:" + "a" * 64,
            "draftId": "draft-42",
        }
        _assert_schema_valid(recorder.started[0])


# ---------------------------------------------------------------------------
# Consumed refs (CONSUMED edge inputs)
# ---------------------------------------------------------------------------


class TestConsumedRefs:
    def test_asset_refs_in_config_land_on_started_event(
        self,
        s3_client: Any,
        base_event: dict[str, Any],
        lambda_context,
        recorder: _Recorder,
    ) -> None:
        """Consumed refs are recorded even when resolution then fails.

        The lineage stage collects refs from the PRE-substitution config, so the lineage
        edge survives a resolution failure — which is the case where knowing what
        the node was reaching for matters most.

        The run itself fails: an ``{{assets.*}}`` reference with no reachable
        Asset Service cannot be resolved, and the middleware refuses rather than
        handing the handler the literal template string. This assertion used to
        expect a COMPLETED event, which only passed because the preflight failure
        was swallowed into a warning.
        """
        seed_input(s3_client)
        base_event["context"]["config"] = {
            "source": "{{assets.asset-123.resolve(accepts=proxy/editing)}}",
        }

        @node_handler
        def execute(ctx: NodeContext, inputs: NodeInput) -> dict[str, Any]:
            raise AssertionError("handler must not run when its declared input is unresolvable")

        with pytest.raises(NodePermanentError, match="Could not resolve node config references"):
            execute(base_event, lambda_context)

        assert recorder.started[0].consumed == [
            {"kind": "asset", "id": "asset-123", "accepts": ["proxy/editing"]},
        ]


# ---------------------------------------------------------------------------
# EventPublisher.publish_lineage — wire serialisation
# ---------------------------------------------------------------------------


class TestPublishLineage:
    def test_publishes_with_contract_source(self) -> None:
        entries: list[dict[str, Any]] = []

        class _FakeClient:
            def put_events(self, Entries: list[dict[str, Any]]) -> None:  # noqa: N803
                entries.extend(Entries)

        publisher = EventPublisher(
            event_bus_name="bus-1",
            correlation_id="corr-1",
            events_client=_FakeClient(),
        )
        event = NodeRunStarted(
            tenant_id="t-1",
            node_run_id="nr-1",
            node_instance_id="ni-1",
            pipeline_run_id="pr-1",
            node_id="send-email",
            node_version="1.0.0",
            pipeline=build_pipeline_identity("pipe-1", pipeline_version=1),
            started_at="2026-07-13T10:00:00.000Z",
        )
        publisher.publish_lineage(event)

        assert len(entries) == 1
        entry = entries[0]
        assert entry["Source"] == "media-lake.pipelines"
        assert entry["DetailType"] == "NodeRunStarted"
        assert entry["EventBusName"] == "bus-1"
        detail = json.loads(entry["Detail"])
        assert detail["node_run_id"] == "nr-1"
        # Publisher stamps its correlation id when the event has none.
        assert detail["correlation_id"] == "corr-1"


class TestMeteredUnits:
    """The completion event carries what the run consumed — units, not money.

    Pricing is deliberately absent from the event: a rate baked in at write time
    would freeze an estimate onto an immutable row, and a later correction could
    never reach it. The read path prices these against a versioned book.
    """

    def test_compute_is_metered_without_the_handler_doing_anything(
        self,
        s3_client: Any,
        base_event: dict[str, Any],
        lambda_context,
        recorder: _Recorder,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        # A node author who forgets to meter must not make their step look free,
        # so the middleware attributes compute itself.
        seed_input(s3_client)
        monkeypatch.setenv("AWS_LAMBDA_FUNCTION_MEMORY_SIZE", "1024")

        @node_handler
        def execute(ctx: NodeContext, inputs: NodeInput) -> dict[str, Any]:
            return {}

        execute(base_event, lambda_context)

        units = recorder.completed[0].metered_units or []
        by_unit = {unit["unit"]: unit for unit in units}
        assert by_unit["gb-second"]["source"] == "measured"
        assert by_unit["gb-second"]["quantity"] > 0
        assert by_unit["request"]["quantity"] == 1

    def test_a_handler_reported_unit_reaches_the_event(
        self,
        s3_client: Any,
        base_event: dict[str, Any],
        lambda_context,
        recorder: _Recorder,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        seed_input(s3_client)
        monkeypatch.setenv("AWS_LAMBDA_FUNCTION_MEMORY_SIZE", "512")

        @node_handler
        def execute(ctx: NodeContext, inputs: NodeInput) -> dict[str, Any]:
            ctx.cost.record("bedrock", "input-token", 1830, resource="claude-x")
            return {}

        execute(base_event, lambda_context)

        units = recorder.completed[0].metered_units or []
        reported = [unit for unit in units if unit["service"] == "bedrock"]
        assert len(reported) == 1
        assert reported[0]["quantity"] == 1830
        assert reported[0]["resource"] == "claude-x"
        assert reported[0]["source"] == "reported"

    def test_reported_units_lead_the_list(
        self,
        s3_client: Any,
        base_event: dict[str, Any],
        lambda_context,
        recorder: _Recorder,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        # The authoritative numbers come first; the derived compute estimate last.
        seed_input(s3_client)
        monkeypatch.setenv("AWS_LAMBDA_FUNCTION_MEMORY_SIZE", "512")

        @node_handler
        def execute(ctx: NodeContext, inputs: NodeInput) -> dict[str, Any]:
            ctx.cost.record("transcribe", "second", 42)
            return {}

        execute(base_event, lambda_context)

        units = recorder.completed[0].metered_units or []
        assert units[0]["service"] == "transcribe"

    def test_no_compute_meter_without_a_known_memory_size(
        self,
        s3_client: Any,
        base_event: dict[str, Any],
        lambda_context,
        recorder: _Recorder,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        # A fabricated default memory size would produce a confidently wrong
        # GB-second figure, so the meter is omitted instead.
        seed_input(s3_client)
        monkeypatch.delenv("AWS_LAMBDA_FUNCTION_MEMORY_SIZE", raising=False)

        @node_handler
        def execute(ctx: NodeContext, inputs: NodeInput) -> dict[str, Any]:
            return {}

        execute(base_event, lambda_context)

        units = recorder.completed[0].metered_units or []
        assert [unit for unit in units if unit["service"] == "aws-lambda"] == []

    def test_the_event_never_carries_a_price(
        self,
        s3_client: Any,
        base_event: dict[str, Any],
        lambda_context,
        recorder: _Recorder,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        seed_input(s3_client)
        monkeypatch.setenv("AWS_LAMBDA_FUNCTION_MEMORY_SIZE", "1024")

        @node_handler
        def execute(ctx: NodeContext, inputs: NodeInput) -> dict[str, Any]:
            ctx.cost.record("bedrock", "output-token", 10)
            return {}

        execute(base_event, lambda_context)

        detail = recorder.completed[0].to_detail()
        serialized = json.dumps(detail)
        assert "cost" not in serialized
        assert "price" not in serialized

    def test_a_failed_run_still_reports_what_it_consumed(
        self,
        s3_client: Any,
        base_event: dict[str, Any],
        lambda_context,
        recorder: _Recorder,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        # A step that failed after calling an expensive service still spent the
        # money. Dropping its meters would hide the most surprising bill of all.
        seed_input(s3_client)
        monkeypatch.setenv("AWS_LAMBDA_FUNCTION_MEMORY_SIZE", "1024")

        @node_handler
        def execute(ctx: NodeContext, inputs: NodeInput) -> dict[str, Any]:
            ctx.cost.record("bedrock", "input-token", 500)
            raise RuntimeError("boom")

        with contextlib.suppress(Exception):
            execute(base_event, lambda_context)

        units = recorder.completed[0].metered_units or []
        assert any(unit["service"] == "bedrock" for unit in units)


# ---------------------------------------------------------------------------
# Published essence reaches the completed event's artifacts
# ---------------------------------------------------------------------------


class TestPublishedEssenceOnCompletedEvent:
    def test_publish_managed_bytes_lands_on_the_completed_event(
        self,
        s3_client: Any,
        base_event: dict[str, Any],
        lambda_context,
        recorder: _Recorder,
    ) -> None:
        """Essence published via the sanctioned stage-then-copy helper must be
        reported in the NodeRunCompleted ``artifacts`` — that is what puts it
        on the step row without the step-evidence discover=true prefix sweep."""
        seed_input(s3_client)

        @node_handler
        def execute(ctx: NodeContext, inputs: NodeInput) -> dict[str, Any]:
            ctx.s3.publish_managed_bytes(
                instance_id=ctx.instance_id,
                name="proxy.mp3",
                body=b"ID3-audio",
                content_type="audio/mpeg",
                destination_uri=(
                    f"s3://{CONTENT_BUCKET}/tenant/{ctx.tenant_id}/assets/a-1"
                    "/representations/rep-1/v1/proxy.mp3"
                ),
            )
            return {"ok": True}

        result = execute(base_event, lambda_context)
        assert result["status"] == "completed"

        completed = recorder.completed[0]
        assert completed.artifacts is not None
        names = {a["name"] for a in completed.artifacts}
        assert "proxy.mp3" in names
        record = next(a for a in completed.artifacts if a["name"] == "proxy.mp3")
        # The STAGED copy, inside the execution prefix — presignable by the
        # step-evidence route.
        assert "/nodes/" in record["s3_uri"]
        assert record["s3_uri"].endswith("/artifacts/proxy.mp3")
        assert record["content_type"] == "audio/mpeg"
        assert record["size_bytes"] == len(b"ID3-audio")

    def test_explicit_output_artifacts_are_not_duplicated(
        self,
        s3_client: Any,
        base_event: dict[str, Any],
        lambda_context,
        recorder: _Recorder,
    ) -> None:
        """A handler that BOTH publishes and returns the staged uri as an
        output artifact must not produce two records for the same object."""
        seed_input(s3_client)

        @node_handler
        def execute(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
            staged = ctx.s3.publish_managed_bytes(
                instance_id=ctx.instance_id,
                name="proxy.mp3",
                body=b"x",
                content_type="audio/mpeg",
                destination_uri=(
                    f"s3://{CONTENT_BUCKET}/tenant/{ctx.tenant_id}/assets/a-1"
                    "/representations/rep-1/v1/proxy.mp3"
                ),
            )
            del staged
            return NodeOutput(
                data={"ok": True},
                artifacts={"proxy.mp3": ctx.s3.node_artifact_uri(ctx.instance_id, "proxy.mp3")},
            )

        execute(base_event, lambda_context)
        completed = recorder.completed[0]
        uris = [a["s3_uri"] for a in completed.artifacts or []]
        assert len(uris) == len(set(uris)), f"duplicate artifact records: {uris}"


# ---------------------------------------------------------------------------
# Exact middleware timestamps on completion events
# ---------------------------------------------------------------------------
# The Playback design forbids stream-approximate timestamp reconstruction for
# new executions; the middleware is the only writer that can observe these
# moments, so its completion events must carry them from day one.


class TestPlaybackTimestamps:
    def test_completed_carries_step_effects_recorded_at(
        self,
        s3_client: Any,
        base_event: dict[str, Any],
        lambda_context,
        recorder: _Recorder,
    ) -> None:
        seed_input(s3_client)

        @node_handler
        def execute(ctx: NodeContext, inputs: NodeInput) -> dict[str, Any]:
            return {"ok": True}

        execute(base_event, lambda_context)

        completed = recorder.completed[0]
        assert completed.step_effects_recorded_at is not None
        # Same UTC wire format as completed_at (the layer's pinned format).
        assert completed.step_effects_recorded_at.endswith(("Z", "+00:00"))
        # Completion and effects-record are ONE observed instant — a single
        # clock read, not two reads that could disagree.
        assert completed.step_effects_recorded_at == completed.completed_at
        # Executed (non-reused) completions carry no reuse moment.
        assert completed.reused_at is None
        # The timestamps ride the wire detail.
        detail = completed.to_detail()
        assert detail["step_effects_recorded_at"] == completed.completed_at
        assert "reused_at" not in detail

    def test_failed_completion_also_records_effects_moment(
        self,
        s3_client: Any,
        base_event: dict[str, Any],
        lambda_context,
        recorder: _Recorder,
    ) -> None:
        seed_input(s3_client)

        @node_handler
        def execute(ctx: NodeContext, inputs: NodeInput) -> dict[str, Any]:
            raise ValueError("boom")

        with pytest.raises(Exception):
            execute(base_event, lambda_context)

        assert len(recorder.completed) == 1
        completed = recorder.completed[0]
        assert completed.status == "failed"
        assert completed.step_effects_recorded_at == completed.completed_at

    def test_timestamped_completion_validates_against_contract_schema(
        self,
        s3_client: Any,
        base_event: dict[str, Any],
        lambda_context,
        recorder: _Recorder,
    ) -> None:
        seed_input(s3_client)

        @node_handler
        def execute(ctx: NodeContext, inputs: NodeInput) -> dict[str, Any]:
            return {"ok": True}

        execute(base_event, lambda_context)
        _assert_schema_valid(recorder.completed[0])


class TestModelInvocationsOnCompletedEvent:
    """A recorded contribution reaches ``NodeRunCompleted.model_invocations`` in the
    provenance contract's shape, and the event still validates."""

    def test_recorded_contribution_is_emitted_and_conforms(
        self,
        s3_client: Any,
        base_event: dict[str, Any],
        lambda_context,
        recorder: _Recorder,
    ) -> None:
        seed_input(s3_client)
        result = {
            "provider": {"id": "twelvelabs", "modelId": "pegasus1.5", "region": "us-east-1"},
            "diagnostics": {"invocationId": "inv-1"},
            "generation": {
                "invocationId": "inv-1",
                "invokedAt": "2026-10-02T21:20:10.000Z",
                "model": {
                    "kind": "model",
                    "id": "mdl_pegasus",
                    "coordinate": "twelvelabs/pegasus1.5",
                    "nameAtWrite": "Pegasus 1.5",
                },
                "prompt": {
                    "kind": "prompt",
                    "id": "01M3DPF5QVE85DQ512P6KMSZPW",
                    "version": 4,
                    "coordinate": "news-segment-metadata",
                    "nameAtWrite": "News Segment Metadata",
                },
            },
        }

        @node_handler
        def execute(ctx: NodeContext, inputs: NodeInput) -> dict[str, Any]:
            ctx.record_model_invocation_from_result(result, role="segmentation")
            return {}

        execute(base_event, lambda_context)

        completed = recorder.completed[0]
        [contribution] = completed.model_invocations or []
        assert contribution["role"] == "segmentation"
        assert contribution["prompt"]["nameAtWrite"] == "News Segment Metadata"
        assert contribution["assurance"] == "asserted"
        _assert_schema_valid(completed)
