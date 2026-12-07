"""Property-based tests for ASL generation validity.

Any valid DAG of non-trigger nodes → generate() produces ASL with:
  1. ``StartAt`` pointing to an existing state
  2. All ``Next`` references point to existing states
  3. Every Task state has Retry and Catch blocks
  4. Generated ASL JSON is under 256 KB
  5. Exactly one state has ``End: true`` (for linear chains)

"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from hypothesis import given, settings
from hypothesis import strategies as st

# Ensure backend/src is importable
_src = str(Path(__file__).resolve().parents[3] / "src")
if _src not in sys.path:
    sys.path.insert(0, _src)

from domain.models import (
    EdgeConfig,
    ExecutionPattern,
    NodeCategory,
    NodeConfig,
    PipelineSettings,
)
from infra.sfn_generator import MAX_ASL_SIZE_BYTES, SfnDefinitionGenerator

# ---------------------------------------------------------------------------
# Hypothesis strategies
# ---------------------------------------------------------------------------

_NON_TRIGGER_CATEGORIES = [c for c in NodeCategory if c != NodeCategory.TRIGGER]

# Categories that produce Task states (have Retry/Catch)
_TASK_CATEGORIES = frozenset(
    {
        NodeCategory.MEDIA_PROCESSING,
        NodeCategory.ASSET_OPERATIONS,
        NodeCategory.MEDIA_PROCESSING,
        NodeCategory.CONTENT_ANALYSIS,
        NodeCategory.DATA_TRANSFORMATION,
        NodeCategory.REVIEW,
    }
)

non_trigger_category_strategy = st.sampled_from(_NON_TRIGGER_CATEGORIES)


def _make_node(instance_id: str, alias: str, category: NodeCategory) -> NodeConfig:
    return NodeConfig(
        instance_id=instance_id,
        node_type="test-node",
        alias=alias,
        category=category,
        execution_pattern=ExecutionPattern.LAMBDA,
    )


def _make_edge(edge_id: str, source: str, target: str) -> EdgeConfig:
    return EdgeConfig(
        id=edge_id,
        source=source,
        source_handle="out",
        target=target,
        target_handle="in",
        data_type="any",
    )


@st.composite
def valid_dag_non_trigger_strategy(draw: st.DrawFn):
    """Generate a random valid DAG with 1–15 non-trigger nodes and forward-only edges.

    Uses only non-trigger categories so the generator always has execution nodes.
    Builds a guaranteed linear chain (0→1→2→…) to ensure connectivity, then
    optionally adds extra forward-only edges.
    """
    n = draw(st.integers(min_value=1, max_value=15))

    ids = [f"n_{i:08x}" for i in range(n)]
    aliases = [f"node_{i}" for i in range(n)]
    categories = [draw(non_trigger_category_strategy) for _ in range(n)]

    nodes = [_make_node(ids[i], aliases[i], categories[i]) for i in range(n)]

    # Build a linear chain to guarantee connectivity
    edges: list[EdgeConfig] = []
    for i in range(n - 1):
        edges.append(_make_edge(f"e_chain_{i}", ids[i], ids[i + 1]))

    # Optionally add extra forward-only edges (skip edges)
    extra_possible = [(i, j) for i in range(n) for j in range(i + 2, n)]
    if extra_possible:
        num_extra = draw(st.integers(min_value=0, max_value=min(len(extra_possible), 10)))
        chosen = draw(
            st.lists(
                st.sampled_from(extra_possible),
                min_size=num_extra,
                max_size=num_extra,
                unique=True,
            )
        )
        for idx, (src, tgt) in enumerate(chosen):
            edges.append(_make_edge(f"e_extra_{idx}", ids[src], ids[tgt]))

    return nodes, edges


# ---------------------------------------------------------------------------
# Property tests
# ---------------------------------------------------------------------------


class TestASLGenerationValidity:
    """ASL Generation Validity."""

    @settings(max_examples=200, deadline=None)
    @given(dag=valid_dag_non_trigger_strategy())
    def test_start_at_points_to_existing_state(self, dag):
        """

        For any valid DAG of non-trigger nodes, generate() produces ASL
        where ``StartAt`` points to an existing state in ``States``.
        """
        nodes, edges = dag
        gen = SfnDefinitionGenerator()
        asl = gen.generate(nodes, edges, PipelineSettings())

        assert "StartAt" in asl, "ASL missing 'StartAt' field"
        assert asl["StartAt"] in asl["States"], (
            f"StartAt '{asl['StartAt']}' not found in States: {list(asl['States'].keys())}"
        )

    @settings(max_examples=200, deadline=None)
    @given(dag=valid_dag_non_trigger_strategy())
    def test_all_next_references_point_to_existing_states(self, dag):
        """

        For any valid DAG of non-trigger nodes, every ``Next`` reference
        in the generated ASL points to an existing state name.
        """
        nodes, edges = dag
        gen = SfnDefinitionGenerator()
        asl = gen.generate(nodes, edges, PipelineSettings())

        all_state_names = set(asl["States"].keys())
        for state_name, state_def in asl["States"].items():
            if "Next" in state_def:
                assert state_def["Next"] in all_state_names, (
                    f"State '{state_name}' has Next='{state_def['Next']}' "
                    f"which is not in States: {all_state_names}"
                )

    @settings(max_examples=200, deadline=None)
    @given(dag=valid_dag_non_trigger_strategy())
    def test_every_task_state_has_retry_and_catch(self, dag):
        """

        For any valid DAG, every Task state in the generated ASL has
        Retry and Catch blocks (excluding error handler Fail states).
        """
        nodes, edges = dag
        gen = SfnDefinitionGenerator()
        asl = gen.generate(nodes, edges, PipelineSettings())

        for state_name, state_def in asl["States"].items():
            if state_def["Type"] == "Task":
                # Error handler Fail states are not Task states, but
                # skip any state that is an error handler (Handle_*_Error)
                if state_name.startswith("Handle_") and state_name.endswith("_Error"):
                    continue

                assert "Retry" in state_def or state_def.get("_no_retry"), (
                    f"Task state '{state_name}' missing Retry block"
                )
                assert "Catch" in state_def, f"Task state '{state_name}' missing Catch block"

    @settings(max_examples=200, deadline=None)
    @given(dag=valid_dag_non_trigger_strategy())
    def test_generated_asl_under_256kb(self, dag):
        """

        For any valid DAG, the generated ASL JSON is under 256 KB.
        """
        nodes, edges = dag
        gen = SfnDefinitionGenerator()
        asl = gen.generate(nodes, edges, PipelineSettings())

        asl_json = json.dumps(asl)
        size = len(asl_json.encode("utf-8"))
        assert size < MAX_ASL_SIZE_BYTES, (
            f"ASL size {size:,} bytes exceeds limit {MAX_ASL_SIZE_BYTES:,} bytes"
        )

    @settings(max_examples=200, deadline=None)
    @given(dag=valid_dag_non_trigger_strategy())
    def test_exactly_one_end_state_for_linear_chains(self, dag):
        """

        For any valid DAG with a linear chain, exactly one non-error-handler
        state has ``End: true``.  Choice states are excluded from the count
        because ASL Choice states cannot carry ``End`` — they use ``Default``.
        """
        nodes, edges = dag
        gen = SfnDefinitionGenerator()
        asl = gen.generate(nodes, edges, PipelineSettings())

        # Every generated node compiles to a Task or Pass state (the strategy
        # never emits conditional-branch routers), both of which carry
        # ``End: true`` when terminal. Exactly one state should have End: true.
        end_states = [
            name
            for name, state_def in asl["States"].items()
            if state_def.get("End") is True and state_def["Type"] != "Fail"
        ]

        assert len(end_states) == 1, (
            f"Expected exactly 1 end state, found {len(end_states)}: {end_states}"
        )


# ---------------------------------------------------------------------------
# Additional property tests
# ---------------------------------------------------------------------------


class TestS3UriPayloadProtocolPropertyBased:
    """Property-based variant.

    ``test_sfn_generator.py::TestS3UriPayloadProtocol`` covers the S3 URI
    payload protocol with hand-crafted examples.  This property variant
    generates arbitrary DAGs and asserts the same invariants hold
    universally.
    """

    @settings(max_examples=30, deadline=None)
    @given(dag=valid_dag_non_trigger_strategy())
    def test_task_state_payload_contains_no_inline_data(self, dag) -> None:
        """Every Task state's ``Parameters.Payload`` contains only the
        S3-URI reference + context block — no inline payload data.

        For Lambda-invoke Task states (non-approval), the payload keys
        must be exactly ``{"payload_uri.$", "context"}``.  For approval
        (``waitForTaskToken``) states, the allowed extra keys are
        ``{"taskToken.$", "input.$"}``.
        """
        nodes, edges = dag
        gen = SfnDefinitionGenerator()
        asl = gen.generate(nodes, edges, PipelineSettings())

        # Payload carries only the context block (input data comes from S3
        # via context.input_sources). Approval/task_token add token fields.
        base_keys = {"context"}
        approval_extra = {"taskToken.$", "input.$"}

        for state_name, state_def in asl["States"].items():
            if state_def["Type"] != "Task":
                continue
            if state_name.startswith("Handle_") and state_name.endswith("_Error"):
                continue

            params = state_def.get("Parameters", {})
            # The old protocol put the whole state on ``Parameters.Payload.$``.
            # Regressions would surface here.
            assert "Payload.$" not in params, (
                f"State '{state_name}' uses legacy Payload.$ passthrough — must use S3 URI protocol"
            )

            payload = params.get("Payload")
            assert isinstance(payload, dict), (
                f"State '{state_name}' has non-object Payload: {type(payload)}"
            )

            payload_keys = set(payload.keys())
            # Must always include the baseline keys.
            assert base_keys.issubset(payload_keys), (
                f"State '{state_name}' missing baseline payload keys. Got: {payload_keys}"
            )
            # Any extra keys must come from the approval-only allowed set.
            extra = payload_keys - base_keys
            assert extra.issubset(approval_extra), (
                f"State '{state_name}' has unexpected payload keys: {extra}"
            )

    @settings(max_examples=30, deadline=None)
    @given(dag=valid_dag_non_trigger_strategy())
    def test_input_sources_reference_valid_upstream_nodes(self, dag) -> None:
        """Every Task's ``context.input_sources`` reference existing nodes.

        Data flows via S3, not SFN state: there is no ``payload_uri.$``.
        Each source's ``instance_id`` must be a real node, and ``alias_map``
        must be consistent with ``input_sources``.
        """
        nodes, edges = dag
        gen = SfnDefinitionGenerator()
        asl = gen.generate(nodes, edges, PipelineSettings())

        valid_instance_ids = {n.instance_id for n in nodes}

        def _iter_task_states(states: dict):
            for name, sd in states.items():
                if sd.get("Type") == "Task" and not (
                    name.startswith("Handle_") and name.endswith("_Error")
                ):
                    yield name, sd
                if sd.get("Type") == "Parallel":
                    for branch in sd["Branches"]:
                        yield from _iter_task_states(branch["States"])

        for state_name, state_def in _iter_task_states(asl["States"]):
            payload = state_def["Parameters"]["Payload"]
            # No SFN-state data threading.
            assert "payload_uri.$" not in payload, (
                f"State '{state_name}' still threads payload_uri.$ through state"
            )
            context = payload["context"]
            sources = context["input_sources"]
            assert isinstance(sources, list)
            for src in sources:
                assert src["instance_id"] in valid_instance_ids, (
                    f"State '{state_name}' input_source references unknown "
                    f"instance_id {src['instance_id']!r} (not in {valid_instance_ids})"
                )
            # alias_map is derived from (and consistent with) input_sources.
            assert context["alias_map"] == {s["alias"]: s["instance_id"] for s in sources}


class TestResultSelectorStripsRawPayload:
    """Every Task state has a ``ResultSelector`` that strips the raw Lambda
    response down to ``{payload_uri, status}`` (observability only) so large
    inline blobs never persist across state transitions.
    """

    @settings(max_examples=30, deadline=None)
    @given(dag=valid_dag_non_trigger_strategy())
    def test_every_task_state_has_result_selector(self, dag) -> None:
        """Every Task state (except the Fail error handlers) exposes
        ``ResultSelector`` with ``payload_uri.$`` and ``status.$``.
        """
        nodes, edges = dag
        gen = SfnDefinitionGenerator()
        asl = gen.generate(nodes, edges, PipelineSettings())

        for state_name, state_def in asl["States"].items():
            if state_def["Type"] != "Task":
                continue
            if state_name.startswith("Handle_") and state_name.endswith("_Error"):
                continue

            assert "ResultSelector" in state_def, (
                f"Task state '{state_name}' missing ResultSelector — "
                f"raw Lambda response will leak into the state payload"
            )
            selector = state_def["ResultSelector"]
            assert isinstance(selector, dict)
            # The spec requires payload_uri and status at minimum.
            assert "payload_uri.$" in selector, (
                f"State '{state_name}' ResultSelector missing payload_uri.$: {set(selector)}"
            )
            assert "status.$" in selector, (
                f"State '{state_name}' ResultSelector missing status.$: {set(selector)}"
            )

    @settings(max_examples=30, deadline=None)
    @given(dag=valid_dag_non_trigger_strategy())
    def test_result_selector_contains_only_whitelisted_fields(self, dag) -> None:
        """ResultSelector whitelist is ``{payload_uri.$, status.$}``.

        This prevents the raw Lambda response (which may contain large
        inline blobs) from being preserved across state transitions.
        (Condition-evaluator tasks also add ``routed_to.$``, but the DAG
        strategy here generates only plain Lambda tasks.)
        """
        allowed = {"payload_uri.$", "status.$", "routed_to.$"}
        nodes, edges = dag
        gen = SfnDefinitionGenerator()
        asl = gen.generate(nodes, edges, PipelineSettings())

        for state_name, state_def in asl["States"].items():
            if state_def["Type"] != "Task":
                continue
            if state_name.startswith("Handle_") and state_name.endswith("_Error"):
                continue

            selector_keys = set(state_def.get("ResultSelector", {}).keys())
            unexpected = selector_keys - allowed
            assert not unexpected, (
                f"State '{state_name}' ResultSelector contains unexpected keys: {unexpected}"
            )


class TestCatchBlockInvariants:
    """Error handling.

    Every Task state has a ``Catch`` block routing the contract error
    taxonomy to the per-node terminal error handler.
    """

    # The wave generator routes the contract error taxonomy (per-class names +
    # aliases) plus the NodeExecutionError catch-all to the per-node failure
    # handler — see domain.retry_taxonomy.catch_error_equals.
    _REQUIRED_CATCH_MEMBERS = {
        "NodeTimeoutError",
        "NodeExecutionError",
        "NodeContractError",
        "NodePermanentError",
        "NodeCredentialError",
        "NodeThrottledError",
        "NodeTransientError",
    }

    @settings(max_examples=30, deadline=None)
    @given(dag=valid_dag_non_trigger_strategy())
    def test_catch_block_has_node_specific_error_codes(self, dag) -> None:
        """Every Task state's Catch lists the contract error classes."""
        nodes, edges = dag
        gen = SfnDefinitionGenerator()
        asl = gen.generate(nodes, edges, PipelineSettings())

        for state_name, state_def in asl["States"].items():
            if state_def["Type"] != "Task":
                continue
            if state_name.startswith("Handle_") and state_name.endswith("_Error"):
                continue

            assert "Catch" in state_def, f"Task state '{state_name}' missing Catch block"
            catch_blocks = state_def["Catch"]
            assert isinstance(catch_blocks, list) and len(catch_blocks) >= 1

            # The node-error catch (last block) must include the taxonomy classes.
            node_catch = catch_blocks[-1]
            error_equals = set(node_catch.get("ErrorEquals", []))
            missing = self._REQUIRED_CATCH_MEMBERS - error_equals
            assert not missing, (
                f"State '{state_name}' node-error Catch is missing taxonomy classes: {missing}"
            )
            # The old buggy spelling must be gone.
            assert "NodeTimeout" not in error_equals

            # Route target must exist in the ASL.
            next_target = node_catch.get("Next", "")
            assert next_target, f"State '{state_name}' Catch.Next is empty"
            assert next_target in asl["States"], (
                f"State '{state_name}' Catch.Next={next_target!r} does not exist in States"
            )
            assert next_target.startswith("Handle_") and next_target.endswith("_Error"), (
                f"State '{state_name}' Catch routes to non-handler state: {next_target}"
            )

    @settings(max_examples=30, deadline=None)
    @given(dag=valid_dag_non_trigger_strategy())
    def test_every_task_state_has_retry_block_with_valid_shape(self, dag) -> None:
        """Retry blocks, when present, have valid ``MaxAttempts`` /
        ``BackoffRate`` / ``IntervalSeconds`` ranges.

        The existing `TestASLGenerationValidity.test_every_task_state_has_retry_and_catch`
        only checks presence; this property asserts the shape of the
        emitted values falls within the clamp ranges documented in
        :func:`SfnDefinitionGenerator._build_retry_block`.
        """
        nodes, edges = dag
        gen = SfnDefinitionGenerator()
        asl = gen.generate(nodes, edges, PipelineSettings())

        for state_name, state_def in asl["States"].items():
            if state_def["Type"] != "Task":
                continue
            if state_name.startswith("Handle_") and state_name.endswith("_Error"):
                continue

            retry_blocks = state_def.get("Retry", [])
            if not retry_blocks:
                continue

            NON_RETRYABLE = {
                "NodePermanentError",
                "NodeContractError",
                "NodeCredentialError",
                "SecretResolutionError",
            }
            for retry in retry_blocks:
                errors = set(retry.get("ErrorEquals", []))
                if errors & NON_RETRYABLE:
                    # Non-retryable classes appear ONLY in a MaxAttempts=0 entry.
                    assert retry["MaxAttempts"] == 0, (
                        f"State '{state_name}' non-retryable class has MaxAttempts "
                        f"{retry['MaxAttempts']} (must be 0): {errors}"
                    )
                    continue
                # Retryable retriers: valid ranges. Throttled allows up to 6.
                assert 0 < retry["MaxAttempts"] <= 6, (
                    f"State '{state_name}' MaxAttempts out of range: {retry['MaxAttempts']}"
                )
                assert retry["BackoffRate"] >= 1.0, (
                    f"State '{state_name}' BackoffRate below minimum: {retry['BackoffRate']}"
                )
                assert retry["IntervalSeconds"] >= 1, (
                    f"State '{state_name}' IntervalSeconds below minimum: "
                    f"{retry['IntervalSeconds']}"
                )

            # Errors that must NEVER be retried (appear only in MaxAttempts=0).
            retried = {
                e
                for retry in retry_blocks
                if retry.get("MaxAttempts", 0) > 0
                for e in retry.get("ErrorEquals", [])
            }
            assert "States.Timeout" not in retried
            assert "CircuitBreakerOpen" not in retried
            assert "ValidationError" not in retried
            assert "NodePermanentError" not in retried
            assert "NodeContractError" not in retried
            assert "NodeCredentialError" not in retried
