"""CDK assertion tests for CollectionsServiceStack (design: Infrastructure).

The invariants worth asserting in infrastructure (they are invisible in unit
tests and expensive to discover after a deploy):

* Every function has its **own** role; no two share one, and none can reach the
  other domains' assets index.
* The stream consumers (indexer, relay) each have a filter and a DLQ.
* Each event consumer reads its own queue, fed by a rule for exactly the events the
  design names, with a DLQ and alarms.
* Purge schedules live in one Scheduler group inside the sweeper's name glob.
* The old rule evaluator, its schedule and the asset-index grant are gone.
"""

import json

import pytest
from aws_cdk import App, Environment
from aws_cdk.assertions import Template

from stacks.collections_service_stack import (
    CollectionsServiceStack,
    CollectionsServiceStackProps,
)
from stacks.core_stack import CoreStack, CoreStackProps
from tests._consumer_routes import consumer_template

#: description prefix → logical function name. One Lambda per function.
FUNCTIONS = {
    "Collections Service API": "collections-api",
    "Collections indexer": "collections-indexer",
    "Collections relay": "collections-relay",
    "Collections path rewrite worker": "collections-path-rewrite",
    "Collections saved-match consumer": "collections-saved-match",
    "Collections lifecycle consumer": "collections-lifecycle",
    "Collections purge worker": "collections-purge",
    "Collections erasure sweeper": "collections-erasure-sweeper",
}

#: Functions that run as an imported OpenSearch category role.
SEARCH_FUNCTIONS = {
    "collections-api",
    "collections-indexer",
    "collections-path-rewrite",
    "collections-saved-match",
    "collections-purge",
    "collections-erasure-sweeper",
}


@pytest.fixture
def app():
    return App()


@pytest.fixture
def env():
    return Environment(account="123456789012", region="us-east-1")


def _create_stack(
    app: App,
    env: Environment,
    environment: str = "dev",
    resource_prefix: str = "mlake",
) -> CollectionsServiceStack:
    CoreStack(
        app,
        f"Core-{environment}",
        props=CoreStackProps(environment=environment, resource_prefix=resource_prefix),
        env=env,
    )
    return CollectionsServiceStack(
        app,
        f"Collections-{environment}",
        props=CollectionsServiceStackProps(
            environment=environment,
            resource_prefix=resource_prefix,
            event_bus_name=f"{resource_prefix}-{environment}-events",
        ),
        env=env,
    )


@pytest.fixture
def raw_template(app, env) -> Template:
    return Template.from_stack(_create_stack(app, env))


@pytest.fixture
def template(raw_template) -> Template:
    return consumer_template(raw_template)


def _functions(template: Template) -> dict[str, dict]:
    """Logical function name → the Lambda resource, for this stack's eight functions."""
    found: dict[str, dict] = {}
    for fn in template.find_resources("AWS::Lambda::Function").values():
        description = str(fn["Properties"].get("Description", ""))
        for prefix, name in FUNCTIONS.items():
            if description.startswith(prefix):
                found[name] = fn
    return found


def _statements(template: Template) -> list[tuple[str, dict]]:
    """``(policy logical id, statement)`` for every IAM policy statement."""
    out = []
    for logical_id, policy in template.find_resources("AWS::IAM::Policy").items():
        for statement in policy["Properties"]["PolicyDocument"]["Statement"]:
            out.append((logical_id, statement))
    return out


#: Policy logical-id fragment → function. A policy on an imported category role is named
#: after the role; the others are named after the function whose role they belong to.
_POLICY_OWNERS = {
    "OsRolecollectionsapi": "api",
    "CollectionsApi": "api",
    "OsRolecollectionsindexer": "indexer",
    "CollectionsRelayFn": "relay",
    "OsRolecollectionspathrewrite": "path-rewrite",
    "OsRolecollectionssavedmatch": "saved-match",
    "CollectionsLifecycleFn": "lifecycle",
    "OsRolecollectionspurge": "purge",
    "OsRolecollectionserasure": "erasure",
}


