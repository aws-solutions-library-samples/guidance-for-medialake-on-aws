"""Failure-path evidence, missing-vs-unreadable reads, and resolver grammar.

Covers the middleware review fixes on ``refactor/pipelines-middleware``:

* A failure BEFORE the handler (reference resolution, subject resolution, chunk
  input) writes ``error.json`` + ``resolved-config.json`` and publishes a failed
  ``NodeRunCompleted``, like a handler failure. It used to raise straight out of
  the phase, leaving a started step with no explanation.
* A dependency blip under resolution keeps its retryable class instead of being
  collapsed to ``NodePermanentError``.
* Only a MISSING ``input.json`` / upstream ``output.json`` reads as absent; any
  other read failure fails the run, classified.
* The SIGALRM guard is not swallowed by a handler's ``except Exception``.
* Every failed run logs one ERROR line carrying its classification.
* The resolver indexes lists and embeds non-strings as JSON.
"""

from __future__ import annotations

import json
import logging
import time
from typing import Any
from unittest.mock import patch

import pytest
from botocore.exceptions import ClientError
from medialake_node_core.node_variable_resolver import (
    UnresolvedReferenceError,
    resolve_node_variables,
)
from medialake_node_core.s3_helpers import is_missing_object
from node_middleware import (
    NodeContext,
    NodeContractError,
    NodeCredentialError,
    NodeInput,
    NodePermanentError,
    NodeThrottledError,
    NodeTimeoutError,
    node_handler,
)

from .conftest import DATA_BUCKET, INSTANCE_ID, _FakeLambdaContext, seed_input


class _Recorder:
    def __init__(self) -> None:
        self.events: list[Any] = []

    def __call__(self, ctx: Any, event: Any) -> None:
        self.events.append(event)

    @property
    def completed(self) -> list[Any]:
        return [e for e in self.events if type(e).__name__ == "NodeRunCompleted"]


@pytest.fixture()
def recorder():
    rec = _Recorder()
    with patch("node_middleware.decorator._publish_lineage_event", side_effect=rec):
        yield rec


def _read(s3_client: Any, prefix: str, name: str) -> dict[str, Any]:
    key = f"{prefix}nodes/{INSTANCE_ID}/{name}"
    return json.loads(s3_client.get_object(Bucket=DATA_BUCKET, Key=key)["Body"].read())


def _client_error(code: str) -> ClientError:
    return ClientError({"Error": {"Code": code, "Message": code}}, "GetObject")


def _deny_reads_of(suffix: str):
    """Make ``S3Helpers.get_json`` raise AccessDenied for URIs ending in ``suffix``."""
    from medialake_node_core.s3_helpers import S3Helpers

    real = S3Helpers.get_json

    def get_json(self: Any, uri: str) -> Any:
        if uri.endswith(suffix):
            raise _client_error("AccessDenied")
        return real(self, uri)

    return patch.object(S3Helpers, "get_json", get_json)


# ---------------------------------------------------------------------------
# Pre-handler failures leave the same evidence as handler failures
# ---------------------------------------------------------------------------


