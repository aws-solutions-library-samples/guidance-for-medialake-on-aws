"""CB-9: End-to-end integration test — conditional-branch validate + compile + routing.

Builds a realistic *media-routing* pipeline:

    trigger (TRIGGER)
        → ingest (ACTION / lambda)
            → media_router (CONDITION / lambda)
                → branch_video  ─→ process_video (ACTION)
                → branch_audio  ─→ process_audio (ACTION)
                → branch_doc    ─→ process_document (ACTION)
                → default       ─→ process_unknown (ACTION)

The test exercises the full path from graph validation through ASL generation
without requiring an AWS deployment:

1. ``validate_graph`` → zero errors for a valid 3-branch + default pipeline.
2. ``validate_graph`` → PIPE_012 when the ``default`` outgoing edge is absent.
3. ``SfnDefinitionGenerator.generate`` → correct ASL:
   - evaluator Task state has ``Next == "{name}__choice"``
     and ``ResultSelector["routed_to.$"] == "$.Payload.routed_to"``.
   - ``{name}__choice`` Choice has a ``StringEquals`` rule per branch pointing
     to the correct downstream state.
   - ``Default`` points to the ``process_unknown`` (default branch target).
4. ``PipelineProvisioner.create_sfn_state_machine`` → accepts the generated
   definition (boto3 mocked; validates that the call is issued with a
   well-formed ``definition`` string).

CB-9: end-to-end wire-up + verification
"""

from __future__ import annotations

import json
from unittest.mock import MagicMock

import pytest
from domain.conditional_branch import BranchRule, ConditionalBranchConfig, Operator
from domain.models import (
    EdgeConfig,
    ExecutionPattern,
    NodeCategory,
    NodeConfig,
    PipelineSettings,
)
from domain.validation import validate_graph
from infra.provisioner import PipelineProvisioner
from infra.sfn_generator import SfnDefinitionGenerator

# ---------------------------------------------------------------------------
# Helpers — mirror style of test_sfn_condition_branch.py
# ---------------------------------------------------------------------------


def _node(
    instance_id: str,
    alias: str,
    category: NodeCategory = NodeCategory.MEDIA_PROCESSING,
    execution_pattern: ExecutionPattern = ExecutionPattern.LAMBDA,
    configuration: dict | None = None,
    node_type: str = "test-node",
) -> NodeConfig:
    return NodeConfig(
        instance_id=instance_id,
        node_type=node_type,
        alias=alias,
        category=category,
        execution_pattern=execution_pattern,
        retry_policy=None,
        configuration=configuration or {},
    )


def _edge(
    source: str,
    target: str,
    source_handle: str = "",
    target_handle: str = "in",
    data_type: str = "any",
    edge_id: str = "",
) -> EdgeConfig:
    return EdgeConfig(
        id=edge_id or f"{source}-{source_handle or 'out'}->{target}",
        source=source,
        source_handle=source_handle,
        target=target,
        target_handle=target_handle,
        data_type=data_type,
    )


def _settings() -> PipelineSettings:
    return PipelineSettings()


# ---------------------------------------------------------------------------
# Realistic media-routing pipeline fixture
#
# trigger → ingest → media_router(CONDITION+LAMBDA) → {process_video,
#                                                       process_audio,
#                                                       process_document,
#                                                       process_unknown(default)}
#
# Branch ids: "video", "audio", "document" (plus implicit "default")
# Operators:  eq(media_type=="video"), startsWith(media_type, "audio/"),
#             eq(media_type=="application/pdf")
# ---------------------------------------------------------------------------