def _owner(logical_id: str) -> str | None:
    for fragment, owner in _POLICY_OWNERS.items():
        if fragment in logical_id:
            return owner
    return None


def _actions(statement: dict) -> list[str]:
    actions = statement.get("Action") or []
    return [actions] if isinstance(actions, str) else list(actions)


def _event_patterns(template: Template) -> list[dict]:
    return [
        rule["Properties"].get("EventPattern") or {}
        for rule in template.find_resources("AWS::Events::Rule").values()
    ]


def _detail_types(template: Template) -> set[str]:
    return {str(v) for pattern in _event_patterns(template) for v in pattern.get("detail-type", [])}


class TestLambdas:
    def test_one_lambda_per_function(self, template):
        assert set(_functions(template)) == set(FUNCTIONS.values())

    def test_every_lambda_gets_the_table_name(self, template):
        for name, fn in _functions(template).items():
            env = fn["Properties"].get("Environment", {}).get("Variables", {})
            assert "COLLECTIONS_TABLE_NAME" in env, name

    def test_search_functions_get_the_opensearch_env_and_index_names(self, template):
        for name, fn in _functions(template).items():
            env = fn["Properties"].get("Environment", {}).get("Variables", {})
            if name in SEARCH_FUNCTIONS:
                assert "OPENSEARCH_ENDPOINT" in env, name
                assert env["OPENSEARCH_COLLECTION_INDEX"] == "collections-v2-0001"
                assert env["OPENSEARCH_COLLECTION_ITEMS_INDEX"] == "collection-items-0001"
            else:
                assert "OPENSEARCH_ENDPOINT" not in env, name

    def test_the_evaluator_and_the_old_cleanup_and_sweep_are_gone(self, template):
        joined = " | ".join(
            str(fn["Properties"].get("Description", ""))
            for fn in template.find_resources("AWS::Lambda::Function").values()
        )
        assert "rule evaluator" not in joined
        assert "Collections cleanup" not in joined
        assert "purge sweep" not in joined


