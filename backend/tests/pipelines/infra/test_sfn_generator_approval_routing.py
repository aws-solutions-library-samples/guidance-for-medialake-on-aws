"""Tests for SFN Generator HUMAN_APPROVAL decision routing.

A ``HUMAN_APPROVAL`` node wired with decision-verb handles compiles to a
``.waitForTaskToken`` Task plus a downstream Choice router keyed on
``$.nodes.{id}.decision`` (the canonical lowercase aggregate verb).
Routing supports approve / reject / changes / timeout plus a
``partially_approved`` path that defaults to the reject path when unmapped.
The approval heartbeat timeout is SLA + 1h when an SLA is configured.
``waitForCompletion=false`` compiles to a plain Task (create and
continue).
"""

from __future__ import annotations

from domain.models import (
    EdgeConfig,
    ExecutionPattern,
    NodeCategory,
    NodeConfig,
    PipelineSettings,
)
from infra.sfn_generator import SfnDefinitionGenerator

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _approval_node(
    instance_id: str = "n_review",
    alias: str = "review",
    configuration: dict | None = None,
) -> NodeConfig:
    return NodeConfig(
        instance_id=instance_id,
        node_type="human-review",
        alias=alias,
        category=NodeCategory.REVIEW,
        execution_pattern=ExecutionPattern.HUMAN_APPROVAL,
        configuration=configuration or {},
    )


def _node(
    instance_id: str,
    alias: str,
    category: NodeCategory = NodeCategory.ASSET_OPERATIONS,
) -> NodeConfig:
    return NodeConfig(
        instance_id=instance_id,
        node_type="test-node",
        alias=alias,
        category=category,
        execution_pattern=ExecutionPattern.LAMBDA,
        configuration={},
    )


def _edge(source: str, target: str, source_handle: str = "out") -> EdgeConfig:
    return EdgeConfig(
        id=f"{source}-{source_handle}->{target}",
        source=source,
        source_handle=source_handle,
        target=target,
        target_handle="in",
        data_type="any",
    )


def _settings() -> PipelineSettings:
    return PipelineSettings()


def _generate(nodes, edges, lambda_arns=None) -> dict:
    gen = SfnDefinitionGenerator()
    return gen.generate(nodes, edges, _settings(), lambda_arns=lambda_arns or {})


# ---------------------------------------------------------------------------
# Task + Choice emission
# ---------------------------------------------------------------------------


class TestApprovalDecisionRouting:
    def _pipeline(self):
        """review --approve--> publish; --reject--> quarantine."""
        nodes = [
            _approval_node(),
            _node("n_pub", "publish"),
            _node("n_quar", "quarantine"),
        ]
        edges = [
            _edge("n_review", "n_pub", "approve"),
            _edge("n_review", "n_quar", "reject"),
        ]
        return nodes, edges

    def test_approval_emits_wait_for_task_token_task(self):
        nodes, edges = self._pipeline()
        asl = _generate(nodes, edges)
        state = asl["States"]["review"]
        assert state["Type"] == "Task"
        assert state["Resource"] == "arn:aws:states:::lambda:invoke.waitForTaskToken"
        assert state["Parameters"]["Payload"]["taskToken.$"] == "$$.Task.Token"

    def test_approval_task_next_is_choice_router(self):
        nodes, edges = self._pipeline()
        asl = _generate(nodes, edges)
        assert asl["States"]["review"]["Next"] == "review__decision"
        assert asl["States"]["review__decision"]["Type"] == "Choice"

    def test_result_selector_lifts_decision(self):
        nodes, edges = self._pipeline()
        asl = _generate(nodes, edges)
        assert asl["States"]["review"]["ResultSelector"] == {"decision.$": "$.decision"}

    def test_choice_routes_on_decision_variable(self):
        nodes, edges = self._pipeline()
        asl = _generate(nodes, edges)
        choices = asl["States"]["review__decision"]["Choices"]
        by_decision = {c["StringEquals"]: c["Next"] for c in choices}
        assert by_decision["approve"] == "publish"
        assert by_decision["reject"] == "quarantine"
        for c in choices:
            assert c["Variable"] == "$.nodes.n_review.decision"

    def test_all_four_decisions_route_distinctly(self):
        nodes = [
            _approval_node(),
            _node("n_pub", "publish"),
            _node("n_quar", "quarantine"),
            _node("n_edit", "request_edits"),
            _node("n_esc", "escalate"),
        ]
        edges = [
            _edge("n_review", "n_pub", "approve"),
            _edge("n_review", "n_quar", "reject"),
            _edge("n_review", "n_edit", "changes"),
            _edge("n_review", "n_esc", "timeout"),
        ]
        asl = _generate(nodes, edges)
        by_decision = {
            c["StringEquals"]: c["Next"] for c in asl["States"]["review__decision"]["Choices"]
        }
        assert by_decision["approve"] == "publish"
        assert by_decision["reject"] == "quarantine"
        assert by_decision["request_changes"] == "request_edits"
        # timeout routes distinctly from reject.
        assert by_decision["timed_out"] == "escalate"
        assert by_decision["timed_out"] != by_decision["reject"]


