"""Tests for the EcsNodeCluster construct (ECS Fargate pipeline node tier)."""

from __future__ import annotations

import re

import pytest
from aws_cdk import App, Environment, Stack
from aws_cdk import aws_ec2 as ec2
from aws_cdk.assertions import Match, Template

from constructs.compute.ecs_node_cluster import EcsNodeCluster, EcsNodeClusterProps


def _create_template(environment: str = "dev", resource_prefix: str = "mlake") -> Template:
    app = App()
    stack = Stack(app, "TestStack", env=Environment(account="123456789012", region="us-east-1"))
    vpc = ec2.Vpc(stack, "TestVpc", max_azs=2)
    EcsNodeCluster(
        stack,
        "EcsNodeCluster",
        props=EcsNodeClusterProps(
            environment=environment,
            resource_prefix=resource_prefix,
            vpc=vpc,
        ),
    )
    return Template.from_stack(stack)


@pytest.fixture(scope="module")
def template() -> Template:
    return _create_template()


class TestCluster:
    def test_cluster_created_with_expected_name(self, template: Template):
        template.has_resource_properties(
            "AWS::ECS::Cluster",
            {"ClusterName": "mlake-dev-pipeline-nodes"},
        )

    def test_security_group_egress_only(self, template: Template):
        template.has_resource_properties(
            "AWS::EC2::SecurityGroup",
            Match.object_like(
                {
                    "GroupName": "mlake-dev-pipeline-node-tasks",
                    "SecurityGroupEgress": Match.any_value(),
                }
            ),
        )

    def test_log_group_name_and_retention(self, template: Template):
        template.has_resource_properties(
            "AWS::Logs::LogGroup",
            {"LogGroupName": "/mlake/dev/pipeline-nodes/ecs", "RetentionInDays": 14},
        )


class TestRoles:
    def test_only_the_execution_role_is_created_here(self, template: Template):
        roles = template.find_resources(
            "AWS::IAM::Role",
            {
                "Properties": {
                    "AssumeRolePolicyDocument": {
                        "Statement": [
                            {
                                "Action": "sts:AssumeRole",
                                "Effect": "Allow",
                                "Principal": {"Service": "ecs-tasks.amazonaws.com"},
                            }
                        ],
                        "Version": "2012-10-17",
                    }
                }
            },
        )
        names = {r["Properties"]["RoleName"] for r in roles.values()}
        # ONLY the execution role. The container runs as its PIPELINE's role
        # (deploy-worker-created, pipe-role-*) because the derived bucket denies
        # any writer that is neither TenantId-tagged nor named pipe-role-* — a
        # shared task role cannot write tenant output at all.
        assert names == {"mlake-dev-pipeline-node-exec"}

    def test_execution_role_pulls_only_node_repo(self, template: Template):
        """Scoped to this deployment's region AND account, not wildcards.

        A wildcard on either would let the execution role pull a same-named
        repository from any account an image reference points at.
        """
        template.has_resource_properties(
            "AWS::IAM::Policy",
            Match.object_like(
                {
                    "PolicyDocument": {
                        "Statement": Match.array_with(
                            [
                                Match.object_like(
                                    {
                                        "Sid": "EcrPullNodeImages",
                                        # CDK flattens a single-item list.
                                        "Resource": (
                                            "arn:aws:ecr:us-east-1:123456789012"
                                            ":repository/mlake-dev-pipeline-nodes"
                                        ),
                                    }
                                )
                            ]
                        )
                    }
                }
            ),
        )


class TestSsmExports:
    @pytest.mark.parametrize(
        "path",
        [
            "/mlake/dev/pipeline-nodes/ecs/cluster-arn",
            "/mlake/dev/pipeline-nodes/ecs/security-group-id",
            "/mlake/dev/pipeline-nodes/ecs/execution-role-arn",
            "/mlake/dev/pipeline-nodes/ecs/log-group",
        ],
    )
    def test_ssm_parameter_published(self, template: Template, path: str):
        template.has_resource_properties("AWS::SSM::Parameter", Match.object_like({"Name": path}))

    def test_exactly_four_ssm_parameters(self, template: Template):
        """Four, not five: there is no shared task-role ARN to publish because
        the container runs as its per-pipeline role."""
        template.resource_count_is("AWS::SSM::Parameter", 4)

    def test_paths_follow_prefix_env_convention(self):
        template = _create_template(environment="prod", resource_prefix="ml2")
        template.has_resource_properties(
            "AWS::SSM::Parameter",
            Match.object_like({"Name": "/ml2/prod/pipeline-nodes/ecs/cluster-arn"}),
        )