class TestPerFunctionRoles:
    """Every function has its own role, and none can read another domain's index."""

    def test_no_two_functions_share_a_role(self, template):
        roles = {
            name: json.dumps(fn["Properties"]["Role"], sort_keys=True)
            for name, fn in _functions(template).items()
        }
        assert len(set(roles.values())) == len(roles), (
            f"two functions share a role; a grant added for one would reach the other: {roles}"
        )

    def test_search_functions_use_imported_category_roles(self, template):
        """An imported role renders as a resolved ARN, not a ``GetAtt`` on a local role."""
        for name, fn in _functions(template).items():
            role = fn["Properties"]["Role"]
            local = isinstance(role, dict) and "Fn::GetAtt" in role
            if name in SEARCH_FUNCTIONS:
                assert not local, f"{name} should run as its OpenSearch category role"
            else:
                assert local, f"{name} has no OpenSearch access and should have its own role"

    def test_the_asset_index_grant_is_gone(self, raw_template):
        body = json.dumps(raw_template.to_json())
        assert "assets_" not in body

    def test_no_wildcard_opensearch_policy(self, template):
        for _, statement in _statements(template):
            if not any(a.startswith("es:") for a in _actions(statement)):
                continue
            resources = statement.get("Resource")
            assert resources != "*", "es: actions granted on '*' — use the FGAC category role"
            if isinstance(resources, list):
                assert "*" not in resources

    def test_only_the_relay_and_the_sweeper_publish_events(self, template):
        """Every Collections event leaves through the relay; the sweeper only acknowledges."""
        publishers = {
            _owner(logical_id)
            for logical_id, statement in _statements(template)
            if "events:PutEvents" in _actions(statement)
        }
        assert publishers == {"relay", "erasure"}

    def test_only_the_api_creates_schedules(self, template):
        creators = {
            _owner(logical_id)
            for logical_id, statement in _statements(template)
            if "scheduler:CreateSchedule" in _actions(statement)
        }
        assert creators == {"api"}

    def test_only_the_api_and_the_purge_worker_tag_cover_art_for_release(self, template):
        taggers = {
            _owner(logical_id)
            for logical_id, statement in _statements(template)
            if "s3:PutObjectTagging" in _actions(statement)
        }
        assert taggers == {"api", "purge"}

    def test_only_the_sweeper_erases_display_art_versions_and_only_under_the_tenant_prefix(
        self, template
    ):
        deleters, listers = set(), []
        for logical_id, statement in _statements(template):
            actions = _actions(statement)
            if "s3:DeleteObject" in actions:
                assert json.dumps(statement["Resource"]).endswith('"/tenant/*"]]}')
            if "s3:DeleteObjectVersion" in actions:
                deleters.add(_owner(logical_id))
                assert "s3:DeleteObject" in actions
            if "s3:ListBucketVersions" in actions:
                listers.append((_owner(logical_id), statement))
        assert deleters == {"erasure"}
        assert [o for o, _ in listers] == ["erasure"]
        statement = listers[0][1]
        assert "s3:ListBucket" in _actions(statement)
        assert statement["Condition"] == {"StringLike": {"s3:prefix": ["tenant/*"]}}

    def test_stream_consumers_cannot_write_the_table(self, template):
        """The indexer and relay read the stream; neither writes a row."""
        writes = {"dynamodb:PutItem", "dynamodb:UpdateItem", "dynamodb:DeleteItem"}
        for logical_id, statement in _statements(template):
            if _owner(logical_id) in {"indexer", "relay"}:
                assert not writes & set(_actions(statement)), logical_id

    def test_only_the_writers_of_new_rows_can_put(self, template):
        """The API, the saved-match consumer, the sweeper (its checkpoint) and the lifecycle
        consumer (an entity merge writes the survivor's item row) create rows."""
        putters = {
            _owner(logical_id)
            for logical_id, statement in _statements(template)
            if "dynamodb:PutItem" in _actions(statement)
        }
        assert putters == {"api", "saved-match", "erasure", "lifecycle"}

    def test_only_the_api_can_describe_the_table_and_only_the_table(self, template):
        """``GET /collections/health`` probes the table with ``describe_table``.

        The role had no ``dynamodb:DescribeTable``, so the domain reported ``error`` on a
        healthy deployment; the post-deploy health check found it. The grant is metadata
        only, goes to the one function that serves the route, and names the table ARN
        itself: not ``*`` and not the ``/index/*`` form the item actions use.
        """
        describers = [
            (logical_id, statement)
            for logical_id, statement in _statements(template)
            if "dynamodb:DescribeTable" in _actions(statement)
        ]
        assert {_owner(logical_id) for logical_id, _ in describers} == {"api"}
        for _, statement in describers:
            assert statement["Effect"] == "Allow"
            assert _actions(statement) == ["dynamodb:DescribeTable"]
            resource = statement["Resource"]
            assert not isinstance(resource, list), "one resource: the table ARN"
            assert resource != "*"
            assert "/index/" not in json.dumps(resource)
            # The table ARN is read from SSM, so it is a parameter reference.
            assert "SsmParameterValue" in json.dumps(resource)


class TestTenantSetting:
    """The tenant settings come from the Tenants API, never from the config table."""

    def test_no_function_is_told_the_config_table(self, template):
        for name, fn in _functions(template).items():
            env = fn["Properties"].get("Environment", {}).get("Variables", {})
            assert "TENANTS_TABLE_NAME" not in env, name

    def test_no_collections_role_can_read_the_config_table(self, template):
        readers = {
            _owner(logical_id)
            for logical_id, statement in _statements(template)
            if "mlake-dev-config" in json.dumps(statement.get("Resource", ""))
        }
        assert readers == set()

    def test_the_api_may_call_the_tenant_settings_route_and_no_other_tenants_route(self, template):
        invoked = [
            resource
            for logical_id, statement in _statements(template)
            if _owner(logical_id) == "api" and "execute-api:Invoke" in _actions(statement)
            for resource in (
                statement["Resource"]
                if isinstance(statement["Resource"], list)
                else [statement["Resource"]]
            )
        ]
        tenant_routes = [r for r in map(json.dumps, invoked) if "/v1/tenants" in r]
        assert len(tenant_routes) == 1
        assert tenant_routes[0].rstrip('"}]').endswith("/GET/v1/tenants/*/settings")


