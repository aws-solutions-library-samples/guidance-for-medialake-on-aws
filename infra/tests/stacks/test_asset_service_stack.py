"""CDK tests for AssetServiceStack.

Tests that the AssetServiceStack correctly:
- Creates DynamoDB table with PK (String) and SK (String) and 5 GSIs
- Creates Lambda functions (API + 4 workers)
- Creates SQS queues with DLQ bindings (maxReceiveCount=3)
- Creates EventBridge rules for schedules and event routing
- Creates API Gateway deployment custom resource
- Grants correct IAM permissions (DynamoDB read/write, read-only for indexing worker)
- Configures indexing worker with OpenSearch environment variables

"""

import json
from pathlib import Path

import pytest
from aws_cdk import App, Environment
from aws_cdk.assertions import Match, Template

from config.models.merged_models import LambdaConfig
from constructs.compute.lambda_settings import LambdaSettings
from stacks.asset_service_stack import AssetServiceStack, AssetServiceStackProps
from stacks.core_stack import CoreStack, CoreStackProps
from tests._consumer_routes import consumer_template


def _create_stack(
    environment: str = "dev",
    resource_prefix: str = "mlake",
    lambda_config: LambdaConfig | None = None,
) -> Template:
    app = App()
    env = Environment(account="123456789012", region="us-east-1")
    if lambda_config is not None:
        # What app.py registers for every LambdaFactory in the environment.
        LambdaSettings(
            app,
            resource_prefix=resource_prefix,
            environment=environment,
            lambda_config=lambda_config,
        )
    CoreStack(
        app,
        f"Core-{environment}",
        props=CoreStackProps(
            environment=environment,
            resource_prefix=resource_prefix,
        ),
        env=env,
    )
    stack = AssetServiceStack(
        app,
        f"Asset-{environment}",
        props=AssetServiceStackProps(
            environment=environment,
            resource_prefix=resource_prefix,
            event_bus_name=f"{resource_prefix}-{environment}-events",
        ),
        env=env,
    )
    return consumer_template(Template.from_stack(stack))


@pytest.fixture(scope="module")
def template():
    """Module-scoped fixture: synthesize the stack once for all tests."""
    return _create_stack()


# ---------------------------------------------------------------------------
# DynamoDB Table Tests
# ---------------------------------------------------------------------------


class TestDynamoDBTable:
    """Validates DynamoDB table creation with correct key schema and GSIs."""

    def test_table_created_with_pk_and_sk(self, template):
        template.has_resource_properties(
            "AWS::DynamoDB::GlobalTable",
            {
                "KeySchema": [
                    {"AttributeName": "PK", "KeyType": "HASH"},
                    {"AttributeName": "SK", "KeyType": "RANGE"},
                ],
                "AttributeDefinitions": Match.array_with(
                    [
                        {"AttributeName": "PK", "AttributeType": "S"},
                        {"AttributeName": "SK", "AttributeType": "S"},
                    ]
                ),
            },
        )

    def test_assets_table_has_one_overloaded_gsi1(self, template):
        """v2 four-axis model: the assets table carries exactly one GSI (GSI1)."""
        template.has_resource_properties(
            "AWS::DynamoDB::GlobalTable",
            {
                "TableName": "mlake-dev-assets",
                "GlobalSecondaryIndexes": [Match.object_like({"IndexName": "GSI1"})],
            },
        )

    def test_duplicate_review_table_created(self, template):
        """A dedicated duplicate-review table exists alongside assets."""
        tables = template.find_resources("AWS::DynamoDB::GlobalTable")
        assert len(tables) >= 2, (
            f"Expected >= 2 tables (assets + duplicate-review), found {len(tables)}"
        )

    def test_api_lambda_has_duplicate_review_table_env_var(self, template):
        """The Assets API Lambda carries DUPLICATE_REVIEW_TABLE_NAME (connector 1.5)."""
        template.has_resource_properties(
            "AWS::Lambda::Function",
            {
                "Environment": {
                    "Variables": Match.object_like(
                        {"DUPLICATE_REVIEW_TABLE_NAME": Match.any_value()}
                    )
                }
            },
        )


# ---------------------------------------------------------------------------
# SQS Queue Tests
# ---------------------------------------------------------------------------


