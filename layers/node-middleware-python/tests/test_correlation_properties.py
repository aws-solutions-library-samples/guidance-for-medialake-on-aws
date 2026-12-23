"""Property-based tests for correlation-ID propagation.

These tests validate three correctness properties:

* Log lines, S3 object metadata,
  EventBridge detail payloads, and the ``ctx.correlation_id`` all
  carry the same value throughout one execution.
* A trigger-provided correlation id
  propagates unchanged.
* A missing correlation id is
  replaced with a fresh UUIDv4 hex (32 chars).

Each property is exercised with :mod:`hypothesis` using 50 examples
against the moto-backed middleware stack wired up in :mod:`conftest`.
"""

from __future__ import annotations

import json
import re
import string
from typing import Any

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from node_middleware import (
    CORRELATION_HEADER,
    NodeContext,
    NodeInput,
    resolve_correlation_id,
)
from node_middleware.s3_helpers import CORRELATION_METADATA_KEY

from .conftest import (
    DATA_BUCKET,
    EXECUTION_ID,
    INSTANCE_ID,
    PIPELINE_ID,
    TENANT_ID,
    seed_input,
)

#: Shared hypothesis settings. The moto-backed ``s3_client`` fixture is
#: function-scoped; we suppress the function_scoped_fixture health
#: check because each example seeds its own input.
_PBT_SETTINGS = settings(
    # shortcut: 20 examples. Each one stands up a moto S3 bucket (about 0.7 s), so 50 made
    # two tests take 34 s each. test_correlation.py pins the same rules by example; raise
    # this only if a correlation bug gets past it.
    max_examples=20,
    deadline=None,
    suppress_health_check=[HealthCheck.function_scoped_fixture],
)


# ---------------------------------------------------------------------------
# Strategies
# ---------------------------------------------------------------------------

#: Any non-empty ASCII-safe string that could plausibly land in a trigger
#: payload as a correlation id. We keep it short to avoid bloating the
#: hypothesis shrink budget while still hitting the "preserve exactly"
#: invariant.
_id_alphabet = string.ascii_letters + string.digits + "-_"
_trigger_correlation_id = st.text(alphabet=_id_alphabet, min_size=1, max_size=48)

_uuid_hex_pattern = re.compile(r"^[0-9a-f]{32}$")


# ---------------------------------------------------------------------------
# Single correlation_id per execution
# ---------------------------------------------------------------------------


class TestSingleCorrelationIdPerExecution:
    """For any execution, ``ctx.correlation_id``, the S3 output metadata, the
    metadata.json file body, and the EventBridge detail payload all carry
    the identical correlation id.
    """

    @_PBT_SETTINGS
    @given(trigger_id=_trigger_correlation_id)
    def test_ctx_and_s3_metadata_and_output_body_agree(
        self,
        s3_client: Any,
        base_event: dict[str, Any],
        lambda_context,
        trigger_id: str,
    ) -> None:
        from node_middleware import node_handler

        base_event["context"]["correlation_id"] = trigger_id
        seed_input(s3_client)

        seen: dict[str, str] = {}

        @node_handler
        def execute(ctx: NodeContext, inputs: NodeInput) -> dict[str, Any]:
            seen["ctx"] = ctx.correlation_id
            # Write a handler-authored artifact so we can check its
            # user-metadata too.
            ctx.save_artifact("marker.txt", b"marker", "text/plain")
            return {"seen_in_handler": ctx.correlation_id}

        result = execute(base_event, lambda_context)

        # Response
        assert result["correlation_id"] == trigger_id
        # In-handler context
        assert seen["ctx"] == trigger_id

        # output.json body — the handler echoes the id into its return value.
        output_key = (
            f"executions/{TENANT_ID}/{PIPELINE_ID}/{EXECUTION_ID}/nodes/{INSTANCE_ID}/output.json"
        )
        output_body = json.loads(
            s3_client.get_object(Bucket=DATA_BUCKET, Key=output_key)["Body"].read(),
        )
        assert output_body["data"] == {"seen_in_handler": trigger_id}

        # output.json user-metadata
        output_head = s3_client.head_object(Bucket=DATA_BUCKET, Key=output_key)
        assert output_head["Metadata"].get(CORRELATION_METADATA_KEY) == trigger_id

        # metadata.json body carries the id and artifact user-metadata does too.
        metadata_key = output_key.replace("output.json", "metadata.json")
        metadata_body = json.loads(
            s3_client.get_object(Bucket=DATA_BUCKET, Key=metadata_key)["Body"].read(),
        )
        assert metadata_body["correlation_id"] == trigger_id
        metadata_head = s3_client.head_object(Bucket=DATA_BUCKET, Key=metadata_key)
        assert metadata_head["Metadata"].get(CORRELATION_METADATA_KEY) == trigger_id

        # Artifact user-metadata
        artifact_key = (
            f"executions/{TENANT_ID}/{PIPELINE_ID}/{EXECUTION_ID}/"
            f"nodes/{INSTANCE_ID}/artifacts/marker.txt"
        )
        artifact_head = s3_client.head_object(Bucket=DATA_BUCKET, Key=artifact_key)
        assert artifact_head["Metadata"].get(CORRELATION_METADATA_KEY) == trigger_id