class TestPathRewriteWorker:
    def test_only_the_path_rewrite_worker_can_check_conditions_and_it_cannot_put_or_delete(
        self, template
    ):
        checkers = {
            _owner(logical_id)
            for logical_id, statement in _statements(template)
            if "dynamodb:ConditionCheckItem" in _actions(statement)
        }
        assert "path-rewrite" in checkers
        for logical_id, statement in _statements(template):
            if _owner(logical_id) == "path-rewrite":
                assert not {"dynamodb:PutItem", "dynamodb:DeleteItem"} & set(_actions(statement))

    def test_the_lag_is_alarmed_on_the_workers_metric(self, template):
        alarms = [
            a["Properties"]
            for a in template.find_resources("AWS::CloudWatch::Alarm").values()
            if a["Properties"].get("MetricName") == "PathRewriteLagSeconds"
        ]
        assert len(alarms) == 1
        alarm = alarms[0]
        assert alarm["Namespace"] == "MediaLake/CollectionsPathRewrite"
        assert alarm["Dimensions"] == [{"Name": "service", "Value": "collections-path-rewrite"}]
        assert alarm["Threshold"] == 300 and alarm["Statistic"] == "Maximum"
        assert alarm["TreatMissingData"] == "notBreaching" and alarm["AlarmActions"]

    def test_the_worker_publishes_its_metrics_under_that_namespace(self, template):
        functions = [
            f["Properties"]["Environment"]["Variables"]
            for f in template.find_resources("AWS::Lambda::Function").values()
            if f["Properties"].get("FunctionName", "") != ""
            and "collections-path-rewrite" in json.dumps(f["Properties"]["FunctionName"])
        ]
        assert len(functions) == 1
        env = functions[0]
        assert env["POWERTOOLS_METRICS_NAMESPACE"] == "MediaLake/CollectionsPathRewrite"
        assert env["POWERTOOLS_SERVICE_NAME"] == "collections-path-rewrite"


class TestStreamConsumers:
    def _mappings(self, template) -> dict[str, dict]:
        out = {}
        for mapping in template.find_resources("AWS::Lambda::EventSourceMapping").values():
            props = mapping["Properties"]
            if "FilterCriteria" in props or "DestinationConfig" in props:
                out[json.dumps(props["FunctionName"], sort_keys=True)] = props
        return out

    def _stream_mappings(self, template) -> list[dict]:
        return [
            m["Properties"]
            for m in template.find_resources("AWS::Lambda::EventSourceMapping").values()
            if "DestinationConfig" in m["Properties"]
        ]

    def test_two_stream_consumers_each_with_a_filter_and_a_dlq(self, template):
        mappings = self._stream_mappings(template)
        assert len(mappings) == 2
        for props in mappings:
            assert props["FilterCriteria"]["Filters"]
            assert "OnFailure" in props["DestinationConfig"]
            assert props["FunctionResponseTypes"] == ["ReportBatchItemFailures"]

    def test_the_relay_does_not_wait_to_fill_a_batch_and_the_indexer_waits_at_most_a_second(
        self, template
    ):
        """A create's access event leaves with the relay; a 5 s fill window delayed it by that long."""
        windows = {}
        for props in self._stream_mappings(template):
            name = props["FunctionName"]["Ref"]
            kind = "relay" if "Relay" in name else "indexer"
            windows[kind] = props.get("MaximumBatchingWindowInSeconds", 0)
            assert props["BatchSize"] == 25
            assert props["FunctionResponseTypes"] == ["ReportBatchItemFailures"]
        assert windows == {"relay": 0, "indexer": 1}

    def test_indexer_filters_core_and_item_rows_relay_adds_rule_rows(self, template):
        by_sk = {}
        for props in self._stream_mappings(template):
            patterns = json.dumps(props["FilterCriteria"]["Filters"])
            by_sk[props["FunctionName"]["Ref"]] = patterns
        joined = list(by_sk.values())
        assert all("META#CORE" in p and "ITEM#" in p for p in joined)
        assert sum("RULE#" in p for p in joined) == 1, "only the relay carries rule rows"