class TestIamDescriptionsAreAsciiSafe:
    """IAM rejects role descriptions outside its allowed character range.

    ``CreateRole`` validates ``Description`` against
    ``[\\t\\n\\r\\x20-\\x7E\\xA1-\\xFF]``, so a typographic character common in
    this repo's prose — an em dash (U+2014) — is rejected outright. It cost a
    real fresh-account deploy: ``NodeTaskRole`` failed with "1 validation error
    detected: Value at 'description' failed to satisfy constraint", which
    cancelled all ~100 sibling resources and rolled the whole
    PipelinesServiceStack back. Synth does not catch it (CDK passes the string
    through verbatim), so the check has to live here.
    """

    #: Everything IAM permits: tab/LF/CR, printable ASCII, Latin-1 supplement.
    _ALLOWED = re.compile(r"^[\t\n\r\x20-\x7E\xA1-\xFF]*$")

    def _role_descriptions(self, template: Template) -> dict[str, str]:
        return {
            props["RoleName"]: props["Description"]
            for res in template.find_resources("AWS::IAM::Role").values()
            if (props := res["Properties"]).get("Description")
        }

    def test_every_role_description_is_accepted_by_iam(self, template: Template):
        descriptions = self._role_descriptions(template)
        assert descriptions, "expected this construct to describe its roles"
        offenders = {
            name: [(c, hex(ord(c))) for c in desc if not self._ALLOWED.match(c)]
            for name, desc in descriptions.items()
            if not self._ALLOWED.match(desc)
        }
        assert not offenders, (
            "IAM will reject these role descriptions (CreateRole fails and rolls "
            f"back the whole stack): {offenders}"
        )

    def test_the_guard_would_catch_an_em_dash(self):
        """Guard the guard: the pattern must actually reject the character
        that broke the deploy, not merely pass on today's strings."""
        assert not self._ALLOWED.match("TASK role \u2014 what it runs as")
        assert self._ALLOWED.match("TASK role - what it runs as")


class TestNoSharedTaskRole:
    """The construct must NOT create a workload identity.

    A container runs as its PIPELINE's role (``pipe-role-*``), created by the
    deploy worker and passed as ``taskRoleArn``. That is a tenant-isolation
    requirement, not a style choice: the derived bucket's policy denies every
    writer that neither carries a ``TenantId`` principal tag nor matches
    ``pipe-role-*``, so a shared cluster task role cannot write a tenant's
    output. A live run proved it, failing with "explicit deny in a
    resource-based policy" after the transcode had already succeeded.

    These tests fail if someone reintroduces a shared task role here.
    """

    def test_no_task_role_is_created(self, template: Template):
        names = {
            r["Properties"].get("RoleName")
            for r in template.find_resources("AWS::IAM::Role").values()
        }
        assert "mlake-dev-pipeline-node-task" not in names
        # Only the ECS agent's execution role belongs to this construct.
        assert names == {"mlake-dev-pipeline-node-exec"}

    def test_construct_grants_no_tenant_data_access(self, template: Template):
        """The execution role pulls images and ships logs; nothing more.

        If a tenant-data statement (S3 object access, the SFN callback triad)
        appears here, a workload identity has crept back in.
        """
        sids = {
            stmt.get("Sid")
            for policy in template.find_resources("AWS::IAM::Policy").values()
            for stmt in policy["Properties"]["PolicyDocument"]["Statement"]
        }
        for forbidden in ("PipelineDataRW", "DerivedWrite", "SfnCallbacks", "KMSForBucketIO"):
            assert forbidden not in sids, (
                f"{forbidden} grants workload access from a shared role; it belongs "
                "on the per-pipeline role instead"
            )