# ---------------------------------------------------------------------------
# Partially_approved defaults to reject when unmapped
# ---------------------------------------------------------------------------


class TestPartiallyApprovedRouting:
    def test_partially_approved_defaults_to_reject_when_unmapped(self):
        nodes = [
            _approval_node(),
            _node("n_pub", "publish"),
            _node("n_quar", "quarantine"),
        ]
        edges = [
            _edge("n_review", "n_pub", "approve"),
            _edge("n_review", "n_quar", "reject"),
        ]
        asl = _generate(nodes, edges)
        by_decision = {
            c["StringEquals"]: c["Next"] for c in asl["States"]["review__decision"]["Choices"]
        }
        # No explicit partially_approved edge → falls back to the reject target.
        assert by_decision["partially_approved"] == "quarantine"
        assert by_decision["partially_approved"] == by_decision["reject"]

    def test_explicit_partially_approved_wins(self):
        nodes = [
            _approval_node(),
            _node("n_pub", "publish"),
            _node("n_quar", "quarantine"),
            _node("n_part", "partial_handler"),
        ]
        edges = [
            _edge("n_review", "n_pub", "approve"),
            _edge("n_review", "n_quar", "reject"),
            _edge("n_review", "n_part", "partially_approved"),
        ]
        asl = _generate(nodes, edges)
        by_decision = {
            c["StringEquals"]: c["Next"] for c in asl["States"]["review__decision"]["Choices"]
        }
        assert by_decision["partially_approved"] == "partial_handler"
        assert by_decision["partially_approved"] != by_decision["reject"]

    def test_partially_approved_absent_when_no_reject_and_no_explicit(self):
        """With neither reject nor explicit partially_approved, no fallback exists."""
        nodes = [_approval_node(), _node("n_pub", "publish")]
        edges = [_edge("n_review", "n_pub", "approve")]
        asl = _generate(nodes, edges)
        by_decision = {
            c["StringEquals"]: c["Next"] for c in asl["States"]["review__decision"]["Choices"]
        }
        assert "partially_approved" not in by_decision

    def test_default_route_maps_to_choice_default(self):
        nodes = [
            _approval_node(),
            _node("n_pub", "publish"),
            _node("n_fall", "fallback"),
        ]
        edges = [
            _edge("n_review", "n_pub", "approve"),
            _edge("n_review", "n_fall", "default"),
        ]
        asl = _generate(nodes, edges)
        assert asl["States"]["review__decision"]["Default"] == "fallback"


# ---------------------------------------------------------------------------
# Heartbeat safety net = SLA + 1h
# ---------------------------------------------------------------------------