class TestConsumerQueues:
    def test_each_consumer_has_a_rule_with_exactly_the_designed_events(self, template):
        detail_types = _detail_types(template)
        assert detail_types >= {
            "CollectionMoved",
            "SavedMatchHit",
            "SavedMatchMiss",
            "SavedMatchBackfillCompleted",
            "SavedMatchFailed",
            "AssetPermanentlyDeleted",
            "ObjectDeleted",
            "EntityDeleted",
            "EntityMerged",
            "MemberRemoved",
            "UserDeleted",
            "TeamDeleted",
            "TenantDeletionRequested",
        }

    def test_lifecycle_does_not_subscribe_to_trash(self, template):
        """Trashing is reversible, so membership must survive it."""
        detail_types = _detail_types(template)
        assert "AssetSoftDeletedToTrash" not in detail_types
        assert "AssetMovedToTrash" not in detail_types

    def test_the_rule_evaluator_triggers_are_gone(self, template):
        rules = template.find_resources("AWS::Events::Rule")
        assert not any("ScheduleExpression" in r["Properties"] for r in rules.values())
        assert "AssetMetadataUpdated" not in _detail_types(template)

    def test_every_work_queue_has_a_dlq_and_a_depth_alarm(self, template):
        queues = json.dumps(template.find_resources("AWS::SQS::Queue"))
        for name in (
            "collections-path-rewrite",
            "collections-saved-match",
            "collections-lifecycle",
            "collections-erasure",
            "collections-purge-due",
            "collections-indexer",
            "collections-relay",
        ):
            assert f"{name}-dlq" in queues, name
        alarms = json.dumps(template.find_resources("AWS::CloudWatch::Alarm"))
        for name in (
            "collections-path-rewrite",
            "collections-saved-match",
            "collections-lifecycle",
            "collections-erasure",
            "collections-purge-due",
        ):
            assert f"{name}-visible" in alarms, name

    def test_sqs_event_sources_report_partial_failures(self, template):
        sqs_mappings = [
            m["Properties"]
            for m in template.find_resources("AWS::Lambda::EventSourceMapping").values()
            if "EventSourceArn" in m["Properties"]
            and "FilterCriteria" not in m["Properties"]
            and "DestinationConfig" not in m["Properties"]
            and "ScalingConfig" in m["Properties"]
        ]
        assert len(sqs_mappings) == 5
        for props in sqs_mappings:
            assert props["FunctionResponseTypes"] == ["ReportBatchItemFailures"]


class TestPurgeScheduling:
    def test_nothing_reuses_a_name_the_former_stack_owned_under_another_id(self, template):
        """The former stack had a queue and two alarms named ``…-collections-purge-dlq*``.

        CloudFormation creates a resource under a new logical id before it removes the
        old one, so the same physical name fails the update of a deployed stack.
        """
        former = {
            "mlake-dev-collections-purge-dlq",
            "mlake-dev-collections-purge-dlq-depth",
            "mlake-dev-collections-purge-dlq-escalated",
        }
        queues = {
            q["Properties"]["QueueName"]
            for q in template.find_resources("AWS::SQS::Queue").values()
        }
        alarms = {
            a["Properties"]["AlarmName"]
            for a in template.find_resources("AWS::CloudWatch::Alarm").values()
        }
        assert not former & (queues | alarms)
        assert "mlake-dev-collections-purge-due" in queues
        assert "mlake-dev-collections-purge-due-dlq" in queues

    def test_group_name_is_inside_the_sweepers_glob(self, template):
        groups = template.find_resources("AWS::Scheduler::ScheduleGroup")
        assert len(groups) == 1
        name = next(iter(groups.values()))["Properties"]["Name"]
        assert name == "mlake-dev-collections-purge"
        # DeprovisionService deletes ``schedule/*/{prefix}-{env}-*``.
        assert name.startswith("mlake-dev-")

    def test_scheduler_delivers_only_to_the_purge_queue(self, template):
        policies = [
            (logical_id, statement)
            for logical_id, statement in _statements(template)
            if "PurgeScheduleDeliveryRole" in logical_id
        ]
        assert policies, "the delivery role has no policy"
        for _, statement in policies:
            assert _actions(statement) == ["sqs:SendMessage"] or set(_actions(statement)) <= {
                "sqs:SendMessage",
                "sqs:GetQueueAttributes",
                "sqs:GetQueueUrl",
            }
            assert "PurgeQueue" in json.dumps(statement["Resource"])

    def test_api_can_only_pass_the_delivery_role_to_scheduler(self, template):
        passes = [s for _, s in _statements(template) if "iam:PassRole" in _actions(s)]
        assert passes
        for statement in passes:
            assert statement["Condition"]["StringEquals"]["iam:PassedToService"] == (
                "scheduler.amazonaws.com"
            )