def _make_media_routing_pipeline(
    connect_default: bool = True,
) -> tuple[list[NodeConfig], list[EdgeConfig], dict]:
    """Build the full media-routing fixture.

    Args:
        connect_default: when False the default edge is omitted so
            validate_graph should emit PIPE_012.

    Returns:
        (nodes, edges, lambda_arns)
    """
    branches = [
        BranchRule(
            id="video",
            label="Video",
            field="media_type",
            operator=Operator.EQ,
            value="video/mp4",
        ),
        BranchRule(
            id="audio",
            label="Audio",
            field="media_type",
            operator=Operator.STARTS_WITH,
            value="audio/",
        ),
        BranchRule(
            id="document",
            label="Document",
            field="media_type",
            operator=Operator.EQ,
            value="application/pdf",
        ),
    ]
    cb_config = ConditionalBranchConfig(branches=branches)

    trigger = _node(
        "n_trigger",
        "trigger",
        category=NodeCategory.TRIGGER,
        node_type="eventbridge-trigger",
    )
    ingest = _node("n_ingest", "ingest")
    media_router = _node(
        "n_router",
        "media_router",
        category=NodeCategory.FLOW,
        execution_pattern=ExecutionPattern.LAMBDA,
        configuration=cb_config.model_dump(),
        node_type="conditional-branch",
    )
    process_video = _node("n_video", "process_video")
    process_audio = _node("n_audio", "process_audio")
    process_document = _node("n_doc", "process_document")
    process_unknown = _node("n_unknown", "process_unknown")  # default branch target

    nodes = [
        trigger,
        ingest,
        media_router,
        process_video,
        process_audio,
        process_document,
        process_unknown,
    ]

    edges = [
        _edge("n_trigger", "n_ingest"),  # trigger → ingest
        _edge("n_ingest", "n_router"),  # ingest → router (linear)
        _edge("n_router", "n_video", source_handle="branch_video"),  # branch: video
        _edge("n_router", "n_audio", source_handle="branch_audio"),  # branch: audio
        _edge("n_router", "n_doc", source_handle="branch_document"),  # branch: document
    ]
    if connect_default:
        edges.append(_edge("n_router", "n_unknown", source_handle="default"))  # default branch

    lambda_arns = {
        "ingest": "arn:aws:lambda:us-east-1:111111111111:function:ingest",
        "media_router": "arn:aws:lambda:us-east-1:111111111111:function:media-router",
        "process_video": "arn:aws:lambda:us-east-1:111111111111:function:process-video",
        "process_audio": "arn:aws:lambda:us-east-1:111111111111:function:process-audio",
        "process_document": "arn:aws:lambda:us-east-1:111111111111:function:process-document",
        "process_unknown": "arn:aws:lambda:us-east-1:111111111111:function:process-unknown",
    }

    return nodes, edges, lambda_arns


def _compile(
    nodes: list[NodeConfig],
    edges: list[EdgeConfig],
    lambda_arns: dict | None = None,
) -> dict:
    gen = SfnDefinitionGenerator()
    return gen.generate(nodes, edges, _settings(), lambda_arns=lambda_arns or {})


# ---------------------------------------------------------------------------
# Test suite
# ---------------------------------------------------------------------------


class TestConditionalBranchE2EValidation:
    """CB-9 part 1: validate_graph for the full media-routing pipeline."""

    def test_valid_pipeline_has_no_validation_errors(self) -> None:
        """A correctly wired 3-branch + default pipeline passes with zero errors."""
        nodes, edges, _ = _make_media_routing_pipeline(connect_default=True)
        result = validate_graph(nodes, edges)
        assert result.is_valid, (
            f"Expected zero validation errors; got: {[f'{e.code}: {e.message}' for e in result.errors]}"
        )

    def test_pipe_012_fires_when_default_edge_missing(self) -> None:
        """PIPE_012 is emitted when the mandatory 'default' handle has no outgoing edge."""
        nodes, edges, _ = _make_media_routing_pipeline(connect_default=False)
        result = validate_graph(nodes, edges)
        assert not result.is_valid, "Expected at least one validation error"
        codes = [e.code for e in result.errors]
        assert "PIPE_012" in codes, f"Expected PIPE_012 in error codes but got: {codes}"


