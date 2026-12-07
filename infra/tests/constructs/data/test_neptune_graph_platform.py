"""CDK template assertion tests for the NeptuneGraphPlatform construct.

Tests that the NeptuneGraphPlatform construct correctly:
- Creates a Neptune Serverless cluster sized from the resolved profile (capacity
  range, backups, deletion protection), with IAM auth, KMS and audit logs
- Creates one serverless writer plus ``reader_count`` readers, readers in other AZs
- Creates the security group (ingress 8182 from LambdaSG only)
- Creates IAM roles with least-privilege ``neptune-db`` permissions
- Creates SQS FIFO queues with DLQs (maxReceiveCount=3) and EventBridge rules
- Publishes SSM parameters at correct paths, with the read endpoint resolved
  from the sizing
- Creates NCU-utilization and buffer-cache alarms

"""

import pytest
from aws_cdk import App, Aspects, Environment, RemovalPolicy, Stack
from aws_cdk import aws_ec2 as ec2
from aws_cdk import aws_events as events
from aws_cdk import aws_kms as kms
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_sns as sns
from aws_cdk.assertions import Annotations, Match, Template
from cdk_nag import AwsSolutionsChecks

from constants import NeptuneClusterSizing, PlatformObservability
from constants import NeptuneServerlessProfiles as Profiles
from constructs.data.neptune import (
    NeptuneGraphPlatform,
    NeptuneGraphPlatformProps,
)
from constructs.data.neptune.graph_platform import parameter_group_family
from tests._consumer_routes import filter_pattern

DEV = Profiles.BY_NAME["dev"]
PRODUCTION = Profiles.BY_NAME["production"]


def _create_stack(
    environment: str = "dev",
    resource_prefix: str = "ml2",
    sizing: NeptuneClusterSizing = DEV,
    engine_version: str | None = None,
    removal_policy: RemovalPolicy = RemovalPolicy.DESTROY,
    account: str = "123456789012",
    region: str = "us-east-1",
    *,
    with_alarm_topic: bool = False,
    max_azs: int = 2,
) -> Stack:
    """Create a stack containing NeptuneGraphPlatform (identity worker wired)."""
    app = App()
    env = Environment(account=account, region=region)
    stack = Stack(app, "TestStack", env=env)

    # Create VPC
    vpc = ec2.Vpc(stack, "TestVpc", max_azs=max_azs)

    # Create Lambda security group
    lambda_sg = ec2.SecurityGroup(stack, "LambdaSG", vpc=vpc, description="Lambda SG")

    # Create KMS key
    kms_key = kms.Key(stack, "TestKmsKey")

    # Create EventBridge bus
    event_bus = events.EventBus(
        stack, "TestEventBus", event_bus_name=f"{resource_prefix}-{environment}-events"
    )

    alarm_topic: sns.ITopic | None = None
    if with_alarm_topic:
        alarm_topic = sns.Topic(
            stack,
            "AlarmTopic",
            topic_name=f"{resource_prefix}-{environment}-neptune-alarms",
        )

    construct = NeptuneGraphPlatform(
        stack,
        "Neptune",
        props=NeptuneGraphPlatformProps(
            environment=environment,
            resource_prefix=resource_prefix,
            vpc=vpc,
            lambda_sg=lambda_sg,
            kms_key=kms_key,
            event_bus=event_bus,
            sizing=sizing,
            engine_version=engine_version,
            removal_policy=removal_policy,
            alarm_topic=alarm_topic,
        ),
    )

    # Stand in for the OpenSearch domain that DataPlaneStack passes in
    # after SearchPlatform.finalize() in production. The endpoint and ARN
    # values are purely strings here; the resulting Lambda environment
    # variables and IAM resources reference them as such.
    fake_opensearch_endpoint = f"search-{resource_prefix}-{environment}.{region}.es.amazonaws.com"
    fake_opensearch_domain_arn = (
        f"arn:aws:es:{region}:{account}:domain/{resource_prefix}-{environment}-os"
    )
    fake_opensearch_layer = lambda_.LayerVersion.from_layer_version_arn(
        stack,
        "FakeOpenSearchClientLayer",
        f"arn:aws:lambda:{region}:{account}:layer:opensearch-client:1",
    )
    construct.add_identity_resolution_worker(
        opensearch_endpoint=fake_opensearch_endpoint,
        opensearch_domain_arn=fake_opensearch_domain_arn,
        opensearch_client_layer=fake_opensearch_layer,
    )

    return stack


#: A Region where EventsV2 is absent (``EventsV2.supported`` is False).
CLASSIC_ONLY_REGION = "af-south-1"


def _create_template(**kwargs) -> Template:
    return Template.from_stack(_create_stack(**kwargs))


@pytest.fixture
def template():
    return _create_template()


# ===========================================================================
# Cluster, instance and cdk-nag tests
# ===========================================================================


class TestCluster:
    """The Neptune Serverless cluster, sized from the resolved profile."""

    def test_dev_capacity_range(self, template):
        template.has_resource_properties(
            "AWS::Neptune::DBCluster",
            {
                "ServerlessScalingConfiguration": {
                    "MinCapacity": DEV.min_capacity_ncu,
                    "MaxCapacity": DEV.max_capacity_ncu,
                },
            },
        )

    def test_production_capacity_range(self):
        template = _create_template(sizing=PRODUCTION)
        template.has_resource_properties(
            "AWS::Neptune::DBCluster",
            {
                "ServerlessScalingConfiguration": {
                    "MinCapacity": PRODUCTION.min_capacity_ncu,
                    "MaxCapacity": PRODUCTION.max_capacity_ncu,
                },
                "BackupRetentionPeriod": PRODUCTION.backup_retention_days,
                "DeletionProtection": True,
            },
        )

    def test_is_private_encrypted_and_iam_authenticated(self, template):
        template.has_resource_properties(
            "AWS::Neptune::DBCluster",
            {
                "IamAuthEnabled": True,
                "StorageEncrypted": True,
                "KmsKeyId": Match.any_value(),
                "DBPort": 8182,
                "VpcSecurityGroupIds": Match.any_value(),
                "DBSubnetGroupName": Match.any_value(),
            },
        )

    def test_exports_audit_logs_with_audit_logging_enabled(self, template):
        template.has_resource_properties(
            "AWS::Neptune::DBCluster", {"EnableCloudwatchLogsExports": ["audit"]}
        )
        template.has_resource_properties(
            "AWS::Neptune::DBClusterParameterGroup",
            {
                "Family": "neptune1.4",
                "Parameters": Match.object_like({"neptune_enable_audit_log": "1"}),
            },
        )

    def test_cluster_name_follows_convention(self, template):
        template.has_resource_properties(
            "AWS::Neptune::DBCluster", {"DBClusterIdentifier": "ml2-dev-neptune"}
        )

    def test_dev_is_unprotected_and_destroyed_with_the_stack(self, template):
        clusters = template.find_resources("AWS::Neptune::DBCluster")
        (cluster,) = clusters.values()
        assert cluster["Properties"]["DeletionProtection"] is False
        assert cluster["DeletionPolicy"] == "Delete"

    def test_deletion_protection_keeps_a_final_snapshot(self):
        """A protected cluster is never deleted outright by a stack delete."""
        template = _create_template(sizing=PRODUCTION)
        (cluster,) = template.find_resources("AWS::Neptune::DBCluster").values()
        assert cluster["DeletionPolicy"] == "Snapshot"

    def test_pinned_engine_version_drives_the_parameter_family(self):
        template = _create_template(engine_version="1.3.2.0")
        template.has_resource_properties("AWS::Neptune::DBCluster", {"EngineVersion": "1.3.2.0"})
        template.has_resource_properties(
            "AWS::Neptune::DBClusterParameterGroup", {"Family": "neptune1.3"}
        )

    @pytest.mark.parametrize(
        ("version", "family"),
        [("1.4.8.1", "neptune1.4"), ("1.5.0.0", "neptune1.5"), ("1.2.1.0", "neptune1.2")],
    )
    def test_parameter_group_family(self, version, family):
        assert parameter_group_family(version) == family

    def test_unpinned_cluster_runs_the_default_engine_its_family_was_built_for(self, template):
        """Never leave the engine to the AWS default: a new default major line would no
        longer match the parameter group family and fail the deploy."""
        from constants import NeptuneGraph

        template.has_resource_properties(
            "AWS::Neptune::DBCluster", {"EngineVersion": NeptuneGraph.DEFAULT_ENGINE_VERSION}
        )
        template.has_resource_properties(
            "AWS::Neptune::DBClusterParameterGroup",
            {"Family": parameter_group_family(NeptuneGraph.DEFAULT_ENGINE_VERSION)},
        )

    def test_subnet_group_uses_private_subnets(self, template):
        template.has_resource_properties(
            "AWS::Neptune::DBSubnetGroup",
            {"DBSubnetGroupName": "ml2-dev-neptune", "SubnetIds": Match.any_value()},
        )