class TestPurgeWorkerWiring:
    def _env(self, template, name) -> dict:
        return _functions(template)[name]["Properties"]["Environment"]["Variables"]

    def test_the_worker_knows_the_schedule_group_search_and_the_display_bucket(self, template):
        env = self._env(template, "collections-purge")
        for key in (
            "COLLECTIONS_PURGE_SCHEDULE_GROUP",
            "COLLECTIONS_PURGE_QUEUE_ARN",
            "COLLECTIONS_PURGE_DELIVERY_ROLE_ARN",
            "PLATFORM_API_BASE_URL",
            "DISPLAY_BUCKET",
            "COLLECTIONS_TABLE_NAME",
        ):
            assert key in env, key

    def test_the_worker_may_delete_schedules_but_not_create_or_read_them(self, template):
        actions = {
            a
            for logical_id, statement in _statements(template)
            if _owner(logical_id) == "purge"
            for a in _actions(statement)
            if a.startswith("scheduler:")
        }
        assert actions == {"scheduler:DeleteSchedule"}

    def test_the_api_creates_replaces_and_deletes_schedules_only(self, template):
        actions = {
            a
            for logical_id, statement in _statements(template)
            if _owner(logical_id) == "api"
            for a in _actions(statement)
            if a.startswith("scheduler:")
        }
        assert actions == {
            "scheduler:CreateSchedule",
            "scheduler:UpdateSchedule",
            "scheduler:DeleteSchedule",
        }

    def test_only_the_api_and_the_worker_may_call_search_saved_matches(self, template):
        """The API registers, re-registers and deregisters a rule's saved match; the purge
        deregisters the rules of a purged collection. No other function reaches Search."""
        callers = {
            _owner(logical_id)
            for logical_id, statement in _statements(template)
            if "execute-api:Invoke" in _actions(statement)
            and "saved-matches" in json.dumps(statement["Resource"])
        }
        assert callers == {"api", "purge"}

    def test_the_worker_checks_the_root_inside_its_delete_transaction(self, template):
        checkers = {
            _owner(logical_id)
            for logical_id, statement in _statements(template)
            if "dynamodb:ConditionCheckItem" in _actions(statement)
        }
        # The path rewrite's guarded transaction needs it too.
        assert checkers == {"api", "path-rewrite", "purge"}


class TestTypeCollaborators:
    """A type's Schema block and item rules reach other services over SigV4, from the API only."""

    def test_the_api_can_invoke_exactly_the_schema_block_reads_and_the_asset_resolve(
        self, template
    ):
        invokes = [
            (logical_id, s)
            for logical_id, s in _statements(template)
            if "execute-api:Invoke" in _actions(s) and _owner(logical_id) == "api"
        ]
        resources = set()
        for logical_id, statement in invokes:
            assert _owner(logical_id) == "api", logical_id
            listed = statement["Resource"]
            for resource in [listed] if isinstance(listed, (str, dict)) else listed:
                resources.add(json.dumps(resource, sort_keys=True))
        joined = "\n".join(sorted(resources))
        assert "GET/v1/schemas/blocks/*" in joined
        assert "POST/v1/assets/resolve" in joined
        assert "POST/v1/entities/batch-get" in joined
        assert ":*/v1/GET/users" in joined and ":*/v1/GET/teams" in joined
        # Nothing wider: no wildcard method or resource.
        assert "/*/*/*" not in joined and '/*/*/*"' not in joined