class TestSQSQueues:
    """Validates SQS queues and DLQ bindings for connector-deleted and index-assets."""

    def test_connector_deleted_queue_has_dlq_with_max_receive_3(self, template):
        """Connector deleted queue binds to a DLQ with maxReceiveCount=3."""
        template.has_resource_properties(
            "AWS::SQS::Queue",
            {
                "RedrivePolicy": Match.object_like({"maxReceiveCount": 3}),
                "VisibilityTimeout": 360,
            },
        )

    def test_index_assets_queue_has_dlq_with_max_receive_3(self, template):
        """Index assets queue binds to a DLQ with maxReceiveCount=3."""
        # Both queues share the same config — verify at least 2 queues have DLQ
        resources = template.find_resources(
            "AWS::SQS::Queue",
            {
                "Properties": {
                    "RedrivePolicy": Match.object_like({"maxReceiveCount": 3}),
                },
            },
        )
        assert len(resources) >= 2, (
            f"Expected at least 2 SQS queues with DLQ (maxReceiveCount=3), found {len(resources)}"
        )

    def test_dlq_queues_exist(self, template):
        """DLQ queues exist (queues without RedrivePolicy)."""
        all_queues = template.find_resources("AWS::SQS::Queue")
        dlq_queues = [
            qid
            for qid, qres in all_queues.items()
            if "RedrivePolicy" not in qres.get("Properties", {})
        ]
        assert len(dlq_queues) >= 2, (
            f"Expected at least 2 DLQ queues (no RedrivePolicy), found {len(dlq_queues)}"
        )

    def test_total_sqs_queue_count(self, template):
        """Stack creates at least 4 SQS queues (2 main + 2 DLQ)."""
        all_queues = template.find_resources("AWS::SQS::Queue")
        assert len(all_queues) >= 4, f"Expected at least 4 SQS queues, found {len(all_queues)}"


# ---------------------------------------------------------------------------
# EventBridge Rule Tests
# ---------------------------------------------------------------------------


class TestEventBridgeRules:
    """Validates EventBridge rules for schedules and event routing."""

    def test_trash_purge_daily_schedule_exists(self, template):
        template.has_resource_properties(
            "AWS::Events::Rule",
            {"ScheduleExpression": "rate(1 day)"},
        )

    def test_no_hourly_upload_cleanup_schedule(self, template):
        """The upload-cleanup worker was dead code — nothing ever wrote an ``UPLOAD#``
        row — and its hourly Scan of the assets table is gone with it."""
        rules = template.find_resources("AWS::Events::Rule")
        assert not any(
            r["Properties"].get("ScheduleExpression") == "rate(1 hour)" for r in rules.values()
        )
        fns = template.find_resources("AWS::Lambda::Function")
        assert not any("UploadCleanup" in lid for lid in fns)

    def test_connector_deleted_event_rule_exists(self, template):
        """EventBridge rule routes ConnectorDeleted events to SQS."""
        template.has_resource_properties(
            "AWS::Events::Rule",
            {
                "EventPattern": Match.object_like(
                    {
                        "source": ["media-lake.connectors"],
                        "detail-type": ["ConnectorDeleted"],
                    }
                ),
            },
        )

    def test_a_failed_restore_copy_reaches_the_restore_failed_worker(self, template):
        """AssetVersionRestoreFailed had no consumer: a failed restore was invisible."""
        template.has_resource_properties(
            "AWS::Events::Rule",
            {
                "EventPattern": Match.object_like(
                    {
                        "source": ["media-lake.connectors"],
                        "detail-type": [
                            "AssetVersionRestoreFailed",
                            "StorageTierRequestFailed",
                            "StorageTierRetrievalDowngraded",
                        ],
                    }
                ),
            },
        )
        template.has_resource_properties(
            "AWS::Lambda::Function",
            {"Description": Match.string_like_regexp("restore request failed")},
        )

    def test_the_storage_tier_sweep_runs_every_fifteen_minutes(self, template):
        """Retrievals whose ObjectRestore:Completed event was lost would otherwise read as
        in progress forever."""
        template.has_resource_properties(
            "AWS::Lambda::Function",
            {"Description": Match.string_like_regexp("Storage-tier sweep")},
        )
        template.has_resource_properties(
            "AWS::Events::Rule",
            {"ScheduleExpression": "rate(15 minutes)"},
        )

    def test_the_bulk_placement_worker_can_reach_the_connectors_api(self, template):
        """The worker asks the connectors API for the Worker commands through the
        shared gateway. Found live: deployed without the
        base URL, every bulk item raised "PLATFORM_API_BASE_URL is not configured"
        and stayed ``pending`` forever, while the dry run (served by the API Lambda,
        which has the variable) looked fine."""
        env = _function_env(template, "Bulk storage placement worker")
        assert "PLATFORM_API_BASE_URL" in env, sorted(env)
        assert "TIER_BULK_QUEUE_URL" in env

    def test_every_connector_lifecycle_event_reaches_the_root_projection(self, template):
        template.has_resource_properties(
            "AWS::Events::Rule",
            {
                "EventPattern": Match.object_like(
                    {
                        "source": ["media-lake.connectors"],
                        "detail-type": [
                            "ConnectorCreated",
                            "ConnectorUpdated",
                            "ConnectorEnabled",
                            "ConnectorDisabled",
                            "ConnectorDeleted",
                        ],
                    }
                ),
            },
        )

    def test_functions_know_the_managed_root_buckets(self, template):
        env = _function_env(template, "Projects connector lifecycle events")
        assert "derived" in str(env["MANAGED_DERIVED_BUCKET"])
        assert "uploads" in str(env["MANAGED_UPLOADS_BUCKET"])
        assert "MANAGED_MEDIA_ASSETS_BUCKET" not in env

    def test_asset_events_index_rule_lists_detail_types(self, template):
        """The index rule names its detail-types instead of matching the whole source,
        so MediaWindowReady (one per live source per minute) and SegmentsRedacted never
        reach index_assets. The list is the AssetService mirror, which
        test_asset_index_rule_mirror.py pins to the domain's events."""
        from constants import AssetService

        template.has_resource_properties(
            "AWS::Events::Rule",
            {
                "EventPattern": Match.object_like(
                    {
                        "source": ["media-lake.assets"],
                        "detail-type": list(AssetService.INDEX_DETAIL_TYPES),
                    }
                ),
            },
        )
        rules = template.find_resources("AWS::Events::Rule")
        for rule in rules.values():
            pattern = rule["Properties"].get("EventPattern") or {}
            if pattern.get("source") == ["media-lake.assets"]:
                assert "MediaWindowReady" not in pattern.get("detail-type", [])
                assert "SegmentsRedacted" not in pattern.get("detail-type", [])

    def test_namespace_eligibility_rule_matches_the_block_publish(self, template):
        """The rule routes ``BlockVersionPublished`` to the eligibility queue, and nothing else.

        Pinned as an exact list because the failure this guards is a MISSING detail-type: with
        no eligibility row the segment indexer refuses every row of a lane with
        ``NamespaceEligibilityUnknown``, three hops from the cause.
        """
        template.has_resource_properties(
            "AWS::Events::Rule",
            {
                "EventPattern": Match.object_like(
                    {
                        "source": ["media-lake.schema"],
                        "detail-type": ["BlockVersionPublished", "BlockSettingsUpdated"],
                    }
                ),
            },
        )