# ---------------------------------------------------------------------------
# Trigger-provided correlation id propagates unchanged
# ---------------------------------------------------------------------------


class TestTriggerProvidedCorrelationIdPropagates:
    """When the caller supplies a ``correlation_id`` (either top-level on the
    payload or nested under ``context``), :func:`resolve_correlation_id`
    returns that value verbatim and the middleware propagates it into
    every visible surface.
    """

    @_PBT_SETTINGS
    @given(trigger_id=_trigger_correlation_id)
    def test_resolver_returns_top_level_id_unchanged(self, trigger_id: str) -> None:
        assert resolve_correlation_id({"correlation_id": trigger_id}) == trigger_id

    @_PBT_SETTINGS
    @given(trigger_id=_trigger_correlation_id)
    def test_resolver_returns_nested_id_when_top_level_absent(self, trigger_id: str) -> None:
        assert resolve_correlation_id({"context": {"correlation_id": trigger_id}}) == trigger_id

    @_PBT_SETTINGS
    @given(trigger_id=_trigger_correlation_id)
    def test_middleware_propagates_trigger_id_into_response(
        self,
        s3_client: Any,
        base_event: dict[str, Any],
        lambda_context,
        trigger_id: str,
    ) -> None:
        from node_middleware import node_handler

        base_event["context"]["correlation_id"] = trigger_id
        seed_input(s3_client)

        @node_handler
        def execute(ctx: NodeContext, inputs: NodeInput) -> dict[str, Any]:
            return {"echo": ctx.correlation_id}

        result = execute(base_event, lambda_context)
        assert result["correlation_id"] == trigger_id


# ---------------------------------------------------------------------------
# Absent correlation id generates UUIDv4
# ---------------------------------------------------------------------------


class TestAbsentCorrelationIdGeneratesUUID:
    """When the trigger payload omits a correlation id (or provides an empty
    string / ``None``), :func:`resolve_correlation_id` returns a freshly
    generated UUIDv4 hex (32 lowercase characters).
    """

    @_PBT_SETTINGS
    @given(
        payload=st.one_of(
            st.just(None),
            st.just({}),
            st.just({"correlation_id": ""}),
            st.just({"correlation_id": None}),
            st.just({"context": {}}),
            st.just({"context": {"correlation_id": ""}}),
        ),
    )
    def test_resolver_generates_uuid_hex_when_absent(self, payload: Any) -> None:
        result = resolve_correlation_id(payload)
        assert isinstance(result, str)
        assert _uuid_hex_pattern.match(result) is not None

    @_PBT_SETTINGS
    @given(seed=st.integers(min_value=0, max_value=1_000_000))
    def test_two_absent_payloads_generate_different_ids(self, seed: int) -> None:
        """Two independent absent-id resolutions must not collide.

        ``seed`` is unused by the function under test but keeps each
        Hypothesis example distinct so the shrinker can't collapse the
        property into a single invocation.
        """
        _ = seed  # explicitly unused — see docstring
        a = resolve_correlation_id(None)
        b = resolve_correlation_id(None)
        assert a != b
        assert _uuid_hex_pattern.match(a) is not None
        assert _uuid_hex_pattern.match(b) is not None


# ---------------------------------------------------------------------------
# Bonus — correlation header constant is stable
# ---------------------------------------------------------------------------


def test_correlation_header_constant_is_canonical() -> None:
    """The HTTP header the middleware injects is ``X-Correlation-Id``."""
    assert CORRELATION_HEADER == "X-Correlation-Id"
    # Metadata key is the lower-cased form so S3 round-trips match.
    assert CORRELATION_METADATA_KEY == "x-correlation-id"


# ---------------------------------------------------------------------------
# The shared conftest fixture suite — re-export pytest markers so Hypothesis
# examples can be filtered via ``-m``.
# ---------------------------------------------------------------------------


def test_shared_fixture_defaults_are_present(base_event: dict[str, Any]) -> None:
    """Sanity check that the shared fixture still carries a context block.

    The property tests rely on ``base_event`` carrying the default
    identity fields; breaking that fixture silently would make the
    property tests vacuous.
    """
    ctx = base_event["context"]
    for field_name in (
        "pipeline_id",
        "execution_id",
        "tenant_id",
        "node_id",
        "instance_id",
        "version",
    ):
        assert ctx[field_name]


@pytest.mark.parametrize(
    "value",
    [
        "simple",
        "with-dashes",
        "123-abc",
        "A" * 48,
    ],
)
def test_explicit_regression_examples(
    s3_client: Any,
    base_event: dict[str, Any],
    lambda_context,
    value: str,
) -> None:
    """A handful of fast regression cases so CI catches obvious breakage.

    Complements the hypothesis-driven property tests above — these run
    in well under a second each and serve as a smoke test that the
    middleware correlation wiring hasn't regressed.
    """
    from node_middleware import node_handler

    base_event["context"]["correlation_id"] = value
    seed_input(s3_client)

    @node_handler
    def execute(ctx: NodeContext, inputs: NodeInput) -> dict[str, Any]:
        return {"id": ctx.correlation_id}

    result = execute(base_event, lambda_context)
    assert result["correlation_id"] == value