class TestPhysicalNames:
    """Every named Neptune resource follows ``{prefix}-{env}-neptune[-...]``.

    The CloudFormation-generated names (``neptunedbinstance-uug6bibfimuv``,
    ``<prefix>-<env>-DataPlaneStack-NeptuneNcuUtilizationAlarmE2BCE60F-...``) observed on the
    first deploy did not sort with the cluster or carry the environment.
    """

    def test_security_group(self, template):
        template.has_resource_properties(
            "AWS::EC2::SecurityGroup", {"GroupName": "ml2-dev-neptune"}
        )

    def test_parameter_group_name_carries_the_family(self, template):
        from constants import NeptuneGraph

        family = parameter_group_family(NeptuneGraph.DEFAULT_ENGINE_VERSION)
        template.has_resource_properties(
            "AWS::Neptune::DBClusterParameterGroup",
            {"Name": f"ml2-dev-neptune-{family.replace('.', '-')}", "Family": family},
        )

    def test_an_engine_family_change_renames_the_parameter_group(self):
        template = _create_template(engine_version="1.3.2.0")
        template.has_resource_properties(
            "AWS::Neptune::DBClusterParameterGroup", {"Name": "ml2-dev-neptune-neptune1-3"}
        )

    def test_writer_and_readers(self):
        template = _create_template(sizing=PRODUCTION)
        names = sorted(
            res["Properties"]["DBInstanceIdentifier"]
            for res in template.find_resources("AWS::Neptune::DBInstance").values()
        )
        expected = ["ml2-dev-neptune-writer"] + [
            f"ml2-dev-neptune-reader-{i + 1}" for i in range(PRODUCTION.reader_count)
        ]
        assert names == sorted(expected)

    def test_alarms(self, template):
        for suffix in ("ncu-utilization", "buffer-cache-hit-ratio"):
            template.has_resource_properties(
                "AWS::CloudWatch::Alarm", {"AlarmName": f"ml2-dev-neptune-{suffix}"}
            )

    def test_names_follow_the_prefix_and_environment(self):
        template = _create_template(environment="prod", resource_prefix="mlake")
        template.has_resource_properties(
            "AWS::Neptune::DBInstance", {"DBInstanceIdentifier": "mlake-prod-neptune-writer"}
        )
        template.has_resource_properties(
            "AWS::EC2::SecurityGroup", {"GroupName": "mlake-prod-neptune"}
        )


class TestAuditLogGroup:
    """The audit export lands in a group the stack owns: retained, tagged, deleted."""

    def test_group_is_the_one_neptune_exports_to_with_a_retention(self, template):
        template.has_resource_properties(
            "AWS::Logs::LogGroup",
            {
                "LogGroupName": "/aws/neptune/ml2-dev-neptune/audit",
                "RetentionInDays": Match.any_value(),
            },
        )

    def test_cluster_waits_for_the_group(self, template):
        (lid,) = [
            k
            for k, v in template.find_resources("AWS::Logs::LogGroup").items()
            if v["Properties"].get("LogGroupName") == "/aws/neptune/ml2-dev-neptune/audit"
        ]
        (cluster,) = template.find_resources("AWS::Neptune::DBCluster").values()
        assert lid in cluster.get("DependsOn", [])


class TestInstances:
    """Writer plus readers, all ``db.serverless``."""

    def test_dev_has_only_a_writer(self, template):
        template.resource_count_is("AWS::Neptune::DBInstance", 1)
        template.has_resource_properties(
            "AWS::Neptune::DBInstance",
            {"DBInstanceClass": "db.serverless", "AutoMinorVersionUpgrade": True},
        )

    def test_production_adds_its_readers(self):
        template = _create_template(sizing=PRODUCTION)
        template.resource_count_is("AWS::Neptune::DBInstance", 1 + PRODUCTION.reader_count)

    def test_a_reader_is_never_in_the_writers_az_when_another_exists(self):
        template = _create_template(sizing=PRODUCTION)
        instances = template.find_resources("AWS::Neptune::DBInstance")
        azs = {lid: res["Properties"].get("AvailabilityZone") for lid, res in instances.items()}
        writer_az = next(az for lid, az in azs.items() if "Writer" in lid)
        reader_azs = [az for lid, az in azs.items() if "Reader" in lid]
        assert writer_az is not None
        assert reader_azs and all(az != writer_az for az in reader_azs)

    def test_single_az_vpc_leaves_placement_to_neptune(self):
        template = _create_template(sizing=PRODUCTION, max_azs=1)
        for res in template.find_resources("AWS::Neptune::DBInstance").values():
            assert "AvailabilityZone" not in res["Properties"]


class TestNagFindings:
    """cdk-nag's Neptune checks: suppressed only for the sizing that fails them."""

    @staticmethod
    def _neptune_findings(stack: Stack, kind: str) -> set[str]:
        Aspects.of(stack).add(AwsSolutionsChecks())
        annotations = Annotations.from_stack(stack)
        found = (
            annotations.find_error("*", Match.string_like_regexp("AwsSolutions-N"))
            if kind == "error"
            else annotations.find_warning("*", Match.string_like_regexp("AwsSolutions-N"))
        )
        return {str(f.entry.data).split(":")[0] for f in found}

    def test_dev_sizing_reports_no_neptune_errors(self):
        assert self._neptune_findings(_create_stack(sizing=DEV), "error") == set()

    def test_production_sizing_reports_no_neptune_errors(self):
        assert self._neptune_findings(_create_stack(sizing=PRODUCTION), "error") == set()

    @staticmethod
    def _suppressed(sizing: NeptuneClusterSizing) -> set[str]:
        (cluster,) = (
            _create_template(sizing=sizing).find_resources("AWS::Neptune::DBCluster").values()
        )
        rules = cluster.get("Metadata", {}).get("cdk_nag", {}).get("rules_to_suppress", [])
        return {rule["id"] for rule in rules}

    def test_dev_suppresses_exactly_multi_az_and_backup_retention(self):
        assert self._suppressed(DEV) == {"AwsSolutions-N1", "AwsSolutions-N3"}

    def test_production_suppresses_nothing(self):
        """A production-sized cluster that regressed must still report."""
        assert self._suppressed(PRODUCTION) == set()

    def test_a_reader_with_short_backups_suppresses_only_retention(self):
        sizing = NeptuneClusterSizing(
            min_capacity_ncu=1.0,
            max_capacity_ncu=8.0,
            reader_count=1,
            backup_retention_days=3,
            deletion_protection=False,
            route_reads_to_readers=True,
        )
        assert self._suppressed(sizing) == {"AwsSolutions-N3"}


