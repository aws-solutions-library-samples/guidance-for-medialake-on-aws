"""The Review Service must be able to resume a paused workflow — and only that.

A review created with a ``stepToken`` is a Step Functions ``.waitForTaskToken`` iteration
waiting on a human. Handing the decision back needs
``states:SendTaskSuccess``.

Without it the decision route accepted the decision and then failed **403** —
``not authorized to perform: states:SendTaskSuccess`` — so the reviewer saw an error, the
workflow stayed paused, and ``identity-apply`` never ran. Live in ml2-uat that made the
review-gated identity pipeline a dead end at its final step, after 23 reviews had been
opened correctly.

The other half of the contract is what is NOT granted. The Review Service may answer a
question it was asked; it may not start or stop pipelines. ``PipelinesServiceStack`` grants
its own workers the send actions alongside ``StartExecution``/``StopExecution``; this stack
must grant the send actions only.

"""

import pytest
from aws_cdk import App, Environment
from aws_cdk.assertions import Template

from stacks.review_service_stack import ReviewServiceStack, ReviewServiceStackProps

PREFIX = "mlake"
ENVIRONMENT = "dev"

SEND_ACTIONS = {
    "states:SendTaskSuccess",
    "states:SendTaskFailure",
    "states:SendTaskHeartbeat",
}
#: Anything that could launch or kill a pipeline. A review decision is a reply, not a
#: trigger, so none of these may appear anywhere in this stack's policies.
FORBIDDEN_ACTIONS = {
    "states:StartExecution",
    "states:StartSyncExecution",
    "states:StopExecution",
}


@pytest.fixture(scope="module")
def template() -> Template:
    app = App()
    stack = ReviewServiceStack(
        app,
        f"Review-{ENVIRONMENT}",
        props=ReviewServiceStackProps(
            environment=ENVIRONMENT,
            resource_prefix=PREFIX,
            event_bus_name=f"{PREFIX}-{ENVIRONMENT}-events",
        ),
        env=Environment(account="123456789012", region="us-east-1"),
    )
    return Template.from_stack(stack)


def _statements(template: Template) -> list[dict]:
    return [
        statement
        for policy in template.find_resources("AWS::IAM::Policy").values()
        for statement in policy["Properties"]["PolicyDocument"]["Statement"]
    ]


def _as_set(value) -> set[str]:
    if isinstance(value, str):
        return {value}
    return {item for item in value or [] if isinstance(item, str)}


def _callback_statements(template: Template) -> list[dict]:
    return [s for s in _statements(template) if _as_set(s.get("Action")) & SEND_ACTIONS]


class TestTheCallbackGrantExists:
    def test_at_least_one_role_may_send_task_success(self, template):
        assert _callback_statements(template), (
            "no policy in ReviewServiceStack grants states:SendTaskSuccess, so a review "
            "decision cannot resume the workflow that is waiting on it"
        )

    def test_the_full_send_action_set_is_granted(self, template):
        """Heartbeat included: the approval state carries `HeartbeatSeconds` when the review
        type declares an SLA, and without it a long review's iteration fails the heartbeat
        while a human is still looking at it."""
        for statement in _callback_statements(template):
            assert _as_set(statement["Action"]) >= SEND_ACTIONS, _as_set(statement["Action"])

    def test_it_is_granted_on_star_because_the_actions_take_no_resource(self, template):
        """`Resource: "*"` is REQUIRED here, and this row exists because the opposite was
        asserted first and passed.

        The three task-token actions do not support resource-level permissions: the caller
        presents an opaque task token, not an ARN, so there is nothing for IAM to match a
        state-machine or execution pattern against. A statement naming ARNs for these
        actions matches nothing and grants nothing.

        The earlier version of this test asserted `Resource != "*"` and required the
        `{prefix}-{env}-pipeline-` pattern. It passed against a policy that IAM evaluated
        to `implicitDeny` — confirmed with `simulate-principal-policy` against the deployed
        role, which matched zero statements for `states:SendTaskSuccess` while the
        templates-api role granting the same action on `"*"` returned `allowed`. A scoped
        form here is not stricter, it is inert, and it fails in the worst way: the decision
        route accepts the decision and the execution then waits forever.
        """
        for statement in _callback_statements(template):
            resources = statement["Resource"]
            assert resources == "*" or resources == ["*"], (
                f"task-token actions must be granted on '*' — got {resources!r}. "
                "Naming ARNs for SendTask* silently grants nothing."
            )

    def test_the_send_actions_are_not_mixed_with_resource_scopable_ones(self, template):
        """The split is the point: folding SendTask* into a scoped statement is what made
        the grant inert, so a statement carrying them must carry ONLY them.

        This also keeps the widening honest — `*` is confined to the three actions that
        cannot be scoped, rather than spreading to `StartExecution` and friends, which can.
        """
        for statement in _callback_statements(template):
            actions = _as_set(statement.get("Action"))
            assert actions <= SEND_ACTIONS, (
                f"statement mixes task-token actions with scopable ones: {sorted(actions)}. "
                "Split them so the scopable actions keep their ARN pattern."
            )


class TestTheReviewServiceCannotDrivePipelines:
    def test_it_holds_no_execution_control_actions(self, template):
        """The property that makes the callback grant safe: a compromised Review Service
        can answer a question it was asked and nothing else."""
        offenders = [
            sorted(_as_set(s.get("Action")) & FORBIDDEN_ACTIONS)
            for s in _statements(template)
            if _as_set(s.get("Action")) & FORBIDDEN_ACTIONS
        ]
        assert not offenders, offenders

    def test_the_narrow_entities_grant_is_still_the_only_route_it_may_call(self, template):
        """A review outcome may plant a keep-distinct suppression; naming, merging and face
        attachment travel back on the callback and are applied under the PIPELINE's
        identity. Widening this would let the Review Service rename people directly."""
        invoke = [
            s for s in _statements(template) if "execute-api:Invoke" in _as_set(s.get("Action"))
        ]
        assert invoke, "the negative-constraint grant is missing"
        # Besides the match-exclusion writes (create, and remove),
        # the only routes it may call are the two read-only directory LISTS behind
        # GET /reviews/directory (names and pickers for non-admin roles). Nothing else.
        allowed = (
            "POST/v1/entities/match-exclusions",
            "DELETE/v1/entities/match-exclusions/*/*",
            "GET/v1/users",
            "GET/v1/teams",
        )
        rendered_all = [str(s["Resource"]) for s in invoke]
        for rendered in rendered_all:
            assert any(route in rendered for route in allowed), rendered
            assert "/*/*/GET/v1/users/" not in rendered and "/*/*/GET/v1/teams/" not in rendered
        assert any("POST/v1/entities/match-exclusions" in r for r in rendered_all)
        assert any("DELETE/v1/entities/match-exclusions/*/*" in r for r in rendered_all)


class TestEveryAlarmNotifies:
    """An alarm without an action changes state and tells no one."""

    def test_every_alarm_has_an_alarm_action(self, template):
        alarms = template.find_resources("AWS::CloudWatch::Alarm")
        assert alarms
        for logical_id, alarm in alarms.items():
            assert alarm["Properties"].get("AlarmActions"), logical_id
