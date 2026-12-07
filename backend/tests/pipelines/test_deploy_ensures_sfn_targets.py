"""The deploy worker materialises the external SFN target registrations.

This is the implicit-registry trigger: an author picks a state machine by name in
the canvas, and the deploy is what brings the registration and its per-machine IAM
statement into existence. An administrator revokes afterwards.

Two properties are load-bearing and are what these tests pin:

* **It never fails the deploy.** The node fails closed at run time with a message
  that names the registry, so an unregistered target is diagnosable; a pipeline
  aborted half-way through provisioning is not.
* **It only ever sends a registration id.** No ARN crosses the wire, so
  "free-form ARN entry is prohibited" holds at this seam too.

"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from ._deploy_env import make_action_node, set_deploy_env_vars

set_deploy_env_vars()

from pipelines.workers.deploy_pipeline.handler import (  # noqa: E402
    EXTERNAL_SFN_NODE_TYPES,
    _ensure_external_sfn_targets,
)

TENANT = "default"


def _sfn_node(instance_id: str, alias: str, target_id: str | None) -> object:
    node = make_action_node(instance_id, alias, node_type="external-sfn-step")
    node.configuration = {} if target_id is None else {"target_registration_id": target_id}
    return node


def _gateway(ok: bool = True, detail: str = "registered") -> MagicMock:
    gateway = MagicMock()
    gateway.ensure_sfn_target.return_value = (ok, detail)
    return gateway


class TestNodeTypeSet:
    def test_external_sfn_step_is_the_node_type_watched(self):
        """A rename here silently disables implicit registration everywhere."""
        assert "external-sfn-step" in EXTERNAL_SFN_NODE_TYPES


class TestCollection:
    def test_ensures_each_selected_target(self):
        gateway = _gateway()
        nodes = [
            _sfn_node("n1", "a", "speech-diarization"),
            _sfn_node("n2", "b", "face-recognition"),
        ]
        with patch(
            "infra.integrations_gateway.get_integrations_gateway",
            return_value=gateway,
        ):
            _ensure_external_sfn_targets(nodes, TENANT)

        called = {c.args[1] for c in gateway.ensure_sfn_target.call_args_list}
        assert called == {"speech-diarization", "face-recognition"}
        assert all(c.args[0] == TENANT for c in gateway.ensure_sfn_target.call_args_list)

    def test_the_same_target_on_two_nodes_is_ensured_once(self):
        """Two nodes invoking one machine need one registration, not two writes."""
        gateway = _gateway()
        nodes = [
            _sfn_node("n1", "a", "speech-diarization"),
            _sfn_node("n2", "b", "speech-diarization"),
        ]
        with patch(
            "infra.integrations_gateway.get_integrations_gateway",
            return_value=gateway,
        ):
            _ensure_external_sfn_targets(nodes, TENANT)
        gateway.ensure_sfn_target.assert_called_once_with(TENANT, "speech-diarization")

    def test_other_node_types_are_ignored(self):
        gateway = _gateway()
        node = make_action_node("n1", "a", node_type="send-email")
        node.configuration = {"target_registration_id": "not-mine"}
        with patch(
            "infra.integrations_gateway.get_integrations_gateway",
            return_value=gateway,
        ):
            _ensure_external_sfn_targets([node], TENANT)
        gateway.ensure_sfn_target.assert_not_called()

    @pytest.mark.parametrize("value", [None, "", "   "])
    def test_a_node_with_no_target_selected_is_skipped(self, value):
        """The node fails validation at run time; a blank id is nothing to register."""
        gateway = _gateway()
        with patch(
            "infra.integrations_gateway.get_integrations_gateway",
            return_value=gateway,
        ):
            _ensure_external_sfn_targets([_sfn_node("n1", "a", value)], TENANT)
        gateway.ensure_sfn_target.assert_not_called()

    def test_a_graph_with_no_external_step_never_reaches_the_gateway(self):
        """An ordinary pipeline must not pay a cross-service call on every deploy."""
        node = make_action_node("n1", "a", node_type="send-email")
        with patch("infra.integrations_gateway.get_integrations_gateway") as factory:
            _ensure_external_sfn_targets([node], TENANT)
        factory.assert_not_called()

    def test_only_the_registration_id_is_passed_never_an_arn(self):
        gateway = _gateway()
        nodes = [_sfn_node("n1", "a", "speech-diarization")]
        with patch(
            "infra.integrations_gateway.get_integrations_gateway",
            return_value=gateway,
        ):
            _ensure_external_sfn_targets(nodes, TENANT)
        for call in gateway.ensure_sfn_target.call_args_list:
            assert not any("arn:" in str(arg) for arg in call.args)


class TestNeverFailsTheDeploy:
    def test_a_reported_failure_does_not_raise(self):
        gateway = _gateway(ok=False, detail="HTTP 502")
        with patch(
            "infra.integrations_gateway.get_integrations_gateway",
            return_value=gateway,
        ):
            _ensure_external_sfn_targets([_sfn_node("n1", "a", "speech-diarization")], TENANT)

    def test_an_exception_from_the_gateway_does_not_raise(self):
        """The regression lock: the gateway is documented not to raise, and this
        does not take that on trust — a future change there must not be able to
        start failing deploys of otherwise valid pipelines."""
        gateway = MagicMock()
        gateway.ensure_sfn_target.side_effect = RuntimeError("boom")
        with patch(
            "infra.integrations_gateway.get_integrations_gateway",
            return_value=gateway,
        ):
            _ensure_external_sfn_targets([_sfn_node("n1", "a", "speech-diarization")], TENANT)

    def test_one_failure_does_not_stop_the_remaining_targets(self):
        gateway = MagicMock()
        gateway.ensure_sfn_target.side_effect = [RuntimeError("boom"), (True, "registered")]
        nodes = [
            _sfn_node("n1", "a", "aaa-first"),
            _sfn_node("n2", "b", "zzz-second"),
        ]
        with patch(
            "infra.integrations_gateway.get_integrations_gateway",
            return_value=gateway,
        ):
            _ensure_external_sfn_targets(nodes, TENANT)
        assert gateway.ensure_sfn_target.call_count == 2