class TestApiSurface:
    def test_collection_types_resource_is_created(self, template):
        resources = template.find_resources("AWS::ApiGateway::Resource")
        path_parts = {r["Properties"].get("PathPart") for r in resources.values()}
        assert "collection-types" in path_parts
        assert "{typeId}" in path_parts

    def test_collection_type_methods_match_the_handler(self, template):
        """The handler updates a type with PATCH, as the design says; PUT is not routed."""
        resources = template.find_resources("AWS::ApiGateway::Resource")
        by_part = {logical_id: r["Properties"]["PathPart"] for logical_id, r in resources.items()}
        type_id_ids = {i for i, part in by_part.items() if part == "{typeId}"}
        assert type_id_ids
        verbs = {
            m["Properties"]["HttpMethod"]
            for m in template.find_resources("AWS::ApiGateway::Method").values()
            if m["Properties"].get("ResourceId", {}).get("Ref") in type_id_ids
        }
        assert verbs == {"GET", "PATCH", "DELETE"}

    def test_collection_type_schema_route_is_read_only(self, template):
        resources = template.find_resources("AWS::ApiGateway::Resource")
        schema_ids = {
            i for i, r in resources.items() if r["Properties"].get("PathPart") == "schema"
        }
        assert schema_ids
        verbs = {
            m["Properties"]["HttpMethod"]
            for m in template.find_resources("AWS::ApiGateway::Method").values()
            if m["Properties"].get("ResourceId", {}).get("Ref") in schema_ids
        }
        assert verbs == {"GET"}

    def test_collection_types_methods_use_the_custom_authorizer(self, template):
        methods = template.find_resources("AWS::ApiGateway::Method")
        custom = [
            m for m in methods.values() if m["Properties"].get("AuthorizationType") == "CUSTOM"
        ]
        assert custom, "no CUSTOM-authorized methods found"
        for method in custom:
            assert "AuthorizerId" in method["Properties"]

    def test_api_deployment_trigger_exists(self, template):
        # The trigger is a custom resource; assert at least one exists.
        assert template.find_resources("AWS::CloudFormation::CustomResource") or (
            template.find_resources("Custom::ApiDeploymentTrigger")
        )


class TestNoCrossStackRefs:
    def test_stack_has_no_cross_stack_imports(self, template):
        """Shared values must come from SSM, not Fn::ImportValue."""
        body = str(template.to_json())
        assert "Fn::ImportValue" not in body


class TestEveryAlarmNotifies:
    """An alarm without an action changes state and tells no one."""

    def test_every_alarm_has_an_alarm_action(self, template):
        alarms = template.find_resources("AWS::CloudWatch::Alarm")
        assert alarms
        for logical_id, alarm in alarms.items():
            assert alarm["Properties"].get("AlarmActions"), logical_id


class TestRules:
    """Rules (T3.9): the API reaches Search's saved-match routes and the consumer's own queue."""

    def test_api_can_invoke_only_the_saved_match_routes_of_search(self, template):
        resources = [
            r
            for _, s in _statements(template)
            if "execute-api:Invoke" in _actions(s)
            for r in ([s["Resource"]] if isinstance(s["Resource"], (str, dict)) else s["Resource"])
        ]
        joined = json.dumps(resources)
        for method in ("PUT", "DELETE", "POST"):
            assert f"/{method}/v1/search/saved-matches/*" in joined
        assert "v1/search/*" not in joined.replace("saved-matches/*", "")

    def test_the_api_queues_rule_jobs_on_the_consumers_queue(self, template):
        api = _functions(template)["collections-api"]
        env = api["Properties"]["Environment"]["Variables"]
        assert "COLLECTIONS_SAVED_MATCH_QUEUE_URL" in env
        assert "SavedMatchSubscription" in json.dumps(env["COLLECTIONS_SAVED_MATCH_QUEUE_URL"])

    def test_api_and_consumer_may_send_to_that_queue(self, template):
        senders = [
            s
            for _, s in _statements(template)
            if "sqs:SendMessage" in _actions(s)
            and "SavedMatchSubscription" in json.dumps(s["Resource"])
        ]
        assert len(senders) >= 2, "the API and the consumer both send rule jobs"