# ===========================================================================
# Security Group Tests
# ===========================================================================


class TestSecurityGroup:
    """Tests for the NeptuneSG security group."""

    def test_security_group_is_created(self, template):
        """A security group for the Neptune cluster is created."""
        template.has_resource_properties(
            "AWS::EC2::SecurityGroup",
            {
                "GroupDescription": "Neptune graph cluster - HTTPS from Lambda on port 8182",
            },
        )

    def test_security_group_ingress_on_port_8182(self, template):
        """Security group allows ingress on port 8182 from LambdaSG."""
        template.has_resource_properties(
            "AWS::EC2::SecurityGroupIngress",
            {
                "IpProtocol": "tcp",
                "FromPort": 8182,
                "ToPort": 8182,
                "Description": "Allow HTTPS from LambdaSG on port 8182",
            },
        )

    def test_security_group_no_all_outbound(self, template):
        """Security group does not allow all outbound traffic."""
        # The NeptuneSG is created with allow_all_outbound=False
        # CDK sets this as a property on the security group
        template.has_resource_properties(
            "AWS::EC2::SecurityGroup",
            {
                "GroupDescription": "Neptune graph cluster - HTTPS from Lambda on port 8182",
                "SecurityGroupEgress": [
                    {
                        "CidrIp": "255.255.255.255/32",
                        "Description": "Disallow all traffic",
                        "IpProtocol": "icmp",
                        "FromPort": 252,
                        "ToPort": 86,
                    }
                ],
            },
        )


# ===========================================================================
# IAM Role Tests
# ===========================================================================


class TestIAMRoles:
    """Tests for the Neptune IAM roles."""

    def test_read_role_has_correct_permissions(self, template):
        """Read role has the read-only neptune-db data actions."""
        template.has_resource_properties(
            "AWS::IAM::Policy",
            {
                "PolicyDocument": {
                    "Statement": Match.array_with(
                        [
                            Match.object_like(
                                {
                                    "Action": [
                                        "neptune-db:ReadDataViaQuery",
                                        "neptune-db:GetQueryStatus",
                                        "neptune-db:GetGraphSummary",
                                    ],
                                    "Effect": "Allow",
                                }
                            ),
                        ]
                    ),
                },
            },
        )

    def test_write_role_has_correct_permissions(self, template):
        """Write role has the read/write/delete neptune-db data actions."""
        template.has_resource_properties(
            "AWS::IAM::Policy",
            {
                "PolicyDocument": {
                    "Statement": Match.array_with(
                        [
                            Match.object_like(
                                {
                                    "Action": [
                                        "neptune-db:ReadDataViaQuery",
                                        "neptune-db:WriteDataViaQuery",
                                        "neptune-db:DeleteDataViaQuery",
                                        "neptune-db:GetQueryStatus",
                                        "neptune-db:CancelQuery",
                                    ],
                                    "Effect": "Allow",
                                }
                            ),
                        ]
                    ),
                },
            },
        )

    def test_read_role_assumed_by_lambda(self, template):
        """Read role can be assumed by Lambda service."""
        template.has_resource_properties(
            "AWS::IAM::Role",
            {
                "AssumeRolePolicyDocument": {
                    "Statement": Match.array_with(
                        [
                            Match.object_like(
                                {
                                    "Action": "sts:AssumeRole",
                                    "Effect": "Allow",
                                    "Principal": {
                                        "Service": "lambda.amazonaws.com",
                                    },
                                }
                            ),
                        ]
                    ),
                },
                "Description": "Read-only access to the Neptune graph for domain API Lambdas",
            },
        )

    def test_write_role_assumed_by_lambda(self, template):
        """Write role can be assumed by Lambda service."""
        template.has_resource_properties(
            "AWS::IAM::Role",
            {
                "AssumeRolePolicyDocument": {
                    "Statement": Match.array_with(
                        [
                            Match.object_like(
                                {
                                    "Action": "sts:AssumeRole",
                                    "Effect": "Allow",
                                    "Principal": {
                                        "Service": "lambda.amazonaws.com",
                                    },
                                }
                            ),
                        ]
                    ),
                },
                "Description": "Read/write/delete access to the Neptune graph for sync workers",
            },
        )

    def test_read_role_has_exactly_3_neptune_actions(self, template):
        """Read role policy has exactly 3 neptune-db actions (least privilege)."""
        template_json = template.to_json()
        resources = template_json.get("Resources", {})
        for _rid, res in resources.items():
            if res.get("Type") == "AWS::IAM::Policy":
                statements = (
                    res.get("Properties", {}).get("PolicyDocument", {}).get("Statement", [])
                )
                for stmt in statements:
                    actions = stmt.get("Action", [])
                    if isinstance(actions, list) and "neptune-db:GetGraphSummary" in actions:
                        assert len(actions) == 3
                        assert not any(a.startswith("neptune-db:Write") for a in actions)
                        return
        pytest.fail("Read role policy with GetGraphSummary not found")

    def test_write_role_has_exactly_5_neptune_actions(self, template):
        """Write role policy has exactly 5 neptune-db actions (least privilege)."""
        template_json = template.to_json()
        resources = template_json.get("Resources", {})
        for _rid, res in resources.items():
            if res.get("Type") == "AWS::IAM::Policy":
                statements = (
                    res.get("Properties", {}).get("PolicyDocument", {}).get("Statement", [])
                )
                for stmt in statements:
                    actions = stmt.get("Action", [])
                    if isinstance(actions, list) and "neptune-db:DeleteDataViaQuery" in actions:
                        assert len(actions) == 5
                        return
        pytest.fail("Write role policy with DeleteDataViaQuery not found")

    def test_data_actions_are_scoped_to_the_cluster_resource_id(self, template):
        """Both roles are granted on ``neptune-db:...:<cluster resource id>/*``, not ``*``."""
        found = 0
        for res in template.find_resources("AWS::IAM::Policy").values():
            for stmt in res["Properties"]["PolicyDocument"]["Statement"]:
                actions = stmt.get("Action", [])
                actions = [actions] if isinstance(actions, str) else actions
                if not any(a.startswith("neptune-db:") for a in actions):
                    continue
                resource = str(stmt["Resource"])
                assert "neptune-db" in resource
                assert "ClusterResourceId" in resource
                found += 1
        assert found == 2


# ===========================================================================
# SQS FIFO Queue Tests
# ===========================================================================