# ---------------------------------------------------------------------------
# Lambda Function Tests
# ---------------------------------------------------------------------------


class TestLambdaFunctions:
    """Validates Lambda function count and configuration."""

    def _get_app_lambdas(self, template):
        """Return application Lambda logical IDs (exclude CDK internals)."""
        resources = template.find_resources("AWS::Lambda::Function")
        return [
            lid
            for lid, res in resources.items()
            if "Custom" not in lid
            and "LogRetention" not in lid
            and "Provider" not in lid
            and "DeployFn" not in lid
        ]

    def test_at_least_five_app_lambdas_created(self, template):
        """Stack creates at least 5 app Lambdas: API + 4 workers."""
        app_lambdas = self._get_app_lambdas(template)
        assert len(app_lambdas) >= 5, (
            f"Expected >= 5 application Lambdas (API + 4 workers), found {len(app_lambdas)}: "
            f"{app_lambdas}"
        )

    def test_indexing_worker_has_opensearch_env_vars(self, template):
        """The indexers get the endpoint and their parked queue, and no index name: the
        tenant's write alias is derived per document."""
        template.has_resource_properties(
            "AWS::Lambda::Function",
            {
                "Environment": {
                    "Variables": Match.object_like(
                        {
                            "OPENSEARCH_ENDPOINT": Match.any_value(),
                            "PARKED_WRITES_QUEUE_URL": Match.any_value(),
                        }
                    )
                }
            },
        )
        for resource in template.find_resources("AWS::Lambda::Function").values():
            variables = (resource["Properties"].get("Environment") or {}).get("Variables") or {}
            assert "INDEX_NAME" not in variables

    def test_lambdas_have_assets_table_name_env_var(self, template):
        """Application Lambdas have ASSETS_TABLE_NAME environment variable."""
        template.has_resource_properties(
            "AWS::Lambda::Function",
            {
                "Environment": {
                    "Variables": Match.object_like({"ASSETS_TABLE_NAME": Match.any_value()})
                }
            },
        )

    def test_project_namespace_eligibility_worker_exists(self, template):
        """The segment-lane eligibility projection worker Lambda is created."""
        fns = template.find_resources("AWS::Lambda::Function")
        assert [lid for lid in fns if "ProjectNamespaceEligibility" in lid], (
            "Expected a ProjectNamespaceEligibility worker Lambda"
        )
        assert not [lid for lid in fns if "ProjectSchemaPointers" in lid]

    def test_the_eligibility_rule_names_the_block_publish_and_settings_only(self, template):
        rules = template.find_resources("AWS::Events::Rule")
        patterns = [
            r["Properties"]["EventPattern"]
            for lid, r in rules.items()
            if "NamespaceEligibilityEventsRule" in lid
        ]
        assert patterns, "Expected the namespace eligibility rule"
        assert patterns[0]["detail-type"] == ["BlockVersionPublished", "BlockSettingsUpdated"]

    def test_sqs_event_source_mappings_exist(self, template):
        """At least 2 SQS event source mappings exist (connector-deleted + index-assets)."""
        mappings = template.find_resources("AWS::Lambda::EventSourceMapping")
        sqs_mappings = [
            mid
            for mid, mres in mappings.items()
            if mres.get("Properties", {}).get("EventSourceArn", {})
        ]
        assert len(sqs_mappings) >= 2, (
            f"Expected >= 2 SQS event source mappings, found {len(sqs_mappings)}"
        )

    def test_sqs_event_source_batch_size_10(self, template):
        """SQS event source mappings use batch size 10."""
        template.has_resource(
            "AWS::Lambda::EventSourceMapping",
            {
                "Properties": Match.object_like({"BatchSize": 10}),
            },
        )