class TestConditionalBranchE2ECompile:
    """CB-9 part 2: ASL compilation for the full media-routing pipeline."""

    # Compile once per class for performance (fixture is deterministic)
    @pytest.fixture(scope="class")
    def asl(self) -> dict:
        nodes, edges, arns = _make_media_routing_pipeline(connect_default=True)
        return _compile(nodes, edges, arns)

    # ------------------------------------------------------------------
    # Evaluator Task state
    # ------------------------------------------------------------------

    def test_evaluator_task_state_exists(self, asl: dict) -> None:
        """The evaluator Task state 'media_router' must be in the ASL States."""
        assert "media_router" in asl["States"], (
            "Evaluator Task state 'media_router' missing from ASL States"
        )

    def test_evaluator_task_type(self, asl: dict) -> None:
        assert asl["States"]["media_router"]["Type"] == "Task"

    def test_evaluator_task_next_points_to_choice(self, asl: dict) -> None:
        """Evaluator Task 'Next' must be 'media_router__choice', NOT a branch target."""
        task = asl["States"]["media_router"]
        assert "Next" in task, "Evaluator Task must have a Next key (not End)"
        assert task["Next"] == "media_router__choice"

    def test_evaluator_task_result_selector_has_routed_to(self, asl: dict) -> None:
        """ResultSelector must contain 'routed_to.$': '$.Payload.routed_to'."""
        rs = asl["States"]["media_router"]["ResultSelector"]
        assert "routed_to.$" in rs, "ResultSelector must include routed_to.$"
        assert rs["routed_to.$"] == "$.Payload.routed_to"

    def test_evaluator_task_result_path(self, asl: dict) -> None:
        """ResultPath must store output at '$.nodes.n_router'."""
        assert asl["States"]["media_router"]["ResultPath"] == "$.nodes.n_router"

    def test_evaluator_task_uses_correct_lambda_arn(self, asl: dict) -> None:
        """Task must use the lambda ARN mapped to alias 'media_router'."""
        params = asl["States"]["media_router"]["Parameters"]
        assert (
            params["FunctionName"] == "arn:aws:lambda:us-east-1:111111111111:function:media-router"
        )

    def test_evaluator_task_input_sources_from_ingest(self, asl: dict) -> None:
        """Payload context.input_sources must reference the ingest node."""
        payload = asl["States"]["media_router"]["Parameters"]["Payload"]
        assert "payload_uri.$" not in payload
        context = payload["context"]
        assert [s["instance_id"] for s in context["input_sources"]] == ["n_ingest"]
        assert context["alias_map"] == {"ingest": "n_ingest"}

    def test_evaluator_task_not_end(self, asl: dict) -> None:
        """Evaluator Task must NOT have 'End: True'."""
        task = asl["States"]["media_router"]
        assert task.get("End") is not True

    # ------------------------------------------------------------------
    # Choice state
    # ------------------------------------------------------------------

    def test_choice_state_exists(self, asl: dict) -> None:
        """The Choice state 'media_router__choice' must be present."""
        assert "media_router__choice" in asl["States"], (
            "Choice state 'media_router__choice' missing from ASL States"
        )

    def test_choice_state_type(self, asl: dict) -> None:
        assert asl["States"]["media_router__choice"]["Type"] == "Choice"

    def test_choice_has_three_branch_rules(self, asl: dict) -> None:
        """Choice must contain exactly 3 StringEquals rules (one per branch id)."""
        choice = asl["States"]["media_router__choice"]
        assert len(choice["Choices"]) == 3, f"Expected 3 branch rules; got {len(choice['Choices'])}"

    def test_choice_variable_references_routed_to(self, asl: dict) -> None:
        """Each rule's Variable must be '$.nodes.n_router.routed_to'."""
        choice = asl["States"]["media_router__choice"]
        for rule in choice["Choices"]:
            assert rule["Variable"] == "$.nodes.n_router.routed_to", (
                f"Rule has wrong Variable: {rule['Variable']}"
            )

    def test_choice_rules_use_string_equals(self, asl: dict) -> None:
        """Each rule must use the StringEquals operator key."""
        choice = asl["States"]["media_router__choice"]
        for rule in choice["Choices"]:
            assert "StringEquals" in rule, f"Rule missing StringEquals: {rule}"

    def test_branch_video_routes_to_process_video(self, asl: dict) -> None:
        """'branch_video' handle → process_video state."""
        choice = asl["States"]["media_router__choice"]
        rule_map = {r["StringEquals"]: r["Next"] for r in choice["Choices"]}
        assert "branch_video" in rule_map, "branch_video rule missing from Choice"
        assert rule_map["branch_video"] == "process_video"

    def test_branch_audio_routes_to_process_audio(self, asl: dict) -> None:
        """'branch_audio' handle → process_audio state."""
        choice = asl["States"]["media_router__choice"]
        rule_map = {r["StringEquals"]: r["Next"] for r in choice["Choices"]}
        assert "branch_audio" in rule_map, "branch_audio rule missing from Choice"
        assert rule_map["branch_audio"] == "process_audio"

    def test_branch_document_routes_to_process_document(self, asl: dict) -> None:
        """'branch_document' handle → process_document state."""
        choice = asl["States"]["media_router__choice"]
        rule_map = {r["StringEquals"]: r["Next"] for r in choice["Choices"]}
        assert "branch_document" in rule_map, "branch_document rule missing from Choice"
        assert rule_map["branch_document"] == "process_document"

    def test_choice_default_routes_to_process_unknown(self, asl: dict) -> None:
        """'default' handle → process_unknown via Choice Default key."""
        choice = asl["States"]["media_router__choice"]
        assert "Default" in choice, "Choice must have a 'Default' key for the default handle"
        assert choice["Default"] == "process_unknown"

    def test_default_handle_absent_from_choices_list(self, asl: dict) -> None:
        """The 'default' handle must be the Choice Default, NOT a Choices rule."""
        choice = asl["States"]["media_router__choice"]
        handles_in_rules = [r["StringEquals"] for r in choice["Choices"]]
        assert "default" not in handles_in_rules, (
            "'default' must not appear as a StringEquals rule (should be Default key)"
        )

    def test_choice_has_no_next_key(self, asl: dict) -> None:
        """ASL Choice states must not have a top-level Next key."""
        choice = asl["States"]["media_router__choice"]
        assert "Next" not in choice

    def test_choice_has_no_end_key(self, asl: dict) -> None:
        """ASL Choice states must not have an End key."""
        choice = asl["States"]["media_router__choice"]
        assert "End" not in choice

    # ------------------------------------------------------------------
    # Pipeline topology
    # ------------------------------------------------------------------

    def test_start_at_is_ingest(self, asl: dict) -> None:
        """StartAt must be 'ingest' (first non-trigger node)."""
        assert asl["StartAt"] == "ingest"

    def test_ingest_next_is_media_router_task(self, asl: dict) -> None:
        """Predecessor 'ingest' Next must point at 'media_router' (Task), not Choice."""
        assert asl["States"]["ingest"]["Next"] == "media_router"

    def test_all_downstream_states_present(self, asl: dict) -> None:
        """All 4 downstream processing states must appear in the States dict."""
        for state_name in ("process_video", "process_audio", "process_document", "process_unknown"):
            assert state_name in asl["States"], f"Missing state '{state_name}'"

    def test_error_handler_generated_for_router(self, asl: dict) -> None:
        """Handle_n_router_Error Fail state must be emitted for the condition node."""
        assert "Handle_n_router_Error" in asl["States"]
        assert asl["States"]["Handle_n_router_Error"]["Type"] == "Fail"

    def test_asl_is_valid_json_serialisable(self, asl: dict) -> None:
        """The generated ASL must round-trip through JSON without error."""
        serialised = json.dumps(asl)
        parsed = json.loads(serialised)
        assert parsed["StartAt"] == asl["StartAt"]

    def test_asl_within_256kb_size_limit(self, asl: dict) -> None:
        """The media-routing pipeline ASL must be well within the 256 KB limit."""
        size_bytes = len(json.dumps(asl).encode("utf-8"))
        assert size_bytes < 256 * 1024, f"ASL unexpectedly large: {size_bytes} bytes"


