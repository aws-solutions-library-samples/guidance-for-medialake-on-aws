"""A layer's build trigger must run AFTER its placeholder SSM parameters.

This pins the ordering behind a silent, self-perpetuating deploy failure.

Each CodeBuild-built layer gets two things in ``LayerBuildStack``: an
``AWS::SSM::Parameter`` seeded with the literal placeholder
``arn:aws:lambda:REGION:PLACEHOLDER:layer:pending:1``, and a build-trigger custom
resource whose CodeBuild run publishes the layer and overwrites that parameter
with the real ARN via ``aws ssm put-parameter --overwrite``.

Nothing connected the two, so CloudFormation was free to order them either way.
When it chose "trigger first" the sequence became::

    CodeBuild publishes the layer, writes the REAL ARN
      -> CloudFormation then creates the placeholder parameter
      -> the real ARN is overwritten with ...:layer:pending:1

and it stayed that way. The placeholder's template value never changes, so
CloudFormation never rewrites the parameter on a later deploy, and the trigger
re-fires only when the ``layers/`` asset hash changes. Every consumer from then on
resolves the placeholder and dies at ``CreateFunction`` with an opaque Lambda 400
about the ``layers`` member failing an ARN regex — which is exactly how <prefix>-dev's
DataPlaneStack lost its two Neptune graph workers, while its shared-utilities
layer (seeded on an earlier deploy, so never re-created) resolved fine.

The invariant is asserted on the synthesized template rather than on the source,
because ``DependsOn`` is what CloudFormation actually obeys.
"""

from __future__ import annotations

from functools import lru_cache
from typing import Any

import pytest
from aws_cdk import App, Environment, assertions

from constants import LambdaLayers
from stacks.layer_build_stack import LayerBuildStack, LayerBuildStackProps

#: The value a stranded parameter is left holding.
PLACEHOLDER_ARN = "arn:aws:lambda:REGION:PLACEHOLDER:layer:pending:1"


@lru_cache(maxsize=2)
def _template() -> assertions.Template:
    app = App()
    stack = LayerBuildStack(
        app,
        "TestLayerBuild",
        props=LayerBuildStackProps(environment="dev", resource_prefix="mlake"),
        env=Environment(account="123456789012", region="us-east-1"),
    )
    return assertions.Template.from_stack(stack)


@pytest.fixture(scope="module")
def template() -> assertions.Template:
    return _template()


def _placeholder_parameter_ids(template: assertions.Template) -> set[str]:
    """Logical ids of every SSM parameter seeded with the placeholder ARN."""
    return {
        logical_id
        for logical_id, resource in template.find_resources("AWS::SSM::Parameter").items()
        if resource.get("Properties", {}).get("Value") == PLACEHOLDER_ARN
    }


def _trigger_resources(template: assertions.Template) -> dict[str, dict[str, Any]]:
    """The build-trigger custom resources, keyed by logical id.

    Triggers are ``AWS::CloudFormation::CustomResource`` (or ``Custom::*``)
    emitted by ``CodeBuildTriggerConstruct``; they are identified by carrying a
    ``ProjectName`` property, which is what distinguishes them from the other
    custom resources in this stack.
    """
    found: dict[str, dict[str, Any]] = {}
    for logical_id, resource in template.to_json().get("Resources", {}).items():
        type_ = str(resource.get("Type", ""))
        if not (type_.startswith("Custom::") or type_ == "AWS::CloudFormation::CustomResource"):
            continue
        if "ProjectName" in (resource.get("Properties") or {}):
            found[logical_id] = resource
    return found


def _depends_on(resource: dict[str, Any]) -> set[str]:
    raw = resource.get("DependsOn", [])
    return {raw} if isinstance(raw, str) else set(raw)