class TestApprovalHeartbeat:
    def test_heartbeat_is_sla_plus_one_hour(self):
        nodes = [
            _approval_node(configuration={"timeoutHours": 24}),
            _node("n_pub", "publish"),
        ]
        edges = [_edge("n_review", "n_pub", "approve")]
        asl = _generate(nodes, edges)
        # 24h SLA + 1h safety margin = 25h = 90000s.
        assert asl["States"]["review"]["HeartbeatSeconds"] == 25 * 3600

    def test_no_heartbeat_when_no_sla(self):
        """An approval with no SLA config keeps the plain wait (no heartbeat)."""
        nodes = [_approval_node(), _node("n_pub", "publish")]
        edges = [_edge("n_review", "n_pub", "approve")]
        asl = _generate(nodes, edges)
        assert "HeartbeatSeconds" not in asl["States"]["review"]

    def test_heartbeat_on_plain_linear_approval(self):
        """SLA-driven heartbeat also applies when the approval has no decision routes."""
        nodes = [
            _node("n_a", "step_a"),
            _approval_node(configuration={"sla_hours": 2}),
            _node("n_pub", "publish"),
        ]
        edges = [_edge("n_a", "n_review"), _edge("n_review", "n_pub")]
        asl = _generate(nodes, edges)
        assert asl["States"]["review"]["HeartbeatSeconds"] == 3 * 3600
        # No decision handles → plain linear Next, no Choice router.
        assert asl["States"]["review"]["Next"] == "publish"
        assert "review__decision" not in asl["States"]


# ---------------------------------------------------------------------------
# waitForCompletion=false → plain Task (create and continue)
# ---------------------------------------------------------------------------


class TestWaitForCompletionFalse:
    def test_non_waiting_approval_is_plain_task(self):
        nodes = [
            _approval_node(configuration={"waitForCompletion": False}),
            _node("n_pub", "publish"),
        ]
        edges = [_edge("n_review", "n_pub")]
        asl = _generate(nodes, edges)
        state = asl["States"]["review"]
        assert state["Resource"] == "arn:aws:states:::lambda:invoke"
        assert state["Next"] == "publish"
        assert "review__decision" not in asl["States"]

    def test_non_waiting_approval_ignores_decision_handles(self):
        """A create-and-continue approval never builds a decision Choice."""
        nodes = [
            _approval_node(configuration={"waitForCompletion": False}),
            _node("n_pub", "publish"),
        ]
        edges = [_edge("n_review", "n_pub", "approve")]
        asl = _generate(nodes, edges)
        assert "review__decision" not in asl["States"]
        assert asl["States"]["review"]["Resource"] == "arn:aws:states:::lambda:invoke"


# ---------------------------------------------------------------------------
# Error handler still present for the approval Task
# ---------------------------------------------------------------------------


class TestApprovalErrorHandler:
    def test_catch_routes_to_error_handler(self):
        nodes = [
            _approval_node(),
            _node("n_pub", "publish"),
            _node("n_quar", "quarantine"),
        ]
        edges = [
            _edge("n_review", "n_pub", "approve"),
            _edge("n_review", "n_quar", "reject"),
        ]
        asl = _generate(nodes, edges)
        catch = asl["States"]["review"]["Catch"]
        assert "NodeTimeoutError" in catch[0]["ErrorEquals"]
        assert "NodeExecutionError" in catch[0]["ErrorEquals"]
        assert catch[0]["Next"] == "Handle_n_review_Error"
        assert "Handle_n_review_Error" in asl["States"]


# ---------------------------------------------------------------------------
# Unrouted decisions end the run; 1.0.x `decision` and 1.1.0 `review_created` stay linear
# ---------------------------------------------------------------------------