class TestPreHandlerFailureEvidence:
    def test_unresolvable_reference_writes_error_json_and_failed_event(
        self, s3_client, base_event, execution_prefix, lambda_context, recorder
    ) -> None:
        seed_input(s3_client)
        base_event["context"]["config"] = {"source": "{{prev.output.uri}}"}

        @node_handler
        def execute(ctx: NodeContext, inputs: NodeInput) -> dict[str, Any]:
            raise AssertionError("handler must not run")

        with pytest.raises(NodePermanentError, match="Could not resolve node config references"):
            execute(base_event, lambda_context)

        error_doc = _read(s3_client, execution_prefix, "error.json")
        assert error_doc["class"] == "NodePermanentError"
        assert error_doc["context"]["original_error"] == "PrevReferenceError"
        # The config is persisted on the failure path too — "what did it try to resolve?"
        assert _read(s3_client, execution_prefix, "resolved-config.json") == {
            "source": "{{prev.output.uri}}"
        }
        [completed] = recorder.completed
        assert completed.status == "failed"
        assert completed.error["code"] == "NodePermanentError"
        assert "error" in completed.document_uris

    def test_required_subject_missing_writes_error_json(
        self, s3_client, base_event, execution_prefix, lambda_context, recorder
    ) -> None:
        seed_input(s3_client)
        base_event["context"]["consumes"] = {"subject": "required", "accepts": ["proxy/editing"]}

        @node_handler
        def execute(ctx: NodeContext, inputs: NodeInput) -> dict[str, Any]:
            raise AssertionError("handler must not run")

        with pytest.raises(NodePermanentError, match="no subject asset"):
            execute(base_event, lambda_context)

        assert _read(s3_client, execution_prefix, "error.json")["class"] == "NodePermanentError"
        assert recorder.completed[0].status == "failed"

    def test_missing_chunk_input_writes_failure_json(
        self, s3_client, base_event, execution_prefix, lambda_context, recorder
    ) -> None:
        seed_input(s3_client)
        manifest_uri = (
            f"s3://{DATA_BUCKET}/{execution_prefix}nodes/n_map/map-runs/mr1/manifest.json"
        )
        event = {**base_event, "chunk_index": 0, "map": {"manifest_uri": manifest_uri}}

        @node_handler
        def execute(ctx: NodeContext, inputs: NodeInput) -> dict[str, Any]:
            raise AssertionError("handler must not run")

        with pytest.raises(NodeContractError, match="chunk input missing"):
            execute(event, lambda_context)

        key = f"{execution_prefix}nodes/n_map/map-runs/mr1/chunks/0/failure.json"
        failure = json.loads(s3_client.get_object(Bucket=DATA_BUCKET, Key=key)["Body"].read())
        assert failure["class"] == "NodeContractError"
        assert recorder.completed[0].status == "failed"

    def test_throttled_subject_service_stays_retryable(
        self, s3_client, base_event, lambda_context, recorder
    ) -> None:
        """A throttle under subject resolution is a dependency blip, not a bad config."""
        seed_input(s3_client)
        base_event["context"]["consumes"] = {"subject": "required", "accepts": ["proxy/editing"]}
        base_event["context"]["subject_assets"] = [{"assetId": "asset-1"}]

        @node_handler
        def execute(ctx: NodeContext, inputs: NodeInput) -> dict[str, Any]:
            raise AssertionError("handler must not run")

        with patch(
            "medialake_node_core.assets.AssetAccessor.resolve_subject",
            side_effect=_client_error("ThrottlingException"),
        ):
            with pytest.raises(NodeThrottledError):
                execute(base_event, lambda_context)

        assert recorder.completed[0].error["retryable"] is True

    def test_subject_service_5xx_is_transient(
        self, s3_client, base_event, lambda_context, recorder
    ) -> None:
        from medialake_node_core.assets import SubjectServiceError
        from node_middleware import NodeTransientError

        seed_input(s3_client)
        base_event["context"]["consumes"] = {"subject": "required", "accepts": ["proxy/editing"]}
        base_event["context"]["subject_assets"] = [{"assetId": "asset-1"}]

        @node_handler
        def execute(ctx: NodeContext, inputs: NodeInput) -> dict[str, Any]:
            raise AssertionError("handler must not run")

        with patch(
            "medialake_node_core.assets.AssetAccessor.resolve_subject",
            side_effect=SubjectServiceError("503", asset_id="asset-1", accepts=["proxy/editing"]),
        ):
            with pytest.raises(NodeTransientError):
                execute(base_event, lambda_context)


# ---------------------------------------------------------------------------
# Missing vs unreadable inputs
# ---------------------------------------------------------------------------