class TestConditionalBranchE2EProvisioner:
    """CB-9 part 3: PipelineProvisioner.create_sfn_state_machine accepts the ASL.

    boto3 is fully mocked — this tests that the generated definition is accepted
    by the provisioner without a live AWS deployment.
    """

    def _make_provisioner(self) -> PipelineProvisioner:
        sfn_mock = MagicMock()
        sfn_mock.create_state_machine.return_value = {
            "stateMachineArn": "arn:aws:states:us-east-1:111111111111:stateMachine:mlake-dev-media-route-pipe"
        }
        return PipelineProvisioner(
            region="us-east-1",
            account_id="111111111111",
            sfn_client=sfn_mock,
            lambda_client=MagicMock(),
            iam_client=MagicMock(),
            sqs_client=MagicMock(),
            events_client=MagicMock(),
            s3_client=MagicMock(),
            permissions_boundary_arn="arn:aws:iam::111111111111:policy/boundary",
            resource_prefix="mlake",
            environment="dev",
        )

    def test_create_sfn_accepts_conditional_branch_asl(self) -> None:
        """create_sfn_state_machine must call boto3 with a valid JSON definition."""
        nodes, edges, arns = _make_media_routing_pipeline(connect_default=True)
        asl = _compile(nodes, edges, arns)

        provisioner = self._make_provisioner()
        returned_arn = provisioner.create_sfn_state_machine(
            pipeline_id="pipe-media-route-001",
            asl_definition=asl,
            role_arn="arn:aws:iam::111111111111:role/sfn-role",
        )

        # Provisioner should have called boto3 with the serialised ASL
        sfn_mock = provisioner._sfn
        sfn_mock.create_state_machine.assert_called_once()
        call_kwargs = sfn_mock.create_state_machine.call_args.kwargs
        assert "definition" in call_kwargs, "create_state_machine must receive 'definition'"

        # definition must be JSON-parseable and contain the Choice state
        parsed_def = json.loads(call_kwargs["definition"])
        assert "media_router__choice" in parsed_def["States"], (
            "Serialised definition must include the 'media_router__choice' Choice state"
        )
        assert parsed_def["States"]["media_router__choice"]["Type"] == "Choice"

        # Returned ARN must match the mock response
        assert (
            returned_arn
            == "arn:aws:states:us-east-1:111111111111:stateMachine:mlake-dev-media-route-pipe"
        )

    def test_provisioner_sfn_definition_is_valid_json_string(self) -> None:
        """The definition string passed to SFN must be valid JSON."""
        nodes, edges, arns = _make_media_routing_pipeline(connect_default=True)
        asl = _compile(nodes, edges, arns)

        provisioner = self._make_provisioner()
        provisioner.create_sfn_state_machine(
            pipeline_id="pipe-json-check-001",
            asl_definition=asl,
            role_arn="arn:aws:iam::111111111111:role/sfn-role",
        )

        sfn_mock = provisioner._sfn
        call_kwargs = sfn_mock.create_state_machine.call_args.kwargs
        definition_str = call_kwargs["definition"]

        # Must be a string (not a dict) when passed to SFN
        assert isinstance(definition_str, str), "definition must be serialised to a string"
        # And it must be valid JSON
        parsed = json.loads(definition_str)
        assert parsed["StartAt"] == "ingest"
