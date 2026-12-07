"""Tests for the ServiceLinkedRoles construct.

The construct exists because a fresh account has no service-linked roles and
OpenSearch refuses to place a VPC domain without one — which rolled back a real
first deploy. Its whole value is being safely re-runnable, so these tests pin
the two properties that make that true: the "already exists" error is ignored,
and nothing is ever deleted.
"""

from __future__ import annotations

import json

import pytest
from aws_cdk import App, Environment, Stack
from aws_cdk.assertions import Match, Template

from constructs.core.service_linked_roles import (
    DEFAULT_SERVICE_PRINCIPALS,
    ServiceLinkedRoles,
    ServiceLinkedRolesProps,
)


def _cicd_service_principals() -> list[str]:
    """The ``services`` list in cicd/medialake.yaml's ServiceLinkedRoleFunction."""
    import ast
    from pathlib import Path

    import yaml

    class _Loader(yaml.SafeLoader):
        pass

    _Loader.add_multi_constructor("!", lambda loader, suffix, node: None)
    template = yaml.load(
        (Path(__file__).resolve().parents[3] / "cicd" / "medialake.yaml").read_text(
            encoding="utf-8"
        ),
        _Loader,
    )
    code = template["Resources"]["ServiceLinkedRoleFunction"]["Properties"]["Code"]["ZipFile"]
    for node in ast.walk(ast.parse(code)):
        if (
            isinstance(node, ast.Assign)
            and any(isinstance(t, ast.Name) and t.id == "services" for t in node.targets)
            and isinstance(node.value, ast.List)
        ):
            return [ast.literal_eval(elt) for elt in node.value.elts]
    raise AssertionError("no `services = [...]` list in the CICD SLR handler")


def _create_template(service_principals: tuple[str, ...] | None = None) -> Template:
    app = App()
    stack = Stack(app, "TestStack", env=Environment(account="123456789012", region="us-east-1"))
    props = (
        ServiceLinkedRolesProps(service_principals=service_principals)
        if service_principals is not None
        else None
    )
    ServiceLinkedRoles(stack, "ServiceLinkedRoles", props=props)
    return Template.from_stack(stack)


@pytest.fixture(scope="module")
def template() -> Template:
    return _create_template()


def _custom_resources(template: Template) -> list[dict]:
    return [res["Properties"] for res in template.find_resources("Custom::AWS").values()]


class TestRolesRequested:
    def test_one_custom_resource_per_service(self, template: Template):
        assert len(_custom_resources(template)) == len(DEFAULT_SERVICE_PRINCIPALS)

    def test_opensearch_is_covered(self, template: Template):
        """The role whose absence actually broke a deploy."""
        creates = [json.loads(p["Create"]) for p in _custom_resources(template)]
        principals = {c["parameters"]["AWSServiceName"] for c in creates}
        assert "opensearchservice.amazonaws.com" in principals

    def test_ecs_is_covered(self, template: Template):
        """Needed by the ecs_fargate pipeline-node tier."""
        creates = [json.loads(p["Create"]) for p in _custom_resources(template)]
        principals = {c["parameters"]["AWSServiceName"] for c in creates}
        assert "ecs.amazonaws.com" in principals

    def test_matches_the_cicd_template_list(self):
        """The CDK route and the CICD route must not drift.

        cicd/medialake.yaml creates the SLRs for pipeline-managed deployments;
        this construct does it for a direct cdk deploy. If one list grows and
        the other does not, a fresh account works one way and fails the other —
        which is the exact situation this construct was written to end.

        Compares the WHOLE list, parsed out of the CICD template's inline
        handler. The previous check named four principals by hand, so ``ecs``
        was in this construct and never in the CICD template without anything
        failing.
        """
        assert set(_cicd_service_principals()) == set(DEFAULT_SERVICE_PRINCIPALS)

    def test_action_is_create_service_linked_role(self, template: Template):
        for props in _custom_resources(template):
            create = json.loads(props["Create"])
            assert create["service"] == "IAM"
            assert create["action"] == "createServiceLinkedRole"


class TestIdempotency:
    def test_already_exists_error_is_ignored(self, template: Template):
        """InvalidInput is what AWS returns when the role is already present.

        Verified against a live account: an existing role yields InvalidInput,
        while an invalid service name yields AccessDenied — so ignoring only
        InvalidInput skips existing roles without hiding a typo.
        """
        for props in _custom_resources(template):
            create = json.loads(props["Create"])
            assert create["ignoreErrorCodesMatching"] == "InvalidInput"

    def test_a_broad_ignore_is_not_used(self, template: Template):
        """A wildcard would swallow AccessDenied — i.e. a bad service name or a
        missing permission — and silently produce no role at all."""
        for props in _custom_resources(template):
            create = json.loads(props["Create"])
            ignore = create["ignoreErrorCodesMatching"]
            assert ignore not in (".*", "*", ""), f"too permissive: {ignore!r}"
            assert "AccessDenied" not in ignore

    def test_update_reasserts_the_role(self, template: Template):
        """So an account whose role was deleted out of band heals on redeploy."""
        for props in _custom_resources(template):
            assert "Update" in props
            assert json.loads(props["Update"])["action"] == "createServiceLinkedRole"

    def test_nothing_is_deleted_on_stack_removal(self, template: Template):
        """An SLR is account-scoped shared state. Deleting one with a stack
        would break every other OpenSearch domain in the account."""
        for props in _custom_resources(template):
            assert "Delete" not in props

    def test_physical_id_is_stable_per_service(self, template: Template):
        ids = set()
        for props in _custom_resources(template):
            create = json.loads(props["Create"])
            ids.add(create["physicalResourceId"]["id"])
        # Distinct per service, and derived from the principal (not random), so
        # a redeploy addresses the same logical resource.
        assert len(ids) == len(DEFAULT_SERVICE_PRINCIPALS)
        assert all(i.startswith("slr-") for i in ids)


class TestIam:
    def test_grants_create_service_linked_role(self, template: Template):
        template.has_resource_properties(
            "AWS::IAM::Policy",
            Match.object_like(
                {
                    "PolicyDocument": {
                        "Statement": Match.array_with(
                            [
                                Match.object_like(
                                    {
                                        "Action": "iam:CreateServiceLinkedRole",
                                        "Effect": "Allow",
                                    }
                                )
                            ]
                        )
                    }
                }
            ),
        )

    def test_no_native_service_linked_role_resource_is_used(self, template: Template):
        """AWS::IAM::ServiceLinkedRole FAILS when the role already exists, which
        would break every account this construct is meant to help."""
        template.resource_count_is("AWS::IAM::ServiceLinkedRole", 0)


class TestConfigurability:
    def test_service_list_can_be_overridden(self):
        template = _create_template(service_principals=("ecs.amazonaws.com",))
        resources = _custom_resources(template)
        assert len(resources) == 1
        assert (
            json.loads(resources[0]["Create"])["parameters"]["AWSServiceName"]
            == "ecs.amazonaws.com"
        )
