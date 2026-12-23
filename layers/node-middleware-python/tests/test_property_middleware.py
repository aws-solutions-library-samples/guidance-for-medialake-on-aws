"""Property-based tests for the ``@node_handler`` decorator contract.

These tests validate the shape invariants of the decorator's
*inputs and outputs*.  The hypothesis-based correlation id properties live in
``test_correlation_properties.py``; the SIGALRM timeout / error.json
properties live in ``test_timeout_guard.py``.

"""

from __future__ import annotations

import json
from typing import Any, ClassVar

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from node_middleware import (
    NodeContext,
    NodeExecutionError,
    NodeInput,
    NodePermanentError,
    NodeTimeoutError,
    NodeTransientError,
    node_handler,
)

from .conftest import DATA_BUCKET, EXECUTION_ID, PIPELINE_ID, TENANT_ID, seed_input

#: Common ``@settings`` for hypothesis tests that rely on the moto-backed
#: ``s3_client`` fixture.  The fixture is per-test rather than per-example,
#: which is fine for these tests because we seed the specific input each
#: example uses with ``seed_input``.
_PBT_SETTINGS = settings(
    # shortcut: 10 examples. Each one stands up a moto S3 bucket, so 20 made six tests take
    # 14 s each. The unit tests pin the same checks by example; raise this only if a
    # middleware bug gets past them.
    max_examples=10,
    deadline=None,
    suppress_health_check=[HealthCheck.function_scoped_fixture],
)

# ---------------------------------------------------------------------------
# Strategies
# ---------------------------------------------------------------------------

_id_st = st.text(
    alphabet="abcdefghijklmnopqrstuvwxyz0123456789-",
    min_size=1,
    max_size=40,
)

_version_st = st.from_regex(r"v[0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,3}", fullmatch=True)

_simple_value_st = st.one_of(
    st.text(min_size=0, max_size=50),
    st.integers(min_value=-1000, max_value=1000),
    st.floats(allow_nan=False, allow_infinity=False),
    st.booleans(),
    st.none(),
)

_config_st = st.dictionaries(
    keys=st.text(alphabet="abcdefghijklmnopqrstuvwxyz_", min_size=1, max_size=20),
    values=_simple_value_st,
    min_size=0,
    max_size=5,
)

_data_st = st.dictionaries(
    keys=st.text(alphabet="abcdefghijklmnopqrstuvwxyz_", min_size=1, max_size=20),
    values=_simple_value_st,
    min_size=0,
    max_size=5,
)


@st.composite
def sfn_event(draw: st.DrawFn) -> tuple[dict[str, Any], dict[str, Any]]:
    """Generate an ``(event, input_data)`` pair with consistent ids."""
    instance_id = draw(_id_st)
    context_block = {
        "pipeline_id": PIPELINE_ID,
        "execution_id": EXECUTION_ID,
        "tenant_id": TENANT_ID,
        "node_id": draw(_id_st),
        "instance_id": instance_id,
        "version": draw(_version_st),
        "retry_attempt": draw(st.integers(min_value=0, max_value=3)),
        "data_bucket": DATA_BUCKET,
        "execution_prefix": f"executions/{TENANT_ID}/{PIPELINE_ID}/{EXECUTION_ID}/",
        "config": draw(_config_st),
    }
    payload_uri = (
        f"s3://{DATA_BUCKET}/executions/{TENANT_ID}/{PIPELINE_ID}/{EXECUTION_ID}/"
        f"nodes/{instance_id}/input.json"
    )
    event = {"payload_uri": payload_uri, "context": context_block}
    return event, {"data": draw(_data_st), "source_instance_id": "trigger"}


# ---------------------------------------------------------------------------
# NodeContext injection preserves every context field
# ---------------------------------------------------------------------------


class TestNodeContextInjection:
    @_PBT_SETTINGS
    @given(pair=sfn_event())
    def test_handler_receives_context_with_all_fields(
        self,
        s3_client: Any,
        lambda_context,
        pair: tuple[dict[str, Any], dict[str, Any]],
    ) -> None:
        event, input_payload = pair
        context_block = event["context"]
        instance_id = context_block["instance_id"]

        seed_input(
            s3_client,
            instance_id=instance_id,
            data=input_payload["data"],
            source_instance_id=input_payload["source_instance_id"],
        )

        captured: dict[str, NodeContext] = {}

        @node_handler
        def execute(ctx: NodeContext, inputs: NodeInput) -> dict[str, Any]:
            captured["ctx"] = ctx
            return {}

        execute(event, lambda_context)
        ctx = captured["ctx"]

        assert ctx.pipeline_id == context_block["pipeline_id"]
        assert ctx.execution_id == context_block["execution_id"]
        assert ctx.tenant_id == context_block["tenant_id"]
        assert ctx.node_id == context_block["node_id"]
        assert ctx.instance_id == context_block["instance_id"]
        assert ctx.version == context_block["version"]
        assert ctx.retry_attempt == context_block["retry_attempt"]
        assert ctx.config == context_block["config"]
        assert ctx.correlation_id
        # Helpers are wired.
        assert ctx.s3 is not None
        assert ctx.assets is not None


# ---------------------------------------------------------------------------
# Success returns {payload_uri, status, correlation_id} and
# output.json is written under the execution prefix.
# ---------------------------------------------------------------------------