# ---------------------------------------------------------------------------
# IAM Permission Tests
# ---------------------------------------------------------------------------


class TestIAMPermissions:
    """Validates IAM grants for DynamoDB and OpenSearch access."""

    def test_dynamodb_read_write_granted(self, template):
        """IAM policies include DynamoDB read-write actions for main Lambdas."""
        template.has_resource_properties(
            "AWS::IAM::Policy",
            {
                "PolicyDocument": {
                    "Statement": Match.array_with(
                        [
                            Match.object_like(
                                {
                                    "Action": Match.array_with(
                                        [
                                            "dynamodb:BatchGetItem",
                                            "dynamodb:GetItem",
                                            "dynamodb:PutItem",
                                            "dynamodb:DeleteItem",
                                        ]
                                    ),
                                    "Effect": "Allow",
                                }
                            )
                        ]
                    )
                }
            },
        )

    def test_dynamodb_read_only_granted_for_index_worker(self, template):
        """At least one IAM policy grants DynamoDB read-only (no write) access."""
        policies = template.find_resources("AWS::IAM::Policy")
        found_read_only = False
        for _pid, pres in policies.items():
            statements = pres.get("Properties", {}).get("PolicyDocument", {}).get("Statement", [])
            for stmt in statements:
                actions = stmt.get("Action", [])
                if isinstance(actions, list) and "dynamodb:GetItem" in actions:
                    # Read-only means it has GetItem but NOT PutItem in the same statement
                    if "dynamodb:PutItem" not in actions:
                        found_read_only = True
                        break
            if found_read_only:
                break
        assert found_read_only, (
            "Expected at least one IAM policy with DynamoDB read-only access "
            "(GetItem without PutItem) for the indexing worker"
        )

    def test_index_worker_may_allocate_and_discard_the_search_sequence(self, template):
        """The asset indexer's writes: UpdateItem on the SEQ row (next_doc_seq) and DeleteItem
        of it (discard_doc_seq), on the assets table only, on that role only.

        Without UpdateItem every asset event failed with AccessDenied in a deployed stack;
        without DeleteItem the late row of an erased asset was re-created on every redelivery.
        """
        wanted = ["dynamodb:DeleteItem", "dynamodb:UpdateItem"]
        holders = []
        for pres in template.find_resources("AWS::IAM::Policy").values():
            props = pres.get("Properties", {})
            for stmt in props.get("PolicyDocument", {}).get("Statement", []):
                actions = stmt.get("Action")
                actions = [actions] if isinstance(actions, str) else list(actions or [])
                if stmt.get("Effect") == "Allow" and sorted(actions) == wanted:
                    assert stmt.get("Resource") != "*", "scope the grant to the table ARN"
                    holders.extend(str(r) for r in props.get("Roles", []))
        assert holders, "Expected a statement granting the indexer UpdateItem and DeleteItem"
        # One role only (the search-domain role the indexer runs under), never the API.
        assert len(holders) == 1, holders


# ---------------------------------------------------------------------------
# API Gateway Tests
# ---------------------------------------------------------------------------