class TestPlaceholderOrdering:
    """Seed first, then build. Never the other way round."""

    def test_stack_seeds_placeholder_parameters(self, template):
        """Guard the guard: the assertion below is vacuous without these."""
        placeholders = _placeholder_parameter_ids(template)
        assert placeholders, (
            "no SSM parameter carries the placeholder ARN — if placeholder seeding "
            "moved or changed value, this whole test file needs revisiting"
        )

    def test_stack_creates_build_triggers(self, template):
        """Guard the guard: likewise vacuous with no triggers to order."""
        triggers = _trigger_resources(template)
        assert triggers, (
            "no CodeBuild trigger custom resources found — if CodeBuildTriggerConstruct "
            "changed shape, update _trigger_resources()"
        )

    def test_every_trigger_depends_on_a_placeholder_parameter(self, template):
        """No trigger may run before the placeholder it is meant to overwrite.

        Asserted per trigger rather than in aggregate, so a regression names the
        layer that lost its edge instead of just failing the stack.
        """
        placeholders = _placeholder_parameter_ids(template)
        triggers = _trigger_resources(template)

        unordered = [
            logical_id
            for logical_id, resource in triggers.items()
            if not (_depends_on(resource) & placeholders)
        ]

        assert not unordered, (
            "These layer build triggers do not depend on any placeholder SSM "
            "parameter, so CloudFormation may run the build BEFORE the placeholder "
            "write and the real layer ARN will be overwritten with "
            f"{PLACEHOLDER_ARN!r}:\n\n  "
            + "\n  ".join(sorted(unordered))
            + "\n\nWire them through LayerBuildStack._order_after_placeholders()."
        )

    def test_neptune_client_trigger_is_ordered(self, template):
        """The specific layer whose loss took out DataPlaneStack.

        Called out separately from the sweep above so a regression here reads as
        "the Neptune graph workers are about to break" rather than as one entry in
        a list of logical ids.
        """
        placeholders = _placeholder_parameter_ids(template)
        neptune_triggers = {
            logical_id: resource
            for logical_id, resource in _trigger_resources(template).items()
            if "NeptuneClient" in logical_id
        }
        assert neptune_triggers, "expected a NeptuneClientBuildTrigger in the stack"

        for logical_id, resource in neptune_triggers.items():
            assert _depends_on(resource) & placeholders, (
                f"{logical_id} is not ordered after the neptune-client placeholder "
                "parameters. GraphSyncWorker, EmbeddingWorker and the "
                "identity-resolution worker all resolve that parameter at deploy "
                "time and fail CreateFunction if it still holds the placeholder."
            )

    def test_every_domain_layer_trigger_is_ordered(self, template):
        """Domain layers get a trigger each, so each needs its own edge."""
        placeholders = _placeholder_parameter_ids(template)
        triggers = _trigger_resources(template)

        for layer_name in LambdaLayers.DOMAIN_LAYER_NAMES:
            token = layer_name.removeprefix("domain-").replace("-", "").title()
            matching = {
                logical_id: resource
                for logical_id, resource in triggers.items()
                if logical_id.startswith(token) and "BuildTrigger" in logical_id
            }
            if not matching:
                # Only the default python/arch variant is triggered; a domain
                # without a project for it legitimately has no trigger.
                continue
            for logical_id, resource in matching.items():
                assert _depends_on(resource) & placeholders, (
                    f"{logical_id} ({layer_name}) is not ordered after its placeholder "
                    "parameters, so its published ARN can be clobbered."
                )


class TestTriggersReadTheirOutputsBack:
    """After a SUCCEEDED build each trigger reads back the placeholders its build
    overwrites, so a build that left one on its seed fails the deploy instead of the
    first consumer's CreateFunction."""

    @staticmethod
    def _placeholder_names(template: assertions.Template) -> set[str]:
        return {
            resource["Properties"]["Name"]
            for resource in template.find_resources("AWS::SSM::Parameter").values()
            if resource.get("Properties", {}).get("Value") == PLACEHOLDER_ARN
        }

    def test_every_trigger_reads_back_at_least_one_placeholder(self, template):
        for logical_id, resource in _trigger_resources(template).items():
            names = resource["Properties"].get("PostconditionParameters")
            assert names, f"{logical_id} never checks that its build wrote its output"

    def test_only_seeded_placeholders_of_the_built_variant_are_read(self, template):
        """A non-default variant is never built, so checking it would always fail."""
        seeded = self._placeholder_names(template)
        for logical_id, resource in _trigger_resources(template).items():
            for name in resource["Properties"].get("PostconditionParameters", []):
                assert name in seeded, f"{logical_id} checks {name}, which nothing seeds"
                if "/layers/" in name:
                    assert "/python3.13/arm64/" in name, f"{logical_id} checks {name}"

    def test_every_built_variant_placeholder_is_read_by_some_trigger(self, template):
        checked = {
            name
            for resource in _trigger_resources(template).values()
            for name in resource["Properties"].get("PostconditionParameters", [])
        }
        built = {
            name
            for name in self._placeholder_names(template)
            if "/layers/" not in name or "/python3.13/arm64/" in name
        }
        assert built - checked == set()

    def test_triggers_carry_the_shared_forbidden_prefixes(self, template):
        from constants import BuildPlaceholders

        assert PLACEHOLDER_ARN == BuildPlaceholders.LAYER_ARN
        for resource in _trigger_resources(template).values():
            assert resource["Properties"]["PlaceholderPrefixes"] == list(
                BuildPlaceholders.FORBIDDEN_PREFIXES
            )