class TestSQSQueue:
    """Tests for the GraphSyncQueue SQS FIFO queue and DLQ."""

    def test_main_queue_is_fifo(self, template):
        """GraphSyncQueue is a FIFO queue."""
        template.has_resource_properties(
            "AWS::SQS::Queue",
            {
                "QueueName": "ml2-dev-graph-sync.fifo",
                "FifoQueue": True,
            },
        )

    def test_main_queue_has_content_based_deduplication(self, template):
        """GraphSyncQueue has content-based deduplication enabled."""
        template.has_resource_properties(
            "AWS::SQS::Queue",
            {
                "QueueName": "ml2-dev-graph-sync.fifo",
                "ContentBasedDeduplication": True,
            },
        )

    def test_main_queue_has_dlq_with_max_receive_3(self, template):
        """GraphSyncQueue has DLQ with maxReceiveCount of 3."""
        template.has_resource_properties(
            "AWS::SQS::Queue",
            {
                "QueueName": "ml2-dev-graph-sync.fifo",
                "RedrivePolicy": Match.object_like(
                    {
                        "maxReceiveCount": 3,
                    }
                ),
            },
        )

    def test_main_queue_has_6_minute_visibility_timeout(self, template):
        """GraphSyncQueue has 6-minute visibility timeout."""
        template.has_resource_properties(
            "AWS::SQS::Queue",
            {
                "QueueName": "ml2-dev-graph-sync.fifo",
                "VisibilityTimeout": 360,
            },
        )

    def test_dlq_is_fifo(self, template):
        """DLQ is a FIFO queue."""
        template.has_resource_properties(
            "AWS::SQS::Queue",
            {
                "QueueName": "ml2-dev-graph-sync-dlq.fifo",
                "FifoQueue": True,
            },
        )

    def test_dlq_has_14_day_retention(self, template):
        """DLQ has 14-day message retention."""
        template.has_resource_properties(
            "AWS::SQS::Queue",
            {
                "QueueName": "ml2-dev-graph-sync-dlq.fifo",
                "MessageRetentionPeriod": 1209600,
            },
        )


# ===========================================================================
# EventBridge Rule Tests
# ===========================================================================


class TestEventBridgeRule:
    """Tests for the EventBridge rule routing domain events to GraphSyncQueue."""

    @pytest.fixture
    def template(self):
        """A Region without EventsV2, where the classic rule still feeds the queue."""
        return _create_template(region=CLASSIC_ONLY_REGION)

    def test_rule_has_correct_name(self, template):
        """EventBridge rule name follows naming convention."""
        template.has_resource_properties(
            "AWS::Events::Rule",
            {
                "Name": "ml2-dev-graph-sync-rule",
            },
        )

    def test_rule_matches_correct_event_sources(self, template):
        """EventBridge rule matches 3 event sources."""
        template.has_resource_properties(
            "AWS::Events::Rule",
            {
                "EventPattern": Match.object_like(
                    {
                        "source": [
                            "media-lake.entities",
                            "media-lake.assets",
                            "media-lake.collections",
                        ],
                    }
                ),
            },
        )

    def test_rule_matches_all_event_types(self, template):
        """EventBridge rule matches every catalogued graph-sync event type.

        Asserted against the constants registry rather than a copy of the list:
        a hardcoded copy silently rotted when the hard-purge event was corrected
        to ``AssetPermanentlyDeleted`` (the old ``AssetDeleted`` was never
        emitted), so the test failed on a rule that was actually right.
        """
        from constants import NeptuneGraph

        template.has_resource_properties(
            "AWS::Events::Rule",
            {
                "EventPattern": Match.object_like(
                    {"detail-type": list(NeptuneGraph.GRAPH_SYNC_EVENT_TYPES)},
                ),
            },
        )

    def test_rule_targets_sqs_queue(self, template):
        """EventBridge rule targets the GraphSyncQueue."""
        template.has_resource_properties(
            "AWS::Events::Rule",
            {
                "Name": "ml2-dev-graph-sync-rule",
                "Targets": Match.array_with(
                    [
                        Match.object_like(
                            {
                                "Arn": Match.any_value(),
                            }
                        ),
                    ]
                ),
            },
        )

    def test_rule_is_on_app_event_bus(self, template):
        """EventBridge rule is on the application event bus."""
        template.has_resource_properties(
            "AWS::Events::Rule",
            {
                "Name": "ml2-dev-graph-sync-rule",
                "EventBusName": Match.any_value(),
            },
        )


# ===========================================================================
# SSM Parameter Tests
# ===========================================================================


class TestSSMParameters:
    """Tests for SSM parameters published by the construct."""

    @pytest.mark.parametrize(
        "name",
        [
            "/ml2/dev/neptune/writer-endpoint",
            "/ml2/dev/neptune/read-endpoint",
            "/ml2/dev/neptune/port",
            "/ml2/dev/neptune/cluster-resource-id",
            "/ml2/dev/neptune/read-role-arn",
            "/ml2/dev/neptune/write-role-arn",
            # person-faces the identity-review queue handoff to the entities
            # stack's identity_proposals worker.
            "/ml2/dev/neptune/identity-review-queue-arn",
            "/ml2/dev/neptune/identity-review-queue-url",
        ],
    )
    def test_ssm_parameter_is_published(self, template, name):
        template.has_resource_properties("AWS::SSM::Parameter", {"Name": name, "Type": "String"})

    def test_eight_ssm_parameters_created(self, template):
        template.resource_count_is("AWS::SSM::Parameter", 8)

    @staticmethod
    def _param_value(template: Template, name: str):
        params = template.find_resources("AWS::SSM::Parameter", {"Properties": {"Name": name}})
        (param,) = params.values()
        return param["Properties"]["Value"]

    def test_dev_reads_go_to_the_writer(self, template):
        """With no reader routing, the read endpoint IS the writer endpoint."""
        read = self._param_value(template, "/ml2/dev/neptune/read-endpoint")
        assert read["Fn::GetAtt"][1] == "Endpoint"

    def test_production_reads_go_to_the_reader_endpoint(self):
        template = _create_template(sizing=PRODUCTION)
        read = self._param_value(template, "/ml2/dev/neptune/read-endpoint")
        writer = self._param_value(template, "/ml2/dev/neptune/writer-endpoint")
        assert read["Fn::GetAtt"][1] == "ReadEndpoint"
        assert writer["Fn::GetAtt"][1] == "Endpoint"


# ===========================================================================
# GraphSyncWorker Lambda Tests
# ===========================================================================


class TestNoEmbeddingWorker:
    """Entity vectors moved to OpenSearch; the graph construct no longer embeds."""

    def test_no_embedding_queue_or_worker(self, template):
        for lid in template.to_json()["Resources"]:
            assert "Embedding" not in lid, lid

    def test_write_role_has_no_bedrock_or_dynamodb(self, template):
        """No embedding access, and DynamoDB only as the one state read below.

        The single DynamoDB statement is the worker's consistent ``GetItem`` on the
        entities table's ``CORE`` row (``GRAPH_SYNC_CHECK_ENTITY_STATE``), so a late
        event cannot recreate the vertex of a trashed or purged entity.
        """
        dynamo = []
        for res in template.find_resources("AWS::IAM::Policy").values():
            for stmt in res["Properties"]["PolicyDocument"]["Statement"]:
                actions = stmt.get("Action", [])
                actions = [actions] if isinstance(actions, str) else actions
                assert not any(a.startswith("bedrock:") for a in actions)
                dynamo.extend(a for a in actions if a.startswith("dynamodb:"))
        assert dynamo == ["dynamodb:GetItem"]