class TestMediaDeliveryRuntimeSsm:
    """The /media signing config (CloudFront domain, signing Key-Pair-Id, private-key
    secret ARN) must be read at RUNTIME — the SSM parameter *paths* are handed to the
    Lambdas as env vars, never resolved at CloudFormation deploy time.

    Regression guard for the fresh-deploy failure: those parameters are written by
    UIStack/MediaDelivery, which deploys AFTER this stack and only when a signing public
    key is provisioned. Resolving them at deploy time (value_for_string_parameter) makes
    a fresh deploy fail with "Unable to fetch parameters [...] from parameter store".
    """

    # resource_prefix="mlake", environment="dev" (see the module `template` fixture).
    _MEDIA_PATHS = (
        "/mlake/dev/cloudfront-domain",
        "/mlake/dev/media/signing-key-pair-id",
        "/mlake/dev/media/signing-key-secret-arn",
    )

    def test_media_signer_has_ssm_path_env_vars(self, template):
        """The media signer Lambda carries the three media SSM *paths* as env vars."""
        template.has_resource_properties(
            "AWS::Lambda::Function",
            {
                "Environment": {
                    "Variables": Match.object_like(
                        {
                            "MEDIA_CLOUDFRONT_DOMAIN_SSM_PARAM": "/mlake/dev/cloudfront-domain",
                            "MEDIA_SIGNING_KEY_PAIR_ID_SSM_PARAM": (
                                "/mlake/dev/media/signing-key-pair-id"
                            ),
                            "MEDIA_SIGNING_KEY_SECRET_ARN_SSM_PARAM": (
                                "/mlake/dev/media/signing-key-secret-arn"
                            ),
                        }
                    )
                }
            },
        )

    def test_media_signer_gets_a_full_vcpu_and_the_key_name(self, template):
        """Every sign-in waits on this route, and its cold path is single-threaded CPU.

        1,769 MB is one full vCPU (it was 512 MB, ~0.29 vCPU, measured at 2.8–3.5 s cold).
        The key's secret NAME lets the signer read it in parallel with the parameter
        lookup, and must be the name MediaDelivery creates the secret under.
        """
        template.has_resource_properties(
            "AWS::Lambda::Function",
            {
                "MemorySize": 1769,
                "Environment": {
                    "Variables": Match.object_like(
                        {
                            "MEDIA_SIGNING_KEY_SECRET_NAME": "mlake/dev/media/signing-private-key",
                            "MEDIA_SIGNING_KEY_SECRET_ARN_SSM_PARAM": (
                                "/mlake/dev/media/signing-key-secret-arn"
                            ),
                        }
                    )
                },
            },
        )

    def test_no_deploy_time_media_ssm_parameters(self, template):
        """No CfnParameter resolves a media/CloudFront path at deploy time.

        Other SSM lookups (authorizer, KMS, OpenSearch, VPC) legitimately remain — this
        asserts specifically that none of the media paths are resolved via an
        ``AWS::SSM::Parameter::Value<String>`` template parameter.
        """
        params = template.to_json().get("Parameters", {})
        offending = [
            pid
            for pid, p in params.items()
            if p.get("Type") == "AWS::SSM::Parameter::Value<String>"
            and p.get("Default") in self._MEDIA_PATHS
        ]
        assert not offending, (
            "AssetServiceStack must not resolve media/CloudFront SSM params at deploy time; "
            f"found deploy-time parameters: {offending}"
        )

    def test_media_signer_grants_ssm_and_secret_read(self, template):
        """The media signer role can read the SSM params + the signing private-key secret.

        The secret ARN is unknown at deploy time (created later by MediaDelivery), so the
        grant is scoped to the secret's deterministic name with a trailing "-*".
        """
        template.has_resource_properties(
            "AWS::IAM::Policy",
            {
                "PolicyDocument": {
                    "Statement": Match.array_with(
                        [
                            Match.object_like(
                                {
                                    # GetParameters: the signer batches its three reads
                                    # into one call. GetParameter: the health probe.
                                    "Action": ["ssm:GetParameter", "ssm:GetParameters"],
                                    "Effect": "Allow",
                                }
                            ),
                            Match.object_like(
                                {
                                    "Action": "secretsmanager:GetSecretValue",
                                    "Effect": "Allow",
                                    "Resource": Match.string_like_regexp(
                                        r"secret:mlake/dev/media/signing-private-key-\*$"
                                    ),
                                }
                            ),
                        ]
                    )
                }
            },
        )


class TestApiGateway:
    """Validates API Gateway deployment trigger."""

    def test_api_deployment_custom_resource_exists(self, template):
        """Stack creates an API Gateway deployment custom resource."""
        template.has_resource_properties(
            "AWS::CloudFormation::CustomResource",
            Match.object_like(
                {
                    "RestApiId": Match.any_value(),
                    "StageName": "v1",
                }
            ),
        )


def test_an_approved_review_decision_reaches_the_review_decision_worker():
    """Reframe plan approval publishes the reviewed crop version server-side."""
    template = _create_stack()
    template.has_resource_properties(
        "AWS::Events::Rule",
        {
            "EventPattern": {
                "source": ["media-lake.reviews"],
                "detail-type": ["ReviewDecisionSubmitted"],
                "detail": {"status": ["approved"]},
            }
        },
    )
    template.has_resource_properties(
        "AWS::IAM::Policy",
        {
            "PolicyDocument": {
                "Statement": Match.array_with(
                    [
                        Match.object_like(
                            {
                                "Sid": "ReadReviewsForSegmentHolds",
                                "Action": ["dynamodb:GetItem", "dynamodb:Query"],
                            }
                        )
                    ]
                )
            }
        },
    )