class TestMissingVersusUnreadable:
    def test_is_missing_object_only_for_absence(self) -> None:
        assert is_missing_object(_client_error("NoSuchKey"))
        assert is_missing_object(_client_error("404"))
        assert not is_missing_object(_client_error("AccessDenied"))
        assert not is_missing_object(_client_error("SlowDown"))
        assert not is_missing_object(RuntimeError("boom"))

    def test_missing_input_json_still_defaults_to_empty(
        self, s3_client, base_event, lambda_context
    ) -> None:
        seen: dict[str, Any] = {}

        @node_handler
        def execute(ctx: NodeContext, inputs: NodeInput) -> dict[str, Any]:
            seen["data"] = inputs.data
            return {}

        assert execute(base_event, lambda_context)["status"] == "completed"
        assert seen["data"] == {}

    def test_access_denied_on_input_json_fails_the_run(
        self, s3_client, base_event, execution_prefix, lambda_context, recorder
    ) -> None:
        seed_input(s3_client)

        @node_handler
        def execute(ctx: NodeContext, inputs: NodeInput) -> dict[str, Any]:
            raise AssertionError("handler must not run on an unreadable input")

        with _deny_reads_of("/input.json"):
            with pytest.raises(NodeCredentialError, match=r"Could not read input\.json"):
                execute(base_event, lambda_context)
        assert recorder.completed[0].status == "failed"

    def test_access_denied_on_upstream_output_fails_the_run(
        self, s3_client, base_event, execution_prefix, lambda_context
    ) -> None:
        base_event["context"]["input_sources"] = [{"instance_id": "n_up", "alias": "up"}]

        @node_handler
        def execute(ctx: NodeContext, inputs: NodeInput) -> dict[str, Any]:
            raise AssertionError("handler must not run on an unreadable upstream")

        with _deny_reads_of("/nodes/n_up/output.json"):
            with pytest.raises(NodeCredentialError, match="Could not read upstream output"):
                execute(base_event, lambda_context)

    def test_missing_upstream_output_is_skipped(
        self, s3_client, base_event, lambda_context
    ) -> None:
        base_event["context"]["input_sources"] = [{"instance_id": "n_up", "alias": "up"}]

        @node_handler
        def execute(ctx: NodeContext, inputs: NodeInput) -> dict[str, Any]:
            return {"inputs": sorted(inputs.inputs)}

        assert execute(base_event, lambda_context)["status"] == "completed"


# ---------------------------------------------------------------------------
# Timeout guard + failure log line
# ---------------------------------------------------------------------------


class TestTimeoutGuardIsNotSwallowed:
    def test_broad_except_in_handler_does_not_catch_the_guard(
        self, s3_client, base_event, execution_prefix, monkeypatch
    ) -> None:
        seed_input(s3_client)
        monkeypatch.setattr("node_middleware.decorator._safety_margin_ms", lambda _: 0)
        swallowed: list[str] = []

        @node_handler
        def execute(ctx: NodeContext, inputs: NodeInput) -> dict[str, Any]:
            try:
                time.sleep(3)
            except Exception as exc:  # the pattern under test
                swallowed.append(type(exc).__name__)
            return {"finished": True}

        with pytest.raises(NodeTimeoutError):
            execute(base_event, _FakeLambdaContext(remaining_ms=1_000))
        assert swallowed == []
        assert _read(s3_client, execution_prefix, "error.json")["context"]["timeout_guard"]


class TestFailureLogLine:
    def test_one_error_line_with_classification(
        self, s3_client, base_event, lambda_context, caplog
    ) -> None:
        seed_input(s3_client)

        @node_handler
        def execute(ctx: NodeContext, inputs: NodeInput) -> dict[str, Any]:
            raise ValueError("bad input")

        with caplog.at_level(logging.ERROR):
            with pytest.raises(NodePermanentError):
                execute(base_event, lambda_context)

        failures = [r for r in caplog.records if getattr(r, "event", None) == "node_run_failed"]
        assert len(failures) == 1
        record = failures[0]
        assert record.levelno == logging.ERROR
        assert record.error_class == "NodePermanentError"
        assert record.classified is True
        assert record.retryable is False
        assert record.original_error == "ValueError"
        assert record.exc_info is not None


# ---------------------------------------------------------------------------
# Resolver grammar
# ---------------------------------------------------------------------------


class _FakeS3:
    def __init__(self, outputs: dict[str, Any], error: Exception | None = None) -> None:
        self.outputs = outputs
        self.error = error

    def node_output_uri(self, instance_id: str) -> str:
        return f"s3://b/p/nodes/{instance_id}/output.json"

    def get_json(self, uri: str) -> Any:
        if self.error is not None:
            raise self.error
        for instance_id, data in self.outputs.items():
            if f"/nodes/{instance_id}/" in uri:
                return {"data": data}
        raise _client_error("NoSuchKey")


def _resolve(config: dict[str, Any], s3: _FakeS3) -> dict[str, Any]:
    return resolve_node_variables(
        config, aliases={"up": "n_up"}, execution_prefix="p/", s3_helpers=s3
    )