class TestSuccessOutput:
    @_PBT_SETTINGS
    @given(pair=sfn_event(), handler_output=_data_st)
    def test_success_output_lands_on_s3(
        self,
        s3_client: Any,
        lambda_context,
        pair: tuple[dict[str, Any], dict[str, Any]],
        handler_output: dict[str, Any],
    ) -> None:
        event, input_payload = pair
        instance_id = event["context"]["instance_id"]
        seed_input(
            s3_client,
            instance_id=instance_id,
            data=input_payload["data"],
        )

        @node_handler
        def execute(ctx: NodeContext, inputs: NodeInput) -> dict[str, Any]:
            return handler_output

        result = execute(event, lambda_context)

        assert result["status"] == "completed"
        assert result["correlation_id"]
        assert result["payload_uri"].startswith(
            f"s3://{DATA_BUCKET}/executions/{TENANT_ID}/{PIPELINE_ID}/{EXECUTION_ID}/",
        )
        # Raw data never surfaces in the SFN response.
        assert "output" not in result
        # And output.json's data envelope matches what the handler returned.
        key = result["payload_uri"].split(f"s3://{DATA_BUCKET}/", 1)[1]
        body = s3_client.get_object(Bucket=DATA_BUCKET, Key=key)["Body"].read()
        assert json.loads(body)["data"] == handler_output


# ---------------------------------------------------------------------------
# Exceptions re-raise as classified contract errors
# Covers: no-swallow
# ---------------------------------------------------------------------------

#: (raised exception, expected contract class) — the classification matrix.
_non_retryable_cases = [
    (RuntimeError, NodeExecutionError),  # unclassified catch-all (retryable-capped)
    (ValueError, NodePermanentError),
    # Handler bugs: unclassified, but not retried (contract classification.unclassified).
    (TypeError, NodePermanentError),
    (KeyError, NodePermanentError),
]
_retryable_cases = [
    (TimeoutError, NodeTimeoutError),
    (ConnectionError, NodeTransientError),
]


class TestErrorOutput:
    @_PBT_SETTINGS
    @given(
        pair=sfn_event(),
        case=st.sampled_from(_non_retryable_cases),
        message=st.text(min_size=1, max_size=60),
    )
    def test_exceptions_reraise_as_contract_class(
        self,
        s3_client: Any,
        lambda_context,
        pair: tuple[dict[str, Any], dict[str, Any]],
        case: tuple[type, type],
        message: str,
    ) -> None:
        exc_type, contract_class = case
        event, _ = pair
        seed_input(s3_client, instance_id=event["context"]["instance_id"])

        @node_handler
        def execute(ctx: NodeContext, inputs: NodeInput) -> dict[str, Any]:
            raise exc_type(message)

        with pytest.raises(contract_class):
            execute(event, lambda_context)

    @_PBT_SETTINGS
    @given(
        pair=sfn_event(),
        case=st.sampled_from(_retryable_cases),
        message=st.text(min_size=1, max_size=60),
    )
    def test_retryable_errors_reraise_as_retryable_class(
        self,
        s3_client: Any,
        lambda_context,
        pair: tuple[dict[str, Any], dict[str, Any]],
        case: tuple[type, type],
        message: str,
    ) -> None:
        exc_type, contract_class = case
        event, _ = pair
        seed_input(s3_client, instance_id=event["context"]["instance_id"])

        @node_handler
        def execute(ctx: NodeContext, inputs: NodeInput) -> dict[str, Any]:
            raise exc_type(message)

        with pytest.raises(contract_class):
            execute(event, lambda_context)
        assert contract_class.retryable is True


# ---------------------------------------------------------------------------
# Response structure always has the required keys
# ---------------------------------------------------------------------------


class TestResponseStructure:
    _required_keys: ClassVar[set[str]] = {"status", "payload_uri", "correlation_id"}

    @_PBT_SETTINGS
    @given(pair=sfn_event(), handler_output=_data_st)
    def test_success_response_has_required_keys(
        self,
        s3_client: Any,
        lambda_context,
        pair: tuple[dict[str, Any], dict[str, Any]],
        handler_output: dict[str, Any],
    ) -> None:
        event, _ = pair
        seed_input(s3_client, instance_id=event["context"]["instance_id"])

        @node_handler
        def execute(ctx: NodeContext, inputs: NodeInput) -> dict[str, Any]:
            return handler_output

        result = execute(event, lambda_context)
        assert self._required_keys.issubset(result.keys())

    @_PBT_SETTINGS
    @given(
        pair=sfn_event(),
        message=st.text(min_size=1, max_size=60),
    )
    def test_error_writes_contract_error_json_and_reraises(
        self,
        s3_client: Any,
        lambda_context,
        pair: tuple[dict[str, Any], dict[str, Any]],
        message: str,
    ) -> None:
        """Any exception re-raises class-named and error.json has the contract shape."""
        import json as _json

        event, _ = pair
        instance_id = event["context"]["instance_id"]
        seed_input(s3_client, instance_id=instance_id)

        @node_handler
        def execute(ctx: NodeContext, inputs: NodeInput) -> dict[str, Any]:
            raise RuntimeError(message)

        with pytest.raises(NodeExecutionError):
            execute(event, lambda_context)

        error_key = (
            f"executions/{TENANT_ID}/{PIPELINE_ID}/{EXECUTION_ID}/nodes/{instance_id}/error.json"
        )
        error_body = _json.loads(
            s3_client.get_object(Bucket=DATA_BUCKET, Key=error_key)["Body"].read(),
        )
        # Contract shape: {class, message, context, classified}.
        assert error_body["class"] == "NodeExecutionError"
        assert error_body["classified"] is False
        assert "context" in error_body
        assert "message" in error_body