class TestGraphSyncWorker:
    """Tests for the GraphSyncWorker Lambda deployment."""

    def test_lambda_has_sqs_event_source(self, template):
        """GraphSyncWorker has SQS event source mapping with batch size 10."""
        template.has_resource_properties(
            "AWS::Lambda::EventSourceMapping",
            {
                "BatchSize": 10,
            },
        )

    def test_lambda_reports_batch_item_failures(self, template):
        """GraphSyncWorker reports batch item failures for partial retry."""
        template.has_resource_properties(
            "AWS::Lambda::EventSourceMapping",
            {
                "FunctionResponseTypes": ["ReportBatchItemFailures"],
            },
        )

    def test_dlq_alarm_is_created(self, template):
        """The stuck-message backstop exists for the DLQ even with no alarm topic.

        This fixture builds the construct without a topic, so only the backstop
        is created (the escalation alarm needs somewhere to publish). It fires on
        a message older than one escalator receive cycle. The alarm this replaced
        used threshold 1 on depth, so a single dead message never fired it.
        """
        template.has_resource_properties(
            "AWS::CloudWatch::Alarm",
            {
                "MetricName": "ApproximateAgeOfOldestMessage",
                "Threshold": PlatformObservability.ESCALATOR_DLQ_VISIBILITY_TIMEOUT_SECONDS
                + PlatformObservability.DLQ_STUCK_GRACE_SECONDS,
                "ComparisonOperator": "GreaterThanThreshold",
                "EvaluationPeriods": 1,
            },
        )

    def test_writer_endpoint_env_vars(self, template):
        """GraphSyncWorker writes, so it is given the writer endpoint and port."""
        functions = template.find_resources("AWS::Lambda::Function")
        workers = [res for lid, res in functions.items() if "GraphSyncWorker" in lid]
        assert len(workers) == 1
        env_vars = workers[0]["Properties"]["Environment"]["Variables"]
        assert env_vars["NEPTUNE_ENDPOINT"]["Fn::GetAtt"][1] == "Endpoint"
        assert env_vars["NEPTUNE_PORT"] == "8182"

    def _worker_env(self, template) -> dict:
        functions = template.find_resources("AWS::Lambda::Function")
        (worker,) = [res for lid, res in functions.items() if "GraphSyncWorker" in lid]
        return worker["Properties"]["Environment"]["Variables"]

    def test_checks_entity_state_before_recreating_a_vertex(self, template):
        """A late EntityCreated must not resurrect a trashed or purged entity."""
        env_vars = self._worker_env(template)
        assert env_vars["GRAPH_SYNC_CHECK_ENTITY_STATE"] == "1"
        assert env_vars["ENTITIES_DATA_TABLE_NAME"] == "ml2-dev-entities-data"

    def test_entity_table_grant_is_one_read_action_on_the_one_table(self, template):
        grants = [
            stmt
            for res in template.find_resources("AWS::IAM::Policy").values()
            for stmt in res["Properties"]["PolicyDocument"]["Statement"]
            if any(
                "entities-data" in str(r)
                for r in (
                    stmt["Resource"] if isinstance(stmt["Resource"], list) else [stmt["Resource"]]
                )
            )
        ]
        assert len(grants) == 1
        assert grants[0]["Action"] == "dynamodb:GetItem"
        assert grants[0]["Effect"] == "Allow"
        assert not str(grants[0]["Resource"]).endswith("/*")  # not the table's indexes

    def test_the_names_follow_the_entity_stack_table_naming(self):
        """The table is created in another stack; the name must match its convention."""
        from constants import NeptuneGraph, ResourceNames

        assert (
            ResourceNames.table_name(NeptuneGraph.ENTITIES_DATA_TABLE_NAME, "dev", "ml2")
            == "ml2-dev-entities-data"
        )

    def test_a_different_prefix_and_environment_change_the_name(self):
        env_vars = self._worker_env(_create_template(environment="prod", resource_prefix="acme"))
        assert env_vars["ENTITIES_DATA_TABLE_NAME"] == "acme-prod-entities-data"


# ===========================================================================
# IdentityResolutionWorker Tests
# ===========================================================================


class TestIdentityResolutionQueue:
    """Tests for the EntitiesIdentityResolutionQueue SQS FIFO queue and DLQ."""

    def test_main_queue_is_fifo(self, template):
        """EntitiesIdentityResolutionQueue is a FIFO queue."""
        template.has_resource_properties(
            "AWS::SQS::Queue",
            {
                "QueueName": "ml2-dev-entities-identity-resolution.fifo",
                "FifoQueue": True,
            },
        )

    def test_main_queue_has_content_based_deduplication(self, template):
        """EntitiesIdentityResolutionQueue has content-based deduplication enabled."""
        template.has_resource_properties(
            "AWS::SQS::Queue",
            {
                "QueueName": "ml2-dev-entities-identity-resolution.fifo",
                "ContentBasedDeduplication": True,
            },
        )

    def test_main_queue_has_dlq_with_max_receive_3(self, template):
        """EntitiesIdentityResolutionQueue has DLQ with maxReceiveCount of 3."""
        template.has_resource_properties(
            "AWS::SQS::Queue",
            {
                "QueueName": "ml2-dev-entities-identity-resolution.fifo",
                "RedrivePolicy": Match.object_like({"maxReceiveCount": 3}),
            },
        )

    def test_main_queue_has_6_minute_visibility_timeout(self, template):
        """EntitiesIdentityResolutionQueue has 6-minute visibility timeout."""
        template.has_resource_properties(
            "AWS::SQS::Queue",
            {
                "QueueName": "ml2-dev-entities-identity-resolution.fifo",
                "VisibilityTimeout": 360,
            },
        )

    def test_dlq_is_fifo(self, template):
        """EntitiesIdentityResolutionDLQ is a FIFO queue."""
        template.has_resource_properties(
            "AWS::SQS::Queue",
            {
                "QueueName": "ml2-dev-entities-identity-resolution-dlq.fifo",
                "FifoQueue": True,
            },
        )

    def test_dlq_has_14_day_retention(self, template):
        """EntitiesIdentityResolutionDLQ retains messages for 14 days."""
        template.has_resource_properties(
            "AWS::SQS::Queue",
            {
                "QueueName": "ml2-dev-entities-identity-resolution-dlq.fifo",
                "MessageRetentionPeriod": 1209600,
            },
        )