class TestTrashPurgeStreamFilter:
    """The purge worker is invoked only for TTL expiries of an asset core row."""

    def test_filter_requires_ttl_service_remove_of_meta_core(self, template):
        import json as _json

        mappings = template.find_resources("AWS::Lambda::EventSourceMapping")
        patterns = []
        for res in mappings.values():
            for f in (res["Properties"].get("FilterCriteria") or {}).get("Filters", []):
                patterns.append(_json.loads(f["Pattern"]))
        purge = [p for p in patterns if p.get("eventName") == ["REMOVE"] and "userIdentity" in p]
        assert purge, "no TTL-only REMOVE filter found"
        p = purge[0]
        assert p["userIdentity"] == {
            "type": ["Service"],
            "principalId": ["dynamodb.amazonaws.com"],
        }
        assert p["dynamodb"]["Keys"]["SK"]["S"] == ["META#CORE"]


class TestTrashPurgeDerivedFileDeletion:
    """The purge deletes derived files under its own role, which the bucket exempts by name."""

    @staticmethod
    def _purge_fn(template):
        fns = template.find_resources("AWS::Lambda::Function")
        found = [
            (lid, fn["Properties"])
            for lid, fn in fns.items()
            if "Trash Purge Worker" in fn["Properties"].get("Description", "")
        ]
        assert len(found) == 1
        return found[0][1]

    def test_runs_as_its_own_role_named_for_the_bucket_exemption(self, template):
        props = self._purge_fn(template)
        role_ref = props["Role"]["Fn::GetAtt"][0]
        assert role_ref.startswith("LambdaFactoryTrashPurgeFn"), role_ref
        sharers = [
            lid
            for lid, fn in template.find_resources("AWS::Lambda::Function").items()
            if fn["Properties"].get("Role", {}).get("Fn::GetAtt", [None])[0] == role_ref
        ]
        assert len(sharers) == 1, sharers

    def test_names_the_derived_bucket(self, template):
        props = self._purge_fn(template)
        assert "DERIVED_BUCKET_NAME" in props["Environment"]["Variables"]

    def test_may_delete_and_list_only_under_the_asset_layout(self, template):
        import json as _json

        role_ref = self._purge_fn(template)["Role"]["Fn::GetAtt"][0]
        statements = []
        for res in template.find_resources("AWS::IAM::Policy").values():
            if any(r.get("Ref") == role_ref for r in res["Properties"].get("Roles", [])):
                statements += res["Properties"]["PolicyDocument"]["Statement"]
        by_sid = {s.get("Sid"): s for s in statements}
        assert by_sid["DeletePurgedAssetDerivedFiles"]["Action"] == "s3:DeleteObject"
        assert "tenant/*/assets/*" in _json.dumps(
            by_sid["DeletePurgedAssetDerivedFiles"]["Resource"]
        )
        assert by_sid["ListPurgedAssetDerivedPrefixes"]["Condition"] == {
            "StringLike": {"s3:prefix": ["tenant/*/assets/*"]}
        }
        assert any("events:PutEvents" in _json.dumps(s.get("Action")) for s in statements)


class TestIndexAssetsAnnouncesDocuments:
    """DocumentIndexed / DocumentDeleted are published by the asset indexer itself."""

    def test_the_indexer_may_put_events_on_the_app_bus(self, template):
        import json as _json

        (indexer,) = [
            res
            for res in template.find_resources("AWS::Lambda::Function").values()
            if "indexassetsfn" in str(res.get("Properties", {}).get("FunctionName", ""))
        ]
        # The worker runs as an imported role, so its grants land on that role's policy.
        role = _json.dumps(indexer["Properties"]["Role"])
        statements = []
        for res in template.find_resources("AWS::IAM::Policy").values():
            roles = res["Properties"].get("Roles", [])
            if roles and all(_json.dumps(r) in role or str(r.get("Ref")) in role for r in roles):
                statements += res["Properties"]["PolicyDocument"]["Statement"]
        assert any("events:PutEvents" in _json.dumps(s.get("Action")) for s in statements)


class TestApplyEmbeddedMetadataFillsNamedFields:
    """The tag worker reads the per-file blocks and announces the source file's values."""

    @staticmethod
    def _statements(template) -> list:
        import json as _json

        (worker,) = [
            res
            for res in template.find_resources("AWS::Lambda::Function").values()
            if "applyembeddedmetadatafn" in str(res.get("Properties", {}).get("FunctionName", ""))
        ]
        role = _json.dumps(worker["Properties"]["Role"])
        statements = []
        for res in template.find_resources("AWS::IAM::Policy").values():
            roles = res["Properties"].get("Roles", [])
            if roles and all(_json.dumps(r) in role or str(r.get("Ref")) in role for r in roles):
                statements += res["Properties"]["PolicyDocument"]["Statement"]
        return statements

    def test_it_may_put_events_on_the_app_bus(self, template):
        import json as _json

        assert any(
            "events:PutEvents" in _json.dumps(s.get("Action")) for s in self._statements(template)
        )

    def test_it_may_read_the_block_list_and_artifacts_and_nothing_else_on_the_api(self, template):
        import json as _json

        invokes = [
            _json.dumps(s["Resource"])
            for s in self._statements(template)
            if "execute-api:Invoke" in _json.dumps(s.get("Action"))
        ]
        assert invokes, "the worker cannot reach the schema routes"
        text = " ".join(invokes)
        assert "GET/v1/schemas/blocks" in text
        assert "POST" not in text and "PUT" not in text

    def test_it_knows_the_gateway_base_url(self, template):
        env = _function_env(template, "Persists extracted embedded standards blocks")
        assert "PLATFORM_API_BASE_URL" in env, sorted(env)