class TestResolverGrammar:
    def test_list_index_paths(self) -> None:
        s3 = _FakeS3({"n_up": {"items": [{"id": "a"}, {"id": "b"}]}})
        assert _resolve({"x": "{{nodes.up.output.items.1.id}}"}, s3) == {"x": "b"}

    def test_out_of_range_index_is_unresolved(self) -> None:
        s3 = _FakeS3({"n_up": {"items": [{"id": "a"}]}})
        with pytest.raises(UnresolvedReferenceError, match=r"items\.5\.id"):
            _resolve({"x": "{{nodes.up.output.items.5.id}}"}, s3)

    def test_every_miss_is_listed(self) -> None:
        s3 = _FakeS3({"n_up": {"a": 1}})
        config = {
            "unknown_alias": "{{nodes.ghost.output.x}}",
            "missing_path": "{{nodes.up.output.b}}",
            "embedded": "pre-{{nodes.up.output.c}}-post",
            "fine": "{{nodes.up.output.a}}",
        }
        with pytest.raises(UnresolvedReferenceError) as info:
            _resolve(config, s3)
        refs = sorted(ref for ref, _ in info.value.references)
        assert refs == [
            "{{nodes.ghost.output.x}}",
            "{{nodes.up.output.b}}",
            "{{nodes.up.output.c}}",
        ]
        reasons = dict(info.value.references)
        assert "no node has alias 'ghost'" in reasons["{{nodes.ghost.output.x}}"]

    def test_a_null_value_is_unresolved(self) -> None:
        s3 = _FakeS3({"n_up": {"a": None}})
        with pytest.raises(UnresolvedReferenceError):
            _resolve({"x": "{{nodes.up.output.a}}"}, s3)

    def test_embedded_non_strings_are_json(self) -> None:
        s3 = _FakeS3({"n_up": {"flag": True, "obj": {"a": 1}, "n": 3}})
        out = _resolve(
            {
                "b": "v={{nodes.up.output.flag}}",
                "o": "o={{nodes.up.output.obj}}",
                "n": "n={{nodes.up.output.n}}",
            },
            s3,
        )
        assert out == {"b": "v=true", "o": 'o={"a":1}', "n": "n=3"}

    def test_full_reference_keeps_type(self) -> None:
        s3 = _FakeS3({"n_up": {"flag": True}})
        assert _resolve({"b": "{{nodes.up.output.flag}}"}, s3) == {"b": True}

    def test_unreadable_upstream_raises(self) -> None:
        with pytest.raises(ClientError):
            _resolve(
                {"x": "{{nodes.up.output.y}}"}, _FakeS3({}, error=_client_error("AccessDenied"))
            )


# ---------------------------------------------------------------------------
# Unresolved references and handler-declared failures fail the run
# ---------------------------------------------------------------------------


class TestUnresolvedReferencesFailTheRun:
    def test_handler_never_receives_a_literal_template(
        self, s3_client, base_event, execution_prefix, lambda_context, recorder
    ) -> None:
        seed_input(s3_client)
        base_event["context"]["aliases"] = {"up": "n_up"}
        base_event["context"]["config"] = {
            "a": "{{nodes.up.output.missing}}",
            "b": "frames/{{nodes.ghost.output.asset_id}}/",
        }

        @node_handler
        def execute(ctx: NodeContext, inputs: NodeInput) -> dict[str, Any]:
            raise AssertionError("handler must not run on an unresolved reference")

        with pytest.raises(NodePermanentError, match="2 config reference"):
            execute(base_event, lambda_context)
        error_doc = _read(s3_client, execution_prefix, "error.json")
        assert error_doc["class"] == "NodePermanentError"
        assert error_doc["context"]["original_error"] == "UnresolvedReferenceError"
        assert recorder.completed[0].status == "failed"