class TestIdentityResolutionEventBridgeRule:
    """Tests for the EventBridge rule routing EntityCreated events to the resolution queue."""

    @pytest.fixture
    def template(self):
        """A Region without EventsV2, where the classic rule still feeds the queue."""
        return _create_template(region=CLASSIC_ONLY_REGION)

    def test_rule_has_correct_name(self, template):
        """Identity-resolution EventBridge rule uses the standard naming convention."""
        template.has_resource_properties(
            "AWS::Events::Rule",
            {
                "Name": "ml2-dev-entities-identity-resolution-rule",
            },
        )

    def test_rule_filters_to_entities_source_only(self, template):
        """Identity-resolution rule only matches the media-lake.entities source."""
        template.has_resource_properties(
            "AWS::Events::Rule",
            {
                "Name": "ml2-dev-entities-identity-resolution-rule",
                "EventPattern": Match.object_like(
                    {
                        "source": ["media-lake.entities"],
                    }
                ),
            },
        )

    def test_rule_filters_to_entity_created_only(self, template):
        """Identity-resolution rule only matches EntityCreated events."""
        template.has_resource_properties(
            "AWS::Events::Rule",
            {
                "Name": "ml2-dev-entities-identity-resolution-rule",
                "EventPattern": Match.object_like(
                    {
                        "detail-type": ["EntityCreated"],
                    }
                ),
            },
        )

    def test_rule_targets_resolution_queue(self, template):
        """Identity-resolution rule targets the EntitiesIdentityResolutionQueue."""
        template.has_resource_properties(
            "AWS::Events::Rule",
            {
                "Name": "ml2-dev-entities-identity-resolution-rule",
                "Targets": Match.array_with(
                    [
                        Match.object_like(
                            {
                                "Arn": Match.any_value(),
                                "SqsParameters": Match.object_like(
                                    {"MessageGroupId": "entities-identity-resolution"},
                                ),
                            }
                        ),
                    ]
                ),
            },
        )


class TestIdentityResolutionWorkerLambda:
    """Tests for the IdentityResolutionWorker Lambda deployment."""

    def _find_identity_resolution_lambda(self, template) -> dict:
        """Locate the IdentityResolutionWorker Lambda: the only one here that reads OpenSearch."""
        functions = template.find_resources("AWS::Lambda::Function")
        candidates = [
            res
            for res in functions.values()
            if "OPENSEARCH_ENDPOINT"
            in (res.get("Properties", {}).get("Environment", {}).get("Variables", {}))
        ]
        assert len(candidates) == 1, (
            f"Expected exactly one Lambda with OPENSEARCH_ENDPOINT, found {len(candidates)}"
        )
        return candidates[0]

    def test_identity_resolution_lambda_exists(self, template):
        """An application Lambda is created for the IdentityResolutionWorker."""
        self._find_identity_resolution_lambda(template)

    def test_identity_resolution_worker_has_neptune_env_vars(self, template):
        """IdentityResolutionWorker only reads, so it gets the read endpoint and port."""
        worker = self._find_identity_resolution_lambda(template)
        env_vars = worker.get("Properties", {}).get("Environment", {}).get("Variables", {})
        assert "NEPTUNE_ENDPOINT" in env_vars
        assert env_vars["NEPTUNE_PORT"] == "8182"

    def test_identity_resolution_worker_reads_from_the_reader_when_routed(self):
        template = _create_template(sizing=PRODUCTION)
        worker = self._find_identity_resolution_lambda(template)
        env_vars = worker["Properties"]["Environment"]["Variables"]
        assert env_vars["NEPTUNE_ENDPOINT"]["Fn::GetAtt"][1] == "ReadEndpoint"

    def test_identity_resolution_worker_has_opensearch_env_vars(self, template):
        """IdentityResolutionWorker has OPENSEARCH_ENDPOINT and OPENSEARCH_REGION env vars."""
        worker = self._find_identity_resolution_lambda(template)
        env_vars = worker.get("Properties", {}).get("Environment", {}).get("Variables", {})
        assert "OPENSEARCH_ENDPOINT" in env_vars
        assert "OPENSEARCH_REGION" in env_vars

    def test_identity_resolution_worker_runs_in_vpc(self, template):
        """IdentityResolutionWorker has VpcConfig so it can reach the Neptune cluster."""
        worker = self._find_identity_resolution_lambda(template)
        vpc_config = worker.get("Properties", {}).get("VpcConfig")
        assert vpc_config is not None
        assert "SecurityGroupIds" in vpc_config
        assert "SubnetIds" in vpc_config

    def test_identity_resolution_worker_uses_background_profile(self, template):
        """IdentityResolutionWorker uses BACKGROUND profile (1024 MB / 300 s)."""
        worker = self._find_identity_resolution_lambda(template)
        properties = worker.get("Properties", {})
        assert properties.get("MemorySize") == 1024
        assert properties.get("Timeout") == 300

    def test_eshttp_get_permission_attached_to_read_role(self, template):
        """Read role has es:ESHttpGet/Post permissions for Pass 1 OpenSearch keyword match."""
        policies = template.find_resources("AWS::IAM::Policy")
        found = False
        for pres in policies.values():
            statements = pres.get("Properties", {}).get("PolicyDocument", {}).get("Statement", [])
            for stmt in statements:
                actions = stmt.get("Action", [])
                if isinstance(actions, list) and (
                    "es:ESHttpGet" in actions and "es:ESHttpPost" in actions
                ):
                    found = True
                    break
            if found:
                break
        assert found, "Expected es:ESHttpGet and es:ESHttpPost on the read role"

    def test_eshttp_resources_scoped_to_entities_indices(self, template):
        """es:ESHttp* resource ARNs are scoped to the tenants' entities indices."""
        policies = template.find_resources("AWS::IAM::Policy")
        found = False
        for pres in policies.values():
            statements = pres.get("Properties", {}).get("PolicyDocument", {}).get("Statement", [])
            for stmt in statements:
                actions = stmt.get("Action", [])
                if isinstance(actions, list) and "es:ESHttpGet" in actions:
                    resources = str(stmt.get("Resource", ""))
                    if "entities_*" in resources:
                        found = True
                        break
            if found:
                break
        assert found, "Expected es:ESHttp* resources to be scoped to entities_* indices"

    def test_both_workers_have_event_source_mappings(self, template):
        """Graph sync and identity resolution each consume their queue."""
        template.resource_count_is("AWS::Lambda::EventSourceMapping", 2)

    def test_review_queue_url_env_var_set(self, template):
        """IdentityResolutionWorker has REVIEW_QUEUE_URL env var for Pass 3 review path."""
        worker = self._find_identity_resolution_lambda(template)
        env_vars = worker.get("Properties", {}).get("Environment", {}).get("Variables", {})
        assert "REVIEW_QUEUE_URL" in env_vars, (
            "IdentityResolutionWorker must have REVIEW_QUEUE_URL env var for Pass 3"
        )

    def test_review_queue_is_standard_not_fifo(self, template):
        """The Pass 3 review queue is standard (not FIFO) and named correctly."""
        # The resolver enqueues review messages without a MessageGroupId, so
        # the queue must be standard rather than FIFO.
        template.has_resource_properties(
            "AWS::SQS::Queue",
            {
                "QueueName": "ml2-dev-entities-identity-resolution-review",
            },
        )
        # And that queue must NOT be FIFO. Find the resource and assert.
        queues = template.find_resources("AWS::SQS::Queue")
        review_q = [
            q
            for q in queues.values()
            if q.get("Properties", {}).get("QueueName")
            == "ml2-dev-entities-identity-resolution-review"
        ]
        assert len(review_q) == 1
        assert review_q[0].get("Properties", {}).get("FifoQueue") is not True

    def test_review_queue_has_dlq(self, template):
        """The Pass 3 review queue has a DLQ with maxReceiveCount=3."""
        template.has_resource_properties(
            "AWS::SQS::Queue",
            {
                "QueueName": "ml2-dev-entities-identity-resolution-review",
                "RedrivePolicy": Match.object_like({"maxReceiveCount": 3}),
            },
        )
        # And the DLQ itself exists with 14-day retention.
        template.has_resource_properties(
            "AWS::SQS::Queue",
            {
                "QueueName": "ml2-dev-entities-identity-resolution-review-dlq",
                "MessageRetentionPeriod": 1209600,
            },
        )

    def test_sqs_send_message_permission_to_review_queue(self, template):
        """Read role has sqs:SendMessage on the review queue for Pass 3 routing."""
        policies = template.find_resources("AWS::IAM::Policy")
        found = False
        for pres in policies.values():
            statements = pres.get("Properties", {}).get("PolicyDocument", {}).get("Statement", [])
            for stmt in statements:
                actions = stmt.get("Action", [])
                if not isinstance(actions, list):
                    actions = [actions]
                if any("sqs:SendMessage" in a for a in actions if isinstance(a, str)):
                    resources = str(stmt.get("Resource", ""))
                    if "EntitiesIdentityResolutionReviewQueue" in resources:
                        found = True
                        break
            if found:
                break
        assert found, "Expected sqs:SendMessage on the review queue for Pass 3 review-routing"

    def test_eventbridge_put_events_permission_attached(self, template):
        """Read role has events:PutEvents on the app event bus for Pass 3 auto-merge."""
        policies = template.find_resources("AWS::IAM::Policy")
        found = False
        for pres in policies.values():
            statements = pres.get("Properties", {}).get("PolicyDocument", {}).get("Statement", [])
            for stmt in statements:
                actions = stmt.get("Action", [])
                if not isinstance(actions, list):
                    actions = [actions]
                if any(a == "events:PutEvents" for a in actions if isinstance(a, str)):
                    found = True
                    break
            if found:
                break
        assert found, (
            "Expected events:PutEvents on the read role so Pass 3 can publish "
            "EntityMerged events for auto-merge"
        )


