"""The CDK event vocabulary must match the Lambda layer's.

CDK cannot import the Lambda layer, so ``ConfigService.EventTypes`` (infra) and
``shared_utilities.event_constants.EventTypes`` (runtime) are two copies of the
same strings. A drift between them produces an EventBridge rule that matches
nothing — the projector goes quiet, Search serves a stale profile read model, and
nothing errors. Exactly the invisible failure mode this feature exists to remove,
so it gets a test.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

from constants import ConfigService
from tests._consumer_routes import consumer_template

_LAYER = (
    Path(__file__).resolve().parents[2]
    / "layers"
    / "shared-utilities"
    / "python"
    / "shared_utilities"
    / "event_constants.py"
)


@pytest.fixture(scope="module")
def layer_event_types():
    """Load the layer's constants directly — infra cannot import the layer."""
    spec = importlib.util.spec_from_file_location("_layer_event_constants", _LAYER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.EventTypes


PROFILE_EVENTS = [
    "SEARCH_PROFILE_PUBLISHED",
    "SEARCH_PROFILE_DEGRADED",
    "SEARCH_PROFILE_BLOCKED",
    "SEARCH_PROFILE_ARCHIVED",
    "SEARCH_PROFILE_DELETED",
    "SEARCH_DEFAULT_PROFILE_CHANGED",
]


class TestEventVocabularyParity:
    @pytest.mark.parametrize("name", PROFILE_EVENTS)
    def test_infra_and_layer_agree(self, name, layer_event_types):
        infra_value = getattr(ConfigService.EventTypes, name)
        layer_value = getattr(layer_event_types, name)
        assert infra_value == layer_value, (
            f"{name} differs: infra={infra_value!r} layer={layer_value!r}. "
            "A mismatch makes the EventBridge rule match nothing and the profile "
            "projection silently stale."
        )

    def test_config_event_source_matches_the_layer(self, layer_event_types):
        spec = importlib.util.spec_from_file_location("_layer_ec2", _LAYER)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        assert ConfigService.EVENT_SOURCE == module.EventSources.CONFIGURATION

    def test_every_infra_profile_event_exists_in_the_layer(self, layer_event_types):
        """Guards the other direction: an infra-only name would be published by
        nobody, so the rule would match nothing."""
        infra_names = {k for k in vars(ConfigService.EventTypes) if k.startswith("SEARCH_")}
        for name in infra_names:
            assert hasattr(layer_event_types, name), f"{name} missing from the layer"


class TestStackWiring:
    """The rule, queue and seeder must actually exist in the synthesized stack."""

    @pytest.fixture(scope="class")
    def template(self):
        import aws_cdk as cdk
        from aws_cdk import assertions

        from stacks.search_service_stack import SearchServiceStack, SearchServiceStackProps

        app = cdk.App()
        stack = SearchServiceStack(
            app,
            "SearchProfileWiring",
            props=SearchServiceStackProps(
                environment="dev",
                resource_prefix="ml2",
                event_bus_name="ml2-dev-events",
            ),
            env=cdk.Environment(account="111111111111", region="us-east-1"),
        )
        return consumer_template(assertions.Template.from_stack(stack))

    def test_profile_projector_exists(self, template):
        template.has_resource_properties(
            "AWS::Lambda::Function",
            {"FunctionName": "ml2-dev-search-profile-projector"},
        )

    def test_profile_queue_has_a_dlq(self, template):
        """A dead-letter queue with no alarm is how a silent failure hides; the
        ManagedQueue construct creates the redrive policy and the alarm together."""
        template.has_resource_properties(
            "AWS::SQS::Queue", {"QueueName": "ml2-dev-search-profiles-dlq"}
        )
        template.has_resource_properties(
            "AWS::SQS::Queue",
            {"QueueName": "ml2-dev-search-profiles", "RedrivePolicy": assertions_any()},
        )

    def test_rule_subscribes_to_every_profile_event(self, template):
        template.has_resource_properties(
            "AWS::Events::Rule",
            {
                "EventPattern": {
                    "source": ["media-lake.config"],
                    "detail-type": [
                        ConfigService.EventTypes.SEARCH_PROFILE_PUBLISHED,
                        ConfigService.EventTypes.SEARCH_PROFILE_DEGRADED,
                        ConfigService.EventTypes.SEARCH_PROFILE_BLOCKED,
                        ConfigService.EventTypes.SEARCH_PROFILE_ARCHIVED,
                        ConfigService.EventTypes.SEARCH_PROFILE_DELETED,
                        ConfigService.EventTypes.SEARCH_DEFAULT_PROFILE_CHANGED,
                    ],
                }
            },
        )

    def test_default_profile_is_seeded(self, template):
        """Without a seeded profile, POST /search/query 503s on a fresh deploy."""
        template.has_resource_properties(
            "AWS::Lambda::Function", {"FunctionName": "ml2-dev-search-profile-seed"}
        )
        template.resource_count_is("AWS::CloudFormation::CustomResource", 2)

    def test_projector_has_an_error_alarm(self, template):
        alarms = template.find_resources(
            "AWS::CloudWatch::Alarm",
            {
                "Properties": {
                    "AlarmDescription": assertions_string_containing("stale profile read model")
                }
            },
        )
        assert alarms, "the profile projector must have a worker-errors alarm"


def assertions_any():
    from aws_cdk import assertions

    return assertions.Match.any_value()


def assertions_string_containing(text: str):
    from aws_cdk import assertions

    return assertions.Match.string_like_regexp(f".*{text}.*")