# ---------------------------------------------------------------------------
# Transactional outbox (assets redesign Unit A)
# ---------------------------------------------------------------------------


def _function_env(template, description_prefix: str) -> dict:
    for fn in template.find_resources("AWS::Lambda::Function").values():
        props = fn["Properties"]
        if str(props.get("Description", "")).startswith(description_prefix):
            return props.get("Environment", {}).get("Variables", {})
    raise AssertionError(f"no function described {description_prefix!r}")


class TestAssetOutbox:
    def test_the_outbox_table_has_a_ttl_and_no_stream(self, template):
        """A separate table: the assets stream consumers and purge never see its rows,
        and the TTL is only a backstop."""
        tables = [
            t["Properties"]
            for t in template.find_resources("AWS::DynamoDB::GlobalTable").values()
            if "asset-outbox" in json.dumps(t["Properties"].get("TableName", ""))
        ]
        assert len(tables) == 1
        (table,) = tables
        assert table["TimeToLiveSpecification"] == {"AttributeName": "ttl", "Enabled": True}
        assert "StreamSpecification" not in table

    def test_every_function_that_runs_lifecycle_commands_knows_the_outbox(self, template):
        """Without OUTBOX_TABLE_NAME a command records nothing and an event is lost on a
        failed publish, so the variable must reach the API and the connector worker."""
        for prefix in ("Connector Deletion Worker", "asset-outbox sweep"):
            assert "OUTBOX_TABLE_NAME" in _function_env(template, prefix), prefix
        template.has_resource_properties(
            "AWS::Lambda::Function",
            {
                "Environment": {
                    "Variables": Match.object_like(
                        {
                            "OUTBOX_TABLE_NAME": Match.any_value(),
                            "DUPLICATE_REVIEW_TABLE_NAME": Match.any_value(),
                        }
                    )
                }
            },
        )

    def test_the_sweep_runs_every_minute(self, template):
        template.has_resource_properties(
            "AWS::Events::Rule", {"ScheduleExpression": "rate(1 minute)"}
        )
        rules = [
            r
            for r in template.find_resources("AWS::Events::Rule").values()
            if r["Properties"].get("ScheduleExpression") == "rate(1 minute)"
        ]
        assert len(rules) >= 2  # the download sweep and the outbox sweep

    def test_undeliverable_events_page(self, template):
        alarms = {
            a["Properties"]["MetricName"]: a["Properties"]
            for a in template.find_resources("AWS::CloudWatch::Alarm").values()
            if a["Properties"].get("MetricName", "").startswith("Outbox")
        }
        assert set(alarms) == {
            "OutboxStuck",
            "OutboxOldestPendingSeconds",
            "OutboxSweepErrors",
        }
        assert alarms["OutboxOldestPendingSeconds"]["Threshold"] == 900
        for alarm in alarms.values():
            assert alarm["Dimensions"] == [{"Name": "service", "Value": "asset-outbox-sweep"}]
            assert alarm["AlarmActions"]


# ---------------------------------------------------------------------------
# Warm media and assets APIs (provisioned concurrency on the ``live`` alias)
# ---------------------------------------------------------------------------