# ===========================================================================
# CloudWatch Alarms
# ===========================================================================


def _all_alarms(template: Template) -> dict[str, dict]:
    """Every alarm in the template, keyed by logical id."""
    return {
        aid: body.get("Properties", {})
        for aid, body in template.find_resources("AWS::CloudWatch::Alarm").items()
    }


def _alarms_excluding_per_function(template: Template) -> dict[str, dict]:
    """The alarms this construct creates itself, excluding per-function Lambda alarms.

    ``BaseLambdaConstruct`` alarms every function it builds on ``Errors`` and
    ``Throttles``, so a template containing workers contains those alarms too. They are
    not this construct's concern: they belong to the Lambda, publish to the platform
    alarm topic rather than to any topic passed in here, and are covered by
    ``tests/unit/constructs/test_lambda_factory_alarms.py``.

    Filtering by namespace rather than by logical id keeps this stable as workers are
    added or renamed.
    """
    return {
        aid: props
        for aid, props in _all_alarms(template).items()
        if props.get("Namespace") != "AWS/Lambda" and not _is_v2_delivery_alarm(props)
    }


def _is_v2_delivery_alarm(props: dict) -> bool:
    """An alarm of a V2 subscription's delivery path (subscriber metrics or its
    transport DLQ). Counted by ``TestEventsV2Subscribers``, not by the counts above,
    which describe the graph platform itself and do not change per Region."""
    name = str(props.get("AlarmName", ""))
    return props.get("Namespace") == "AWS/EventsV2" or "-v2-delivery" in name


def _sqs_alarm_for_queue_logical_id_substring(
    template: Template, logical_id_substring: str
) -> tuple[str, dict] | None:
    """Find the SQS-based CloudWatch alarm whose QueueName dimension references
    a queue whose logical id contains ``logical_id_substring``.

    SQS alarm dimensions store the queue name as a CFN ``Fn::GetAtt`` against
    the queue's logical id, which is the only way to identify the alarm in
    the synthesized template. Returns ``(alarm_logical_id, properties)`` or
    ``None`` if no match is found.
    """
    alarms = template.find_resources("AWS::CloudWatch::Alarm")
    for aid, res in alarms.items():
        props = res.get("Properties", {})
        if props.get("Namespace") != "AWS/SQS":
            continue
        for dim in props.get("Dimensions", []) or []:
            value = dim.get("Value")
            if not isinstance(value, dict):
                continue
            get_att = value.get("Fn::GetAtt")
            if (
                isinstance(get_att, list)
                and len(get_att) == 2
                and logical_id_substring in get_att[0]
            ):
                return aid, props
    return None


class TestCloudWatchAlarms:
    """Tests for the CloudWatch alarms created by the construct."""

    # Every DLQ alarm here is now produced by ManagedQueue, so the logical ids are
    # the construct's ``…Dlq`` children and the threshold is "more than zero"
    # rather than the old "more than one" (which never fired on a single message).
    @pytest.mark.parametrize(
        "dlq_logical_id_substring",
        [
            "GraphSyncDlq",
            "EntitiesIdentityResolutionDlq",
            "EntitiesIdentityResolutionReviewDlq",
        ],
    )
    def test_every_dlq_has_a_depth_alarm(self, template, dlq_logical_id_substring):
        match = _sqs_alarm_for_queue_logical_id_substring(template, dlq_logical_id_substring)
        assert match is not None, f"Expected an alarm referencing {dlq_logical_id_substring}"
        _aid, props = match
        assert props["MetricName"] == "ApproximateAgeOfOldestMessage"
        assert props["Namespace"] == "AWS/SQS"
        assert (
            props["Threshold"]
            == PlatformObservability.ESCALATOR_DLQ_VISIBILITY_TIMEOUT_SECONDS
            + PlatformObservability.DLQ_STUCK_GRACE_SECONDS
        )
        assert props["ComparisonOperator"] == "GreaterThanThreshold"
        assert props["EvaluationPeriods"] == 1

    def test_ncu_utilization_alarm_exists(self, template):
        """Sustained capacity near max_capacity_ncu alarms."""
        template.has_resource_properties(
            "AWS::CloudWatch::Alarm",
            {
                "Namespace": "AWS/Neptune",
                "MetricName": "NCUUtilization",
                "Threshold": 80,
                "ComparisonOperator": "GreaterThanThreshold",
                "EvaluationPeriods": 3,
                "Dimensions": [{"Name": "DBClusterIdentifier", "Value": Match.any_value()}],
            },
        )

    def test_buffer_cache_hit_ratio_alarm_exists(self, template):
        """A falling cache hit ratio (working set outgrowing memory) alarms."""
        template.has_resource_properties(
            "AWS::CloudWatch::Alarm",
            {
                "Namespace": "AWS/Neptune",
                "MetricName": "BufferCacheHitRatio",
                "Threshold": 90,
                "ComparisonOperator": "LessThanThreshold",
                "EvaluationPeriods": 3,
            },
        )

    def test_this_constructs_own_alarm_count(self, template):
        """Five alarms this construct creates itself: one depth alarm per dead-letter
        queue (GraphSync, IdentityResolution, IdentityResolution Review) plus NCU
        utilization and buffer cache hit ratio.

        The review queue's DLQ used to be the odd one out — it had no alarm at all.
        It gets one now for free, which is the whole point of the construct.

        Counted by namespace rather than with ``resource_count_is``, because the
        template now also contains ``AWS/Lambda`` alarms that this construct does not
        create: ``BaseLambdaConstruct`` alarms every function it builds, so the three
        workers here contribute four more. Those belong to the Lambda, not to Neptune,
        and asserting a flat total would couple this file to how many workers the
        construct happens to have.
        """
        own = _alarms_excluding_per_function(template)
        assert len(own) == 5

    def test_its_own_alarms_have_no_actions_by_default(self, template):
        """Without an alarm_topic, the construct's own alarms have no AlarmActions.

        The per-function Lambda alarms are excluded deliberately: they publish to the
        platform alarm topic resolved from SSM, which is independent of whether this
        construct was handed a topic of its own.
        """
        for aid, props in _alarms_excluding_per_function(template).items():
            actions = props.get("AlarmActions") or []
            assert actions == [], (
                f"Expected no AlarmActions on {aid} when alarm_topic is None, got {actions!r}"
            )

    def test_each_worker_lambda_is_alarmed_even_with_no_construct_topic(self, template):
        """The workers are alarmed regardless, by the factory that built them.

        Two workers (graph sync, identity resolution), two alarms each.
        Before per-function alarms existed, a worker here could fail every invocation
        with nothing paging until its DLQ filled — the DLQ alarm is a backstop for work
        already lost, not a warning.
        """
        lambda_alarms = {
            aid: props
            for aid, props in _all_alarms(template).items()
            if props.get("Namespace") == "AWS/Lambda"
        }
        assert len(lambda_alarms) == 4
        assert {props["MetricName"] for props in lambda_alarms.values()} == {
            "Errors",
            "Throttles",
        }
        for aid, props in lambda_alarms.items():
            assert props.get("AlarmActions"), f"{aid} notifies nobody"