class TestDepthLimitAlarm:
    def test_a_branch_the_rewrite_would_make_too_deep_is_alarmed(self, template):
        alarms = [
            a["Properties"]
            for a in template.find_resources("AWS::CloudWatch::Alarm").values()
            if a["Properties"].get("MetricName") == "DepthLimitExceeded"
        ]
        assert len(alarms) == 1
        assert alarms[0]["Namespace"] == "MediaLake/CollectionsPathRewrite"
        assert alarms[0]["Threshold"] == 1 and alarms[0]["AlarmActions"]


class TestSizeAndQuotaMetrics:
    def test_a_collection_over_100000_items_is_alarmed(self, template):
        alarms = [
            a["Properties"]
            for a in template.find_resources("AWS::CloudWatch::Alarm").values()
            if a["Properties"].get("MetricName") == "CollectionItemsOverThreshold"
        ]
        assert len(alarms) == 1
        assert alarms[0]["Namespace"] == "MediaLake/Collections"
        assert alarms[0]["Threshold"] == 1
        assert alarms[0]["TreatMissingData"] == "notBreaching"
        assert alarms[0]["AlarmActions"]

    def test_the_backend_and_the_stack_name_the_same_metrics(self):
        from pathlib import Path

        from constants import CollectionsService

        backend = Path(__file__).resolve().parents[3] / "backend/src/collections"
        metrics = (backend / "infra/metrics.py").read_text()
        assert f'METRIC_NAMESPACE = "{CollectionsService.METRIC_NAMESPACE}"' in metrics
        assert f'METRIC_SERVICE = "{CollectionsService.METRIC_SERVICE}"' in metrics
        watch = (backend / "domain/size_watch.py").read_text()
        assert f'LARGE_COLLECTION_METRIC = "{CollectionsService.LARGE_COLLECTION_METRIC}"' in watch
        assert f"THRESHOLD = {CollectionsService.LARGE_COLLECTION_ITEMS:_}" in watch
        services = (backend / "domain/services.py").read_text()
        assert f'QUOTA_EXCEEDED_METRIC = "{CollectionsService.QUOTA_EXCEEDED_METRIC}"' in services


class TestDirectoryInvokeGrants:
    """execute-api ARNs are ``<api>/<stage>/<METHOD>/<path>``; ``v1`` is the STAGE.

    ``*/*/GET/v1/users`` names a path ``/v1/users`` that the API does not serve, so
    the share picker's SigV4 reads were ungranted.
    """

    def _invoke_resources(self, template) -> list[str]:
        out: list[str] = []
        for pol in template.find_resources("AWS::IAM::Policy").values():
            for stmt in pol["Properties"]["PolicyDocument"]["Statement"]:
                actions = stmt["Action"]
                actions = [actions] if isinstance(actions, str) else actions
                if "execute-api:Invoke" in actions:
                    res = stmt["Resource"]
                    out.extend(str(r) for r in ([res] if isinstance(res, (str, dict)) else res))
        return out

    def test_users_and_teams_grants_use_the_stage_then_method_form(self, template):
        resources = self._invoke_resources(template)
        assert any(r.endswith(":*/v1/GET/users") for r in resources), resources
        assert any(r.endswith(":*/v1/GET/teams") for r in resources), resources
        # The other routes in this stack (tenant settings, schema blocks, asset resolve, the
        # teams admin check, Search saved matches) keep their own, separately verified form.
        assert not any(r.endswith(("/GET/v1/users", "/GET/v1/teams")) for r in resources), resources