class TestHandlerDeclaredFailure:
    def test_status_failed_raises_permanent_with_evidence(
        self, s3_client, base_event, execution_prefix, lambda_context, recorder
    ) -> None:
        from node_middleware import NodeOutput

        seed_input(s3_client)

        @node_handler
        def execute(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
            return NodeOutput(status="failed", error="SMTP rejected the recipient")

        with pytest.raises(NodePermanentError, match="SMTP rejected the recipient"):
            execute(base_event, lambda_context)
        error_doc = _read(s3_client, execution_prefix, "error.json")
        assert error_doc["context"]["original_error"] == "HandlerDeclaredFailure"
        assert error_doc["context"]["declared"] is True
        [completed] = recorder.completed
        assert completed.status == "failed"
        assert completed.error["code"] == "NodePermanentError"
        # No output.json: a failed run has no output for a downstream node to read.
        with pytest.raises(Exception):
            _read(s3_client, execution_prefix, "output.json")

    def test_status_skipped_still_completes(self, s3_client, base_event, lambda_context) -> None:
        from node_middleware import NodeOutput

        seed_input(s3_client)

        @node_handler
        def execute(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
            return NodeOutput(status="skipped")

        assert execute(base_event, lambda_context)["status"] == "skipped"


# ---------------------------------------------------------------------------
# {{secrets.*}} failures leave evidence too
# ---------------------------------------------------------------------------


class TestSecretFailures:
    """Secret resolution used to run while the context was being built, so a missing
    secret raised before anything could be persisted: no error.json, no failed event."""

    def test_missing_secret_fails_credential_with_error_json(
        self, s3_client, secrets_client, base_event, execution_prefix, lambda_context, recorder
    ) -> None:
        seed_input(s3_client)
        base_event["context"]["config"] = {"token": "{{secrets.does-not-exist}}"}

        @node_handler
        def execute(ctx: NodeContext, inputs: NodeInput) -> dict[str, Any]:
            raise AssertionError("handler must not run without its secret")

        with pytest.raises(NodeCredentialError, match="does-not-exist"):
            execute(base_event, lambda_context)
        assert _read(s3_client, execution_prefix, "error.json")["class"] == "NodeCredentialError"
        # The config is persisted with the placeholder, never a value.
        assert _read(s3_client, execution_prefix, "resolved-config.json") == {
            "token": "{{secrets.does-not-exist}}"
        }
        assert recorder.completed[0].status == "failed"

    def test_throttled_secret_lookup_stays_retryable(
        self, s3_client, base_event, lambda_context, recorder
    ) -> None:
        from medialake_node_core.secrets import SecretResolutionError

        seed_input(s3_client)
        base_event["context"]["config"] = {"token": "{{secrets.x}}"}

        def throttled(*_a: Any, **_k: Any) -> Any:
            try:
                raise _client_error("ThrottlingException")
            except ClientError as exc:
                raise SecretResolutionError("x", "throttled") from exc

        @node_handler
        def execute(ctx: NodeContext, inputs: NodeInput) -> dict[str, Any]:
            raise AssertionError("handler must not run")

        with patch("node_middleware.decorator.resolve_secrets", side_effect=throttled):
            with pytest.raises(NodeThrottledError):
                execute(base_event, lambda_context)

    def test_resolved_secret_is_persisted_in_reference_form(
        self, s3_client, secrets_client, base_event, execution_prefix, lambda_context
    ) -> None:
        seed_input(s3_client)
        secrets_client.create_secret(Name="tmdb", SecretString="sk-live-abc123XYZ")
        base_event["context"]["config"] = {"token": "{{secrets.tmdb}}"}
        seen: dict[str, Any] = {}

        @node_handler
        def execute(ctx: NodeContext, inputs: NodeInput) -> dict[str, Any]:
            seen["token"] = ctx.config["token"]
            return {}

        execute(base_event, lambda_context)
        assert seen["token"] == "sk-live-abc123XYZ"
        assert _read(s3_client, execution_prefix, "resolved-config.json") == {
            "token": "secret://tmdb"
        }


class TestErrorJsonShape:
    def test_only_the_contract_fields(
        self, s3_client, base_event, execution_prefix, lambda_context
    ) -> None:
        seed_input(s3_client)

        @node_handler
        def execute(ctx: NodeContext, inputs: NodeInput) -> dict[str, Any]:
            raise RuntimeError("odd")

        with pytest.raises(Exception):
            execute(base_event, lambda_context)
        doc = _read(s3_client, execution_prefix, "error.json")
        assert sorted(doc) == ["class", "classified", "context", "message"]
        assert doc["class"] == "NodeExecutionError"
        assert doc["classified"] is False