class TestAlarmTopicActions:
    """Tests that, when alarm_topic is provided, all alarms publish to it."""

    @pytest.fixture
    def template(self):
        return _create_template(with_alarm_topic=True)

    def test_sns_topic_is_created(self, template):
        """The fixture creates the operator notification SNS topic."""
        template.has_resource_properties(
            "AWS::SNS::Topic",
            {
                "TopicName": "ml2-dev-neptune-alarms",
            },
        )

    def test_all_of_its_own_alarms_have_topic_action(self, template):
        """Every alarm this construct creates publishes to the SNS topic on ALARM.

        Scoped to this construct's own alarms — the per-function Lambda alarms in the
        same template publish to the platform topic from SSM instead, which is the
        subject of the Lambda factory's tests, not this file's.
        """
        own = _alarms_excluding_per_function(template)
        # Three DLQs x (stuck-message backstop + escalation arrival) + NCUUtilization
        # + BufferCacheHitRatio.
        assert len(own) == 8
        for aid, props in own.items():
            actions = props.get("AlarmActions") or []
            assert len(actions) == 1, f"Expected exactly one AlarmAction on {aid}, got {actions!r}"

    def test_alarm_actions_reference_alarm_topic(self, template):
        """Alarm actions Ref the AlarmTopic SNS resource."""
        # Locate the AlarmTopic logical ID
        topics = template.find_resources(
            "AWS::SNS::Topic",
            {"Properties": {"TopicName": "ml2-dev-neptune-alarms"}},
        )
        assert len(topics) == 1
        topic_logical_id = next(iter(topics.keys()))

        for aid, props in _alarms_excluding_per_function(template).items():
            actions = props.get("AlarmActions") or []
            assert len(actions) == 1, f"alarm {aid} has unexpected actions {actions!r}"
            action = actions[0]
            # The action is a CFN Ref to the SNS topic logical ID — CDK
            # serializes ITopic.topic_arn as `{"Ref": "<TopicLogicalId>"}`.
            assert action == {"Ref": topic_logical_id}, (
                f"alarm {aid} action {action!r} does not Ref the AlarmTopic ({topic_logical_id})"
            )


# ===========================================================================
# EventsV2: ordered subscribers replace the classic rules
# ===========================================================================


class TestEventsV2Subscribers:
    """In an EventsV2 Region both FIFO queues are fed by FIFO subscribers.

    One message group per aggregate (the publisher's ``EventGroupId``) instead of
    one constant group, so a poison event holds only its own aggregate (E-2).
    """

    @staticmethod
    def _subscribers(template: Template) -> dict[str, dict]:
        return {
            k: v["Properties"]
            for k, v in template.find_resources("AWS::EventsV2::Subscriber").items()
        }

    def test_no_classic_rule_feeds_either_queue(self, template):
        # The V2 -> classic bridge would otherwise deliver every event twice.
        assert not template.find_resources("AWS::Events::Rule")

    def test_both_queues_have_an_ordered_subscriber(self, template):
        subs = self._subscribers(template)
        names = sorted(p["Name"] for p in subs.values())
        assert names == [
            "ml2-dev-entities-identity-name-scan",
            "ml2-dev-entities-identity-resolution",
            "ml2-dev-graph-sync",
        ]
        assert {p["Type"] for p in subs.values()} == {"FIFO"}

    def test_name_scan_has_a_subscriber_on_the_v2_bus(self, template):
        # The resolution rule returns early on the V2 path; the name scan must not
        # ride on it, or IdentityNameScanRequested reaches no consumer (person-faces).
        from constants import NeptuneGraph

        (props,) = [
            p
            for p in self._subscribers(template).values()
            if p["Name"] == "ml2-dev-entities-identity-name-scan"
        ]
        (flt,) = props["FilterConfiguration"]["Filters"]
        assert filter_pattern(flt["Pattern"]) == {
            "source": ["media-lake.entities"],
            "detail-type": list(NeptuneGraph.IDENTITY_NAME_SCAN_EVENT_TYPES),
        }

    def test_group_and_dedup_come_from_the_event(self, template):
        from constants import EventsV2

        for props in self._subscribers(template).values():
            sqs_params = props["InvokeConfiguration"]["SqsParameters"]
            assert sqs_params["MessageGroupId"] == EventsV2.SQS_GROUP_FROM_EVENT
            # A constant here would make SQS discard every message after the first.
            assert sqs_params["MessageDeduplicationId"] == EventsV2.SQS_DEDUP_FROM_EVENT

    def test_graph_sync_filter_is_the_classic_pattern(self, template):

        from constants import NeptuneGraph

        (props,) = [
            p for p in self._subscribers(template).values() if p["Name"] == "ml2-dev-graph-sync"
        ]
        (flt,) = props["FilterConfiguration"]["Filters"]
        assert flt["Scope"] == "DATA"
        pattern = filter_pattern(flt["Pattern"])
        assert pattern == {
            "source": list(NeptuneGraph.EVENT_SOURCES),
            "detail-type": list(NeptuneGraph.GRAPH_SYNC_EVENT_TYPES),
        }

    def test_queues_consume_groups_in_parallel(self, template):
        for name in ("ml2-dev-graph-sync.fifo", "ml2-dev-entities-identity-resolution.fifo"):
            template.has_resource_properties(
                "AWS::SQS::Queue",
                {
                    "QueueName": name,
                    "DeduplicationScope": "messageGroup",
                    "FifoThroughputLimit": "perMessageGroupId",
                },
            )

    def test_each_subscriber_has_a_transport_dlq_and_its_alarms(self, template):
        alarms = [p for p in _all_alarms(template).values() if _is_v2_delivery_alarm(p)]
        metric_alarms = [a for a in alarms if a.get("Namespace") == "AWS/EventsV2"]
        assert len(metric_alarms) == 3 * 4
        for props in self._subscribers(template).values():
            assert props["OnFailureConfiguration"]["Arn"]