class TestUnroutedDecisions:
    """A reject on a pipeline that wired only its Approved output must not run the
    approved branch, and must not fail the run either: the decision was ordinary."""

    def test_unrouted_decision_ends_the_run_successfully(self):
        nodes = [_approval_node(), _node("n_pub", "publish")]
        edges = [_edge("n_review", "n_pub", "approved")]
        asl = _generate(nodes, edges)
        router = asl["States"]["review__decision"]
        by_decision = {c["StringEquals"]: c["Next"] for c in router["Choices"]}
        assert by_decision == {"approve": "publish"}
        # Without a Default the Choice raised States.NoChoiceMatched on a reject.
        end = router["Default"]
        assert end != "publish"
        assert asl["States"][end]["Type"] == "Succeed"

    def test_decision_output_alone_keeps_the_linear_path(self):
        # 1.0.x pipelines wire the single `decision` output: every decision continues.
        nodes = [_approval_node(), _node("n_pub", "publish")]
        edges = [_edge("n_review", "n_pub", "decision")]
        asl = _generate(nodes, edges)
        assert "review__decision" not in asl["States"]
        assert asl["States"]["review"]["Next"] == "publish"

    def test_decision_output_is_the_route_for_every_other_decision(self):
        nodes = [
            _approval_node(),
            _node("n_pub", "publish"),
            _node("n_log", "log_outcome"),
        ]
        edges = [
            _edge("n_review", "n_pub", "approved"),
            _edge("n_review", "n_log", "decision"),
        ]
        asl = _generate(nodes, edges)
        router = asl["States"]["review__decision"]
        by_decision = {c["StringEquals"]: c["Next"] for c in router["Choices"]}
        assert by_decision == {"approve": "publish"}
        assert router["Default"] == "log_outcome"
        assert not any(s.get("Type") == "Succeed" for s in asl["States"].values())

    def test_review_created_without_waiting_is_a_plain_linear_task(self):
        # human-review 1.1.0 with Wait for Completion off: create the review, continue.
        nodes = [
            _approval_node(configuration={"waitForCompletion": False}),
            _node("n_pub", "publish"),
        ]
        edges = [_edge("n_review", "n_pub", "review_created")]
        asl = _generate(nodes, edges)
        assert "review__decision" not in asl["States"]
        review = asl["States"]["review"]
        assert review["Next"] == "publish"
        assert not review["Resource"].endswith(".waitForTaskToken")

    def test_default_handle_alone_keeps_the_linear_path(self):
        # A router with an empty Choices list is invalid ASL.
        nodes = [_approval_node(), _node("n_pub", "publish")]
        edges = [_edge("n_review", "n_pub", "default")]
        asl = _generate(nodes, edges)
        assert "review__decision" not in asl["States"]


# ---------------------------------------------------------------------------
# The routed values are the verbs the Review Service actually sends
# ---------------------------------------------------------------------------


class TestRoutedValuesMatchTheReviewService:
    """The Choice compares ``$.nodes.{id}.decision`` with ``StringEquals``. That field is
    the Review Service's VERB (``approve``), never its status (``approved``); routing on
    the status matched nothing. Read statically from the reviews domain, so a renamed
    verb fails here instead of silently routing every decision to the default."""

    @staticmethod
    def _review_service_verbs() -> set[str]:
        import re
        from pathlib import Path

        reviews = Path(__file__).resolve().parents[3] / "src" / "reviews"
        models = (reviews / "domain" / "models.py").read_text(encoding="utf-8")
        enum_body = models.split("class DecisionVerb", 1)[1].split("\nclass ", 1)[0]
        verbs = set(re.findall(r'^\s+[A-Z_]+ = "([a-z_]+)"', enum_body, re.M))
        verbs.discard("accepted_with_notes")  # reserved; the API rejects it
        # The timeout worker's FAIL verb and the segmented aggregate (decisions.py).
        scheduled = (reviews / "workers" / "reviews_scheduled" / "handler.py").read_text(
            encoding="utf-8"
        )
        assert '"timed_out"' in scheduled
        return verbs | {"timed_out", "partially_approved"}

    def test_every_routed_value_is_a_verb_the_review_service_sends(self):
        nodes = [
            _approval_node(),
            _node("n_pub", "publish"),
            _node("n_quar", "quarantine"),
            _node("n_edit", "request_edits"),
            _node("n_esc", "escalate"),
        ]
        edges = [
            _edge("n_review", "n_pub", "approved"),
            _edge("n_review", "n_quar", "rejected"),
            _edge("n_review", "n_edit", "changes_requested"),
            _edge("n_review", "n_esc", "timed_out"),
        ]
        asl = _generate(nodes, edges)
        routed = {c["StringEquals"] for c in asl["States"]["review__decision"]["Choices"]}
        assert routed == {"approve", "reject", "request_changes", "timed_out", "partially_approved"}
        assert routed <= self._review_service_verbs()