class TestWarmApis:
    """base-config.json keeps three media API and two assets API environments warm.

    The warm environments live on the ``live`` alias, so API Gateway must invoke the
    alias: an integration on the bare function would invoke ``$LATEST`` and never
    reach them.
    """

    @pytest.fixture(scope="class")
    def warm(self):
        base = json.loads((Path(__file__).resolve().parents[2] / "base-config.json").read_text())
        return _create_stack(
            lambda_config=LambdaConfig.model_validate(base["infrastructure"]["lambda"])
        ).to_json()

    @staticmethod
    def _function_id(template: dict, name: str) -> str:
        (logical_id,) = [
            k
            for k, v in template["Resources"].items()
            if v["Type"] == "AWS::Lambda::Function" and v["Properties"].get("FunctionName") == name
        ]
        return logical_id

    @staticmethod
    def _alias_of(template: dict, function_id: str) -> tuple[str, dict]:
        (alias,) = [
            (k, v)
            for k, v in template["Resources"].items()
            if v["Type"] == "AWS::Lambda::Alias"
            and v["Properties"]["FunctionName"] == {"Ref": function_id}
        ]
        return alias

    @pytest.mark.parametrize(("name", "warm_count"), [("media-api", 3), ("assets-api", 2)])
    def test_the_alias_holds_the_warm_environments(self, warm, name, warm_count):
        function_id = self._function_id(warm, f"mlake-dev-{name}")
        _alias_id, alias = self._alias_of(warm, function_id)
        assert alias["Properties"]["Name"] == "live"
        assert alias["Properties"]["ProvisionedConcurrencyConfig"] == {
            "ProvisionedConcurrentExecutions": warm_count
        }
        # SnapStart and provisioned concurrency cannot share a version.
        assert "SnapStart" not in warm["Resources"][function_id]["Properties"]

    @pytest.mark.parametrize("name", ["media-api", "assets-api"])
    def test_api_gateway_invokes_the_alias(self, warm, name):
        function_id = self._function_id(warm, f"mlake-dev-{name}")
        alias_id, _alias = self._alias_of(warm, function_id)
        uris = [
            json.dumps(v["Properties"]["Integration"]["Uri"])
            for v in warm["Resources"].values()
            if v["Type"] == "AWS::ApiGateway::Method"
            and v["Properties"].get("Integration", {}).get("Type") == "AWS_PROXY"
        ]
        mine = [u for u in uris if alias_id in u or f'"{function_id}"' in u]
        assert mine
        assert all(alias_id in u for u in mine), mine


def test_the_assets_api_can_presign_intake_and_managed_bytes(template):
    """Found on a test deployment: an asset uploaded through the Media Lake intake keeps its bytes in
    the uploads bucket, and the resolver presigns with the assets API's own role. Without
    read there, the URL 403s and analyze-image fails "Could not download the media part"."""
    import json

    policies = template.find_resources("AWS::IAM::Policy")
    text = json.dumps(
        [p for name, p in policies.items() if name.startswith("LambdaFactoryAssetsApiFn")]
    )
    assert "-uploads-" in text
    assert "-media-assets-" not in text


class TestRemovedRepresentationFiles:
    """A removed representation's files are deleted by the trash purge worker from a queue."""

    @staticmethod
    def _purge_fn_id(template):
        (lid,) = [
            lid
            for lid, fn in template.find_resources("AWS::Lambda::Function").items()
            if "Trash Purge Worker" in fn["Properties"].get("Description", "")
        ]
        return lid

    def test_the_removal_event_reaches_a_managed_queue(self, template):
        import json as _json

        rules = [
            r["Properties"]
            for r in template.find_resources("AWS::Events::Rule").values()
            if r["Properties"].get("EventPattern", {}).get("detail-type")
            == ["RepresentationRemoved"]
            and r["Properties"]["EventPattern"].get("source") == ["media-lake.assets"]
        ]
        assert len(rules) == 1
        assert "RemovedRepresentationFiles" in _json.dumps(rules[0]["Targets"])

    def test_the_queue_has_a_dead_letter_queue(self, template):
        queues = [
            q["Properties"]
            for lid, q in template.find_resources("AWS::SQS::Queue").items()
            if lid.startswith("RemovedRepresentationFiles") and "RedrivePolicy" in q["Properties"]
        ]
        assert len(queues) == 1
        assert queues[0]["RedrivePolicy"]["maxReceiveCount"] >= 1

    def test_only_the_trash_purge_worker_consumes_it(self, template):

        mappings = [
            m["Properties"]
            for m in template.find_resources("AWS::Lambda::EventSourceMapping").values()
            if str(m["Properties"].get("EventSourceArn", {}).get("Fn::GetAtt", [""])[0]).startswith(
                "RemovedRepresentationFilesQueue"
            )
        ]
        assert len(mappings) == 1
        assert mappings[0]["FunctionName"]["Ref"] == self._purge_fn_id(template)
        assert mappings[0]["FunctionResponseTypes"] == ["ReportBatchItemFailures"]

    def test_the_assets_api_role_may_not_delete_under_the_asset_layout_by_policy_name(
        self, template
    ):
        """The delete belongs to the worker: the API has no statement of the worker's."""
        import json as _json

        api_roles = {
            fn["Properties"]["Role"]["Fn::GetAtt"][0]
            for fn in template.find_resources("AWS::Lambda::Function").values()
            if "AssetsApi" in _json.dumps(fn["Properties"].get("Role", {}))
        }
        for res in template.find_resources("AWS::IAM::Policy").values():
            roles = {r.get("Ref") for r in res["Properties"].get("Roles", [])}
            if roles & api_roles:
                sids = {s.get("Sid") for s in res["Properties"]["PolicyDocument"]["Statement"]}
                assert "DeletePurgedAssetDerivedFiles" not in sids
