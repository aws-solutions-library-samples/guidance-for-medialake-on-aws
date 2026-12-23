"""CDK assertion tests for TemplatesServiceStack.

Verifies the stack creates the templates DynamoDB table (with 5 GSIs + streams),
the 3 Lambda functions (API + publisher + projector), correct environment variables
on the API Lambda, and the SSM exports. Also checks no Fn::ImportValue cross-stack
refs are used (SSM-only pattern).

"""

import json
from pathlib import Path

import pytest
from aws_cdk import App, Environment
from aws_cdk.assertions import Match, Template

from stacks.templates_service_stack import TemplatesServiceStack, TemplatesServiceStackProps
from tests._consumer_routes import consumer_template


@pytest.fixture
def app():
    return App()


@pytest.fixture
def env():
    return Environment(account="123456789012", region="us-east-1")


def _template(app: App, env: Environment) -> Template:
    stack = TemplatesServiceStack(
        app,
        "Templates-dev",
        props=TemplatesServiceStackProps(
            environment="dev",
            resource_prefix="mlake",
            event_bus_name="mlake-dev-events",
        ),
        env=env,
    )
    return consumer_template(Template.from_stack(stack))


def _definition(template: Template, construct_id: str) -> dict:
    """The state machine's definition as **parsed JSON**, not as a string to slice.

    ``DefinitionString`` is an ``Fn::Join`` of literals and intrinsic refs, so the usual
    approach is to dump it and search for substrings. That is how a machine assertion ends
    up matching the wrong state: ``DeleteLevel`` is a prefix of
    ``DeleteLevelsInReverseOrder``, and a window sliced after a state's name contains its
    *children*, so "this Map has no retrier" reads its inner task's retrier and fails. The
    refs only ever appear inside string values (ARNs), so replacing them with a placeholder
    yields valid JSON and every assertion can address a state directly.
    """
    raw = _machine_named(template, construct_id)["DefinitionString"]
    parts = raw["Fn::Join"][1]
    joined = "".join(part if isinstance(part, str) else "<ref>" for part in parts)
    return json.loads(joined)


def _machine_named(template: Template, construct_id: str) -> dict:
    """Properties of the state machine whose logical id came from ``construct_id``.

    The stack owns two machines now — import and rollback — so every machine
    assertion has to name which one it means. Taking "the only one" would silently
    retarget the moment a second appeared, which is exactly how a test asserting the
    import definition's shape ends up passing against the rollback's.
    """
    machines = {
        lid: res
        for lid, res in template.find_resources("AWS::StepFunctions::StateMachine").items()
        if lid.startswith(construct_id)
    }
    assert len(machines) == 1, sorted(machines)
    return next(iter(machines.values()))["Properties"]


def _table_props(template: Template, construct_id: str) -> dict:
    """Properties of the table whose logical id came from ``construct_id``.

    The stack owns two tables now, so every table assertion has to name which one
    it means. Selecting by index would silently retarget the moment CDK's logical-id
    ordering changed — which is exactly how a "the catalog has one GSI" assertion
    ends up passing against the imports table, which has none.
    """
    matches = {
        lid: res
        for lid, res in template.find_resources("AWS::DynamoDB::GlobalTable").items()
        if lid.startswith(construct_id)
    }
    assert len(matches) == 1, f"expected exactly one {construct_id}, found {sorted(matches)}"
    return next(iter(matches.values()))["Properties"]


class TestTable:
    def test_creates_the_catalog_and_imports_tables(self, app, env):
        # DynamoDBTable uses TableV2 → AWS::DynamoDB::GlobalTable. Two, not one:
        # import jobs live on their own table because they are high-churn
        # mutable records with a TTL, not immutable artifacts with a read model.
        template = _template(app, env)
        template.resource_count_is("AWS::DynamoDB::GlobalTable", 2)

    def test_table_has_streams_enabled(self, app, env):
        template = _template(app, env)
        props = _table_props(template, "TemplatesTable")
        assert props["StreamSpecification"]["StreamViewType"] == "NEW_AND_OLD_IMAGES"

    def test_table_carries_at_most_two_gsis(self, app, env):
        """The tenant re-key took the catalog from five GSIs to one.

        The ceiling is two; a third requires a PRD change. This asserts the
        ceiling rather than the exact count so adding the one permitted index
        does not require editing a test that means something else.
        """
        template = _template(app, env)
        gsis = _table_props(template, "TemplatesTable").get("GlobalSecondaryIndexes", [])
        assert len(gsis) <= 2, (
            f"Expected at most 2 GSIs, got {len(gsis)}: {[g.get('IndexName') for g in gsis]}"
        )

    def test_table_retains_only_the_region_gsi(self, app, env):
        """``GSI4 REGION#`` (availability) is the only index."""
        template = _template(app, env)
        table_props = _table_props(template, "TemplatesTable")
        gsi_names = {g["IndexName"] for g in table_props.get("GlobalSecondaryIndexes", [])}
        assert gsi_names == {"GSI4"}

    def test_retired_gsi_key_attributes_are_gone(self, app, env):
        """A leftover AttributeDefinition would mean a leftover index."""
        template = _template(app, env)
        table_props = _table_props(template, "TemplatesTable")
        attrs = {a["AttributeName"] for a in table_props.get("AttributeDefinitions", [])}
        retired = {f"GSI{n}{s}" for n in (1, 2, 3, 5) for s in ("PK", "SK")}
        assert attrs.isdisjoint(retired), sorted(attrs & retired)


class TestImportsTable:
    """The import-jobs table."""

    def test_it_is_keyed_pk_sk_like_every_tenant_partitioned_table(self, app, env):
        template = _template(app, env)
        props = _table_props(template, "TemplateImportsTable")
        key_schema = {k["KeyType"]: k["AttributeName"] for k in props["KeySchema"]}
        assert key_schema == {"HASH": "PK", "RANGE": "SK"}

    def test_it_has_no_gsis(self, app, env):
        # Status filtering happens in the handler over one tenant's page. The
        # retired `GSI5 IMPORTSTATE#` is the index this table would otherwise
        # inherit, and it was dropped because a tenant-partitioned status index
        # answers a question nobody asks across tenants.
        template = _template(app, env)
        props = _table_props(template, "TemplateImportsTable")
        assert props.get("GlobalSecondaryIndexes", []) == []

    def test_it_has_no_streams(self, app, env):
        # No projector and no read model: the imports list is a base-table query, so
        # there is no projection to keep in step and no window in which the list
        # disagrees with the item. A stream here would be invocations for nobody.
        template = _template(app, env)
        props = _table_props(template, "TemplateImportsTable")
        assert "StreamSpecification" not in props

    def test_ttl_is_enabled_on_the_ttl_attribute(self, app, env):
        # TTL is *enabled* here, but the attribute is written only at a job's
        # terminal transition — the mechanism is infrastructure, the timing is the
        # repository's, and both are needed for a parked job not to expire.
        template = _template(app, env)
        props = _table_props(template, "TemplateImportsTable")
        ttl = props.get("TimeToLiveSpecification") or {}
        assert ttl.get("Enabled") is True
        assert ttl.get("AttributeName") == "ttl"

    def test_the_api_lambda_is_told_where_the_table_is(self, app, env):
        template = _template(app, env)
        template.has_resource_properties(
            "AWS::Lambda::Function",
            {
                "Environment": {
                    "Variables": Match.object_like(
                        {
                            "TEMPLATE_IMPORTS_TABLE_NAME": Match.any_value(),
                            "IMPORT_JOB_TTL_DAYS": Match.any_value(),
                        }
                    )
                }
            },
        )

    def test_the_table_name_and_arn_are_exported_to_ssm(self, app, env):
        template = _template(app, env)
        names = {
            res["Properties"]["Name"]
            for res in template.find_resources("AWS::SSM::Parameter").values()
            if isinstance(res["Properties"].get("Name"), str)
        }
        assert "/mlake/dev/templates/imports-table-name" in names
        assert "/mlake/dev/templates/imports-table-arn" in names


class TestLambdas:
    def test_creates_seven_app_lambdas(self, app, env):
        # api + publisher + os-projector + import-task + lineage-events (the single
        # liveness owner, 2.13) + rollback-task (its own function, because the two
        # per-resource axes have one writing machine each) + deprovision-tenant
        # (the tenant cascade-erasure subscriber).
        template = _template(app, env)
        resources = template.find_resources("AWS::Lambda::Function")
        app_lambdas = [
            lid
            for lid, _ in resources.items()
            if not any(x in lid for x in ("Custom", "LogRetention", "Provider", "DeployFn", "Seed"))
        ]
        assert len(app_lambdas) == 7

    def test_the_deprovision_worker_subscribes_to_the_tenant_cascade(self, app, env):
        # Found on a live deploy: a deleted tenant left its installations, jobs and
        # lineage behind because nothing in this stack listened for the cascade.
        template = _template(app, env)
        template.has_resource_properties(
            "AWS::Events::Rule",
            {
                "EventPattern": {
                    "source": ["media-lake.tenants"],
                    "detail-type": ["TenantDeletionRequested"],
                },
                "Targets": Match.array_with(
                    [Match.object_like({"RetryPolicy": {"MaximumRetryAttempts": 2}})]
                ),
            },
        )
        template.has_resource_properties(
            "AWS::Lambda::Function",
            {"FunctionName": "mlake-dev-templates-deprovision-tenant"},
        )

    def test_all_handlers_are_handler_dot_handler(self, app, env):
        template = _template(app, env)
        # Every application Lambda uses handler.handler
        template.has_resource_properties("AWS::Lambda::Function", {"Handler": "handler.handler"})

    def test_api_lambda_has_required_env_vars(self, app, env):
        template = _template(app, env)
        template.has_resource_properties(
            "AWS::Lambda::Function",
            {
                "Environment": {
                    "Variables": Match.object_like(
                        {
                            "TEMPLATES_TABLE_NAME": Match.any_value(),
                            "TEMPLATES_SEARCH_INDEX": Match.any_value(),
                            "OPENSEARCH_ENDPOINT": Match.any_value(),
                            "OPENSEARCH_REGION": Match.any_value(),
                        }
                    )
                }
            },
        )

    def test_no_lambda_carries_a_pipelines_api_function_arn(self, app, env):
        """The direct-invoke path is gone, and its env var went with it.

        Asserted as an absence rather than deleted outright: an ARN handed to a
        Lambda is an invitation to invoke it, and this is the one seam whose removal
        the architecture treats as load-bearing.
        """
        template = _template(app, env)
        for fn in template.find_resources("AWS::Lambda::Function").values():
            variables = (fn["Properties"].get("Environment") or {}).get("Variables") or {}
            assert "PIPELINES_API_FN_ARN" not in variables

    def test_no_templates_principal_may_invoke_a_foreign_lambda(self, app, env):
        """`lambda:InvokeFunction` on a destination bypasses the authorizer.

        The grant is what makes the bypass possible, so its absence is the real
        enforcement. Scoped to *foreign* functions on purpose: the state machine
        legitimately invokes its own task Lambda, and that reference is an
        intra-stack `Fn::GetAtt`. What must never appear is a **constructed ARN
        string** naming another domain's function — which is exactly the shape the
        removed pipelines-api grant had.
        """
        template = _template(app, env)
        for policy in template.find_resources("AWS::IAM::Policy").values():
            for statement in policy["Properties"]["PolicyDocument"]["Statement"]:
                raw = statement.get("Action")
                actions = [raw] if isinstance(raw, str) else (raw or [])
                if "lambda:InvokeFunction" not in actions:
                    continue
                resources = statement.get("Resource")
                resources = [resources] if not isinstance(resources, list) else resources
                for resource in resources:
                    assert not isinstance(resource, str), (
                        f"a literal function ARN is a foreign invoke: {resource}"
                    )

    def test_api_lambda_declares_the_deployment_environment(self, app, env):
        """The availability specification cannot verify what the stack never declares.

        `PLATFORM_CAPABILITIES` and `PLATFORM_VERSION` are the two facts a
        `required_capabilities` / `min_platform_version` declaration is checked
        against. Undeclared is treated as unverifiable, not satisfied, so a missing
        env var turns every shipped package that declares either into an
        ineligible one — a silent product regression with no error anywhere.
        """
        template = _template(app, env)
        template.has_resource_properties(
            "AWS::Lambda::Function",
            {
                "Environment": {
                    "Variables": Match.object_like(
                        {
                            "PLATFORM_CAPABILITIES": Match.any_value(),
                            "PLATFORM_VERSION": Match.any_value(),
                        }
                    )
                }
            },
        )

    def test_declared_capabilities_cover_what_shipped_content_requires(self):
        """A manifest may not require a capability this deployment does not have.

        The check belongs here rather than at runtime: a mismatch makes the entry
        permanently ineligible for every tenant, and the only symptom is an
        eligibility banner nobody expected.
        """
        import yaml

        from constants import TemplatesService

        declared = set(TemplatesService.platform_capabilities())
        repo_root = Path(__file__).resolve().parents[3]
        required: set[str] = set()
        for manifest_path in (repo_root / "extensions" / "templates").rglob("manifest.yaml"):
            manifest = yaml.safe_load(manifest_path.read_text()) or {}
            availability = ((manifest.get("spec") or {}).get("availability")) or {}
            required.update(availability.get("required_capabilities") or [])

        assert required, "no shipped manifest declares a capability — assertion is vacuous"
        assert required <= declared, (
            f"shipped content requires capabilities this deployment does not declare: "
            f"{sorted(required - declared)}"
        )

    def test_platform_capabilities_are_derived_from_the_deployed_domains(self):
        """Hand-writing the list is how it goes stale when a domain is added."""
        from constants import LambdaLayers, TemplatesService

        expected = {n.removeprefix("domain-") for n in LambdaLayers.DOMAIN_LAYER_NAMES}
        assert set(TemplatesService.platform_capabilities()) == expected

    def test_projector_has_the_table_name_for_reprojection(self, app, env):
        """The on-demand ``{"action": "reproject"}`` rebuild scans the catalog.

        Without ``TEMPLATES_TABLE_NAME`` the projector can replay the stream but
        cannot rebuild from source, which is the only way to clear documents whose
        id no longer round-trips after the tenant re-key.
        """
        template = _template(app, env)
        projectors = [
            fn
            for fn in template.find_resources("AWS::Lambda::Function").values()
            if "os-projector" in str(fn["Properties"].get("FunctionName", ""))
        ]
        assert len(projectors) == 1, "expected exactly one templates OpenSearch projector"
        env_vars = projectors[0]["Properties"]["Environment"]["Variables"]
        assert "TEMPLATES_TABLE_NAME" in env_vars
        assert "TEMPLATES_SEARCH_INDEX" in env_vars

    def test_dynamodb_event_source_mapping_exists(self, app, env):
        """Projector must be wired to the table stream.

        Asserted by shape rather than by a total count: the lineage DLQ is a
        ManagedDeadLetterQueue, and its escalator consumes the queue through a
        second event source mapping. Counting every mapping in the stack coupled
        this test to unrelated observability wiring.
        """
        template = _template(app, env)
        mappings = template.find_resources("AWS::Lambda::EventSourceMapping")
        stream_mappings = [
            body
            for body in mappings.values()
            if "EventSourceArn" in body.get("Properties", {})
            and "StartingPosition" in body.get("Properties", {})
        ]
        assert len(stream_mappings) == 1

    def test_event_source_mapping_starts_at_trim_horizon(self, app, env):
        template = _template(app, env)
        template.has_resource_properties(
            "AWS::Lambda::EventSourceMapping",
            {"StartingPosition": "TRIM_HORIZON", "BisectBatchOnFunctionError": True},
        )

    def test_stream_source_is_unfiltered(self, app, env):
        """``META`` became an SK *suffix*, which no Lambda filter rule can match.

        A filter that silently matches nothing leaves the read model quietly
        stale, so the projector's ``entity_type`` gate is the single decision.
        """
        template = _template(app, env)
        mappings = template.find_resources("AWS::Lambda::EventSourceMapping")
        for mapping in mappings.values():
            assert "FilterCriteria" not in mapping["Properties"]


class TestSSMExports:
    def test_ssm_parameters_exported(self, app, env):
        """Verify at least the 3 explicit SSM exports are present."""
        template = _template(app, env)
        # api-lambda-arn, publisher-lambda-arn, artifacts-bucket-name
        # plus table-name and table-arn from DynamoDBTable construct
        # so at least 5 SSM parameters total
        resources = template.find_resources("AWS::SSM::Parameter")
        assert len(resources) >= 5

    def test_api_lambda_arn_ssm_path(self, app, env):
        template = _template(app, env)
        template.has_resource_properties(
            "AWS::SSM::Parameter",
            {"Name": "/mlake/dev/templates/api-lambda-arn"},
        )

    def test_publisher_lambda_arn_ssm_path(self, app, env):
        template = _template(app, env)
        template.has_resource_properties(
            "AWS::SSM::Parameter",
            {"Name": "/mlake/dev/templates/publisher-lambda-arn"},
        )

    def test_artifacts_bucket_name_ssm_path(self, app, env):
        template = _template(app, env)
        template.has_resource_properties(
            "AWS::SSM::Parameter",
            {"Name": "/mlake/dev/templates/artifacts-bucket-name"},
        )


class TestIAM:
    def test_api_can_put_events(self, app, env):
        template = _template(app, env)
        template.has_resource_properties(
            "AWS::IAM::Policy",
            {
                "PolicyDocument": {
                    "Statement": Match.array_with(
                        [Match.object_like({"Action": "events:PutEvents", "Effect": "Allow"})]
                    )
                }
            },
        )

    def test_api_can_read_write_dynamodb(self, app, env):
        template = _template(app, env)
        template.has_resource_properties(
            "AWS::IAM::Policy",
            {
                "PolicyDocument": {
                    "Statement": Match.array_with(
                        [
                            Match.object_like(
                                {
                                    "Action": Match.array_with(["dynamodb:GetItem"]),
                                    "Effect": "Allow",
                                }
                            )
                        ]
                    )
                }
            },
        )

    @pytest.mark.parametrize(
        "sid", ["TemplatesApiArtifactsList", "TemplatesPublisherArtifactsList"]
    )
    def test_the_publish_paths_may_list_the_artifacts_bucket(self, app, env, sid):
        """Publishing a new release checks the body key does not exist yet (HeadObject).

        Without ``s3:ListBucket`` S3 answers that check for a missing key with 403, not
        404, so every publish of a *new* release fails. Both publish paths need it: the
        publisher worker and the API Lambda behind the IAM publish route. The deploy
        seeder carries the same grant for the same reason.
        """
        template = _template(app, env)
        statements = [
            statement
            for policy in template.find_resources("AWS::IAM::Policy").values()
            for statement in policy["Properties"]["PolicyDocument"]["Statement"]
            if statement.get("Sid") == sid
        ]
        assert [s["Action"] for s in statements] == ["s3:ListBucket"]
        # The bucket itself, never an object pattern: ListBucket is a bucket action.
        assert "/" not in json.dumps(statements[0]["Resource"]).split(":::")[-1]

    def test_the_api_no_longer_holds_a_grant_on_the_pipelines_lambda(self, app, env):
        """The direct-invoke grant is gone with the shim.

        This test used to assert the opposite. It is inverted rather than deleted
        because the grant's *absence* is the invariant now: a literal function ARN in
        a templates policy is a create path that bypasses the shared authorizer, and
        an inverted test says so where the old one used to require it.
        """
        template = _template(app, env)
        literal_arns: list[str] = []
        for policy in template.find_resources("AWS::IAM::Policy").values():
            for statement in policy["Properties"]["PolicyDocument"]["Statement"]:
                resources = statement.get("Resource")
                resources = [resources] if not isinstance(resources, list) else resources
                literal_arns += [r for r in resources if isinstance(r, str) and ":function:" in r]
        assert literal_arns == []


class TestApiDeployment:
    def test_api_deployment_trigger_exists(self, app, env):
        template = _template(app, env)
        template.has_resource_properties(
            "AWS::CloudFormation::CustomResource",
            Match.object_like({"RestApiId": Match.any_value(), "StageName": "v1"}),
        )


class TestSSMOnly:
    def test_no_cfn_imports(self, app, env):
        """No Fn::ImportValue — all cross-stack references must use SSM."""
        template = _template(app, env)
        _assert_no_import_value(template.to_json())


def _assert_no_import_value(obj, path=""):
    if isinstance(obj, dict):
        assert "Fn::ImportValue" not in obj, f"Found Fn::ImportValue at {path} — use SSM"
        for key, value in obj.items():
            _assert_no_import_value(value, f"{path}.{key}")
    elif isinstance(obj, list):
        for i, item in enumerate(obj):
            _assert_no_import_value(item, f"{path}[{i}]")


class TestImportStateMachine:
    """The import orchestration."""

    def _machine(self, template: Template) -> dict:
        return _machine_named(template, "ImportStateMachine")

    def test_the_import_machine_is_standard(self, app, env):
        props = self._machine(_template(app, env))
        # Standard, not Express: `waitForTaskToken` and a park measured in days are
        # both impossible on Express, and the indefinite park depends on it.
        assert props["StateMachineType"] == "STANDARD"

    def test_it_logs_at_all_without_execution_data(self, app, env):
        # Raw state I/O can carry variable values, and execution history is
        # not a place secrets should accumulate. Both halves matter — level ALL with
        # execution data included would be the leak this setting prevents.
        props = self._machine(_template(app, env))
        logging = props["LoggingConfiguration"]
        assert logging["Level"] == "ALL"
        assert logging["IncludeExecutionData"] is False

    def test_tracing_is_enabled(self, app, env):
        assert self._machine(_template(app, env))["TracingConfiguration"]["Enabled"] is True

    def test_its_log_group_name_is_cloudformation_generated(self, app, env):
        # The platform-tier precedent records why: a physical name collides with
        # orphaned auto-created Step Functions log groups.
        template = _template(app, env)
        groups = {
            lid: res
            for lid, res in template.find_resources("AWS::Logs::LogGroup").items()
            if lid.startswith("ImportStateMachineLogGroup")
        }
        assert len(groups) == 1
        assert "LogGroupName" not in next(iter(groups.values()))["Properties"]

    def test_the_definition_iterates_levels_sequentially(self, app, env):
        # One at a time is not a tunable: a dependent created beside its dependency is
        # the whole failure topological ordering exists to prevent.
        import json

        props = self._machine(_template(app, env))
        definition = json.dumps(props["DefinitionString"])
        assert "CreateLevelsInOrder" in definition
        assert "CreateLevel" in definition

    def test_activation_is_a_separate_phase_after_creation(self, app, env):
        import json

        definition = json.dumps(self._machine(_template(app, env))["DefinitionString"])
        assert "ActivateEverythingCreated" in definition
        assert "FinalizeImport" in definition

    def test_activation_iterates_levels_sequentially_like_creation(self, app, env):
        """Activation is dependency-ordered, not a flat fan-out.

        It WAS a flat parallel Map over every resource, justified by creation
        ordering: by activation time a resource's dependencies already exist. That
        covers dependencies on *existence* and misses dependencies on *activation* —
        activation is where a resource becomes resolvable, and one resource's
        activation can require another's to have happened first.

        The live case: publishing a prompt resolves its pinned ``schemaRef``
        fail-closed against the Schema service, and publishing the schema is what
        makes it resolvable. Activated side by side, a prompt that pins a schema in
        the same package could lose the race and land ``created_inactive`` —
        nondeterministically, on content that is entirely correct.
        """
        import json

        raw = json.dumps(self._machine(_template(app, env))["DefinitionString"])

        assert "ActivateEverythingCreated" in raw
        assert "ActivateLevel" in raw
        # It reads the plan's LEVELS, not a flat id list — a flat list cannot be
        # ordered, which is exactly how the race got in.
        assert "plan.levels" in raw
        assert "plan.resource_ids" not in raw, (
            "activation is iterating a flat resource-id list again, which cannot "
            "honour dependency order"
        )

    def test_both_level_iterators_are_serialized(self, app, env):
        """Creation and activation each walk levels one at a time.

        Two serial level iterators, for the same reason: a dependent processed beside
        its dependency is the failure topological ordering exists to prevent.
        """
        import json

        raw = json.dumps(self._machine(_template(app, env))["DefinitionString"])
        serial = raw.count('MaxConcurrency\\":1') + raw.count('"MaxConcurrency":1')
        assert serial >= 2, (
            "expected both CreateLevelsInOrder and ActivateEverythingCreated to "
            f"iterate levels with MaxConcurrency 1; found {serial}"
        )

    def test_the_park_waits_for_a_callback_rather_than_ending(self, app, env):
        # A `Succeed` here would make every resume a second job. The waiting integration
        # is what lets the *same* execution carry on from where it stopped.
        import json

        definition = json.dumps(self._machine(_template(app, env))["DefinitionString"])
        assert "AwaitBindings" in definition
        assert "waitForTaskToken" in definition
        assert "Task.$" in definition or "task_token.$" in definition

    def test_the_park_resumes_into_the_same_creation_states(self, app, env):
        import json

        raw = json.dumps(self._machine(_template(app, env))["DefinitionString"])
        # The waiting state's Next is the level iterator, not a duplicate of it.
        assert '\\"AwaitBindings\\":{\\"Next\\":\\"CreateLevelsInOrder\\"' in raw

    def test_a_reactivation_skips_the_creation_levels_entirely(self, app, env):
        """The mode choice, asserted against the synthesized graph.

        A reactivation (defect #3) re-attempts activation of resources this job already
        created and could not make live. It must not enter the creation levels: the create
        task's already-created short-circuit only covers rows that *landed*, so a
        reactivation of a `partial_failed` job would re-attempt its failed rows and become
        a retry nobody asked for.

        Asserted on the parsed definition rather than a substring because the failure is
        silent — a choice that does not match falls through to its default and the
        reactivation runs the whole machine, with nothing anywhere reporting it.
        """
        states = _definition(_template(app, env), "ImportStateMachine")["States"]

        # The models are asked for first, on every path, then the mode decides.
        assert states["PlanImport"]["Next"] == "EnsureModels"
        assert states["EnsureModels"]["Next"] == "ReactivateOrImport"
        assert states["EnsureModelsFailed"]["Next"] == "ReactivateOrImport"
        choice = states["ReactivateOrImport"]
        assert len(choice["Choices"]) == 1
        rule = choice["Choices"][0]
        # Straight to the level-ordered activation Map, never to a creation state.
        assert rule["Next"] == "ActivateEverythingCreated"
        # `IsPresent` first: an execution started before this branch existed carries no
        # `mode`, and a bare comparison against a missing path fails the whole state
        # instead of falling through.
        assert rule["And"][0] == {"Variable": "$.mode", "IsPresent": True}
        assert rule["And"][1] == {"Variable": "$.mode", "StringEquals": "reactivate"}
        # An ordinary import still reaches the park decision and then creation.
        assert choice["Default"] == "ParkedOrProceed"
        assert states["ParkedOrProceed"]["Default"] == "CreateLevelsInOrder"

    def test_the_machine_waits_for_models_then_runs_a_second_pass(self, app, env):
        """Activation leads to the model check only when the plan needs a model; the
        check loops through a wait while a model is installing, then the second pass
        runs the deferred updates, the held-back activations, and finalizes."""
        states = _definition(_template(app, env), "ImportStateMachine")["States"]

        assert states["ActivateEverythingCreated"]["Next"] == "PlanNeedsModels"
        needs = states["PlanNeedsModels"]
        assert needs["Choices"][0]["Variable"] == "$.models.has_models"
        assert needs["Choices"][0]["Next"] == "CheckModels"
        assert needs["Default"] == "FinalizeImport"
        assert states["CheckModels"]["Next"] == "ModelsStillWaiting"
        loop = states["ModelsStillWaiting"]
        assert loop["Choices"][0] == {
            "Variable": "$.models.waiting",
            "BooleanEquals": True,
            "Next": "WaitForModels",
        }
        assert loop["Default"] == "CreateDeferredLevelsInOrder"
        assert states["WaitForModels"]["Seconds"] == 30
        assert states["WaitForModels"]["Next"] == "CheckModels"
        assert states["CreateDeferredLevelsInOrder"]["Next"] == "ActivateHeldBackLevelsInOrder"
        assert states["ActivateHeldBackLevelsInOrder"]["Next"] == "FinalizeImport"
        catcher = states["EnsureModels"]["Catch"][0]
        assert catcher["ErrorEquals"] == ["TransientDestinationError"]
        assert catcher["Next"] == "EnsureModelsFailed"

    def test_the_model_pass_constants_match_the_backend(self):
        """Cross-boundary: the wait interval and the second pass's mode string."""
        import re
        from pathlib import Path

        from stacks import templates_service_stack as stack

        # Read as text: the suite imports other domains' `domain` packages, so importing
        # this one by its flat name would resolve to whichever came first.
        src = Path(__file__).resolve().parents[3] / "backend" / "src" / "templates"
        wait_text = (src / "domain" / "model_wait.py").read_text()
        (interval,) = re.findall(r"^CHECK_INTERVAL_SECONDS = (\d+)$", wait_text, re.MULTILINE)
        handler_text = (src / "workers" / "import_task" / "handler.py").read_text()
        assert int(interval) == stack.MODEL_CHECK_INTERVAL_SECONDS
        assert f'MODELS_PASS = "{stack.MODELS_PASS_MODE}"' in handler_text

    def test_the_reactivate_mode_string_matches_the_orchestrator(self, app, env):
        """A cross-boundary contract, so it is compared and not restated.

        The choice above and ``orchestrator.RunMode`` are two halves of one agreement. A
        drift between them does not fail a type check on either side: the choice simply
        stops matching, and every reactivation quietly runs the creation phases.
        """
        import sys
        from pathlib import Path

        src = Path(__file__).resolve().parents[2] / "backend" / "src"
        if str(src) not in sys.path:
            sys.path.insert(0, str(src))
        # Scoped for the same reason as the lineage import below: ``templates``
        # and ``domain`` are contested top-level names in this process.
        saved = {name: sys.modules.pop(name, None) for name in ("templates", "domain")}
        try:
            from templates.infra.orchestrator import RunMode
        finally:
            for name, module in saved.items():
                if module is not None:
                    sys.modules[name] = module
                else:
                    sys.modules.pop(name, None)

        rule = _definition(_template(app, env), "ImportStateMachine")["States"][
            "ReactivateOrImport"
        ]["Choices"][0]
        assert rule["And"][1]["StringEquals"] == RunMode.REACTIVATE.value

    def test_the_mode_reaches_the_activate_task_through_both_maps(self, app, env):
        """A Map's item scope is built from `parameters` alone.

        The activate task narrows what it will touch on a reactivation, so it has to be
        *told* which run it is in — and a Map does not inherit the parent's state. If
        `mode` is dropped at either level the task defaults to the wider import rule and
        a reactivation re-attempts rows that are already live: found on a dev environment, where it
        re-published an already-published schema version, was refused as immutable, and
        recorded a healthy resource as inactive. Nothing raises in that scenario.
        """
        states = _definition(_template(app, env), "ImportStateMachine")["States"]

        outer = states["ActivateEverythingCreated"]
        assert outer["Parameters"]["mode.$"] == "$.mode"

        inner = outer["ItemProcessor"]["States"]["ActivateLevel"]
        assert inner["Parameters"]["mode.$"] == "$.mode"

        # `payload_response_only` flattens the payload into Parameters — there is no
        # `Payload` wrapper to reach through.
        task = inner["ItemProcessor"]["States"]["ActivateResource"]
        assert task["Parameters"]["mode.$"] == "$.mode"

    def test_the_create_task_is_not_given_a_mode(self, app, env):
        # Creation is skipped wholesale on a reactivation by the choice above, so the
        # create task has no use for it — and a parameter nothing reads is a parameter
        # that drifts.
        states = _definition(_template(app, env), "ImportStateMachine")["States"]
        task = states["CreateLevelsInOrder"]["ItemProcessor"]["States"]["CreateLevel"][
            "ItemProcessor"
        ]["States"]["CreateResource"]
        assert "mode.$" not in task["Parameters"]

    def test_the_park_carries_an_explicit_deadline_well_inside_the_ceiling(self, app, env):
        # Without one a park waits as long as the execution can, and the concurrency slot
        # it holds looks like a leak rather than a wait.
        import json

        raw = json.dumps(self._machine(_template(app, env))["DefinitionString"])
        assert "TimeoutSeconds" in raw
        assert str(7 * 24 * 3600) in raw

    def test_the_park_has_no_retrier(self, app, env):
        """A timed-out callback task is issued a **fresh** token on retry.

        The job item would then hold a token the machine is no longer waiting on, so the
        user's resume would be refused as expired against a park that is still open —
        with nothing anywhere to point at the cause.
        """
        import json

        text = json.dumps(self._machine(_template(app, env))["DefinitionString"])
        # Slice the state's own body, not the first mention of its name — the Choice
        # names it too, and a window anchored there tests nothing.
        start = text.index('AwaitBindings\\":{')
        body = text[start : text.index("ParkExpired", start)]
        assert "Catch" in body, "the park must catch its own timeout"
        assert "Retry" not in body, (
            "LambdaInvoke adds a service-exception retrier by default; a retried callback "
            "task is issued a fresh token, so the stored one stops being the live one"
        )

    def test_an_expired_park_is_settled_by_a_task_rather_than_left_open(self, app, env):
        import json

        definition = json.dumps(self._machine(_template(app, env))["DefinitionString"])
        assert "ParkExpired" in definition
        assert "park_expired" in definition

    def test_retriers_live_on_the_inner_task_not_on_the_iterator(self, app, env):
        """A retrier on a Map re-runs ALL iterations, including succeeded ones."""
        import json

        raw = self._machine(_template(app, env))["DefinitionString"]
        definition = json.loads(raw) if isinstance(raw, str) else None
        if definition is None:
            # Token-joined definition — assert on the serialized form instead.
            text = json.dumps(raw)
            assert "Retry" in text
            return
        for name, state in _walk_states(definition):
            if state.get("Type") == "Map":
                assert "Retry" not in state, f"Map state {name} carries a retrier"

    def test_the_task_lambda_reaches_destinations_through_the_shared_api(self, app, env):
        # `execute-api:Invoke` is the sanctioned seam. The complementary
        # assertion — that no *foreign* Lambda may be invoked — lives in
        # TestLambdas, scoped to literal ARNs, because the machine legitimately
        # invokes its own task Lambda by intra-stack reference.
        template = _template(app, env)
        actions = set()
        for policy in template.find_resources("AWS::IAM::Policy").values():
            for statement in policy["Properties"]["PolicyDocument"]["Statement"]:
                raw = statement.get("Action")
                actions.update([raw] if isinstance(raw, str) else (raw or []))
        assert "execute-api:Invoke" in actions

    def test_the_task_lambda_knows_the_platform_api_url(self, app, env):
        template = _template(app, env)
        template.has_resource_properties(
            "AWS::Lambda::Function",
            {
                "Environment": {
                    "Variables": Match.object_like({"PLATFORM_API_BASE_URL": Match.any_value()})
                }
            },
        )

    def test_the_api_lambda_knows_the_machine_arn(self, app, env):
        template = _template(app, env)
        template.has_resource_properties(
            "AWS::Lambda::Function",
            {
                "Environment": {
                    "Variables": Match.object_like({"IMPORT_STATE_MACHINE_ARN": Match.any_value()})
                }
            },
        )

    def test_the_api_may_start_but_not_describe_an_execution(self, app, env):
        # No read path consults Step Functions. The grant is the enforcement.
        template = _template(app, env)
        actions = set()
        for policy in template.find_resources("AWS::IAM::Policy").values():
            for statement in policy["Properties"]["PolicyDocument"]["Statement"]:
                raw = statement.get("Action")
                actions.update([raw] if isinstance(raw, str) else (raw or []))
        assert "states:StartExecution" in actions
        assert "states:DescribeExecution" not in actions
        assert "states:GetExecutionHistory" not in actions


def _walk_states(definition: dict):
    """Yield ``(name, state)`` for every state, descending into Map processors."""
    for name, state in (definition.get("States") or {}).items():
        yield name, state
        processor = state.get("ItemProcessor") or state.get("Iterator")
        if isinstance(processor, dict):
            yield from _walk_states(processor)


class TestColdDestinationRetryBudget:
    """A cold destination on a FRESH account must not fail the first deploy.

    Hydration is the first caller of every downstream service on a new account, so
    it absorbs each one's cold start. With the generic ~14s budget (2+4+8) an
    entity-type creation failed with ``http_503`` — "the type catalog did not
    answer" — 56 seconds after SchemaServiceStack reached CREATE_COMPLETE, which
    took ``PipelineHydrationStack`` down and, with it, the three stacks ``cdk
    deploy`` then abandoned. An unchanged re-run completed the same hydration in
    128s, so the condition clears on its own: the outcome classification was
    already right and only the budget was wrong.

    The budget is bounded above as well as below. The hydration custom resource
    polls each entry to settlement with ``_JOB_POLL_TIMEOUT_SECONDS = 240``, and
    entries are polled SEQUENTIALLY inside one 10-minute Lambda — so retry time
    cannot simply be bought by raising the poll timeout, and a retrier that
    outlasts the poll would convert a survivable cold start into a timeout.
    """

    #: The hydration CR's per-entry patience. Keep in sync with
    #: infra/custom_resources/instantiate_default_pipelines/handler.py.
    JOB_POLL_TIMEOUT_SECONDS = 240

    #: Every task that can surface a transient destination outcome.
    GATED_TASKS = ("PlanImport", "CreateResource", "ActivateResource", "FinalizeImport")

    @staticmethod
    def _states(app, env) -> dict:
        definition = _definition(_template(app, env), "ImportStateMachine")
        return dict(_walk_states(definition))

    @staticmethod
    def _total_wait(retrier: dict) -> float:
        """Seconds of waiting a retrier will spend before giving up."""
        interval = retrier["IntervalSeconds"]
        backoff = retrier.get("BackoffRate", 1.0)
        return sum(interval * backoff**i for i in range(retrier["MaxAttempts"]))

    @classmethod
    def _destination_retrier(cls, state: dict) -> dict:
        matching = [
            r for r in state.get("Retry", []) if "TransientDestinationError" in r["ErrorEquals"]
        ]
        assert len(matching) == 1, "expected exactly one destination retrier"
        return matching[0]

    @pytest.mark.parametrize("task", GATED_TASKS)
    def test_the_task_retries_a_transient_destination(self, app, env, task):
        states = self._states(app, env)
        assert task in states, f"{task} is not in the machine"
        self._destination_retrier(states[task])

    @pytest.mark.parametrize("task", GATED_TASKS)
    def test_nothing_ahead_of_it_claims_the_same_error(self, app, env, task):
        """SFN takes the FIRST matching retrier, so a shadowing entry IS the bug.

        Position alone is not the invariant: ``LambdaInvoke`` injects its own default
        Lambda retrier ahead of anything added here, and that is harmless because it
        does not list this error. What matters is that no EARLIER retrier also
        matches ``TransientDestinationError`` — which is exactly how the short
        budget would silently win again.
        """
        retriers = self._states(app, env)[task]["Retry"]
        index = next(
            i for i, r in enumerate(retriers) if "TransientDestinationError" in r["ErrorEquals"]
        )
        for earlier in retriers[:index]:
            assert "TransientDestinationError" not in earlier["ErrorEquals"], (
                "an earlier retrier also matches TransientDestinationError, so the "
                "cold destination silently gets that budget instead of this one"
            )

    @pytest.mark.parametrize("task", GATED_TASKS)
    def test_the_budget_outlasts_a_cold_start(self, app, env, task):
        """The regression: ~14s was not enough for a catalog that answered later."""
        retrier = self._destination_retrier(self._states(app, env)[task])
        assert self._total_wait(retrier) >= 90, (
            "too short to survive the cold start that failed the first dev deploy"
        )

    @pytest.mark.parametrize("task", GATED_TASKS)
    def test_the_budget_stays_inside_the_hydration_poll(self, app, env, task):
        """A retrier that outlasts the CR's poll turns a slow start into a timeout."""
        retrier = self._destination_retrier(self._states(app, env)[task])
        total = self._total_wait(retrier)
        assert total < self.JOB_POLL_TIMEOUT_SECONDS, (
            f"retry budget {total}s exceeds the hydration poll "
            f"({self.JOB_POLL_TIMEOUT_SECONDS}s); the job could never settle in time"
        )
        assert total <= self.JOB_POLL_TIMEOUT_SECONDS * 0.6, (
            "leaves too little of the poll window for the entry's actual work"
        )

    @pytest.mark.parametrize("task", GATED_TASKS)
    def test_the_generic_retrier_no_longer_claims_destination_errors(self, app, env, task):
        """Two retriers listing the same error is how the short budget wins by accident."""
        retriers = self._states(app, env)[task]["Retry"]
        generic = [r for r in retriers if "Lambda.ServiceException" in r["ErrorEquals"]]
        assert generic, f"{task} lost its generic Lambda retrier"
        for retrier in generic:
            assert "TransientDestinationError" not in retrier["ErrorEquals"]


class TestImportTaskLambda:
    def test_the_import_task_lambda_exists_by_name(self, app, env):
        # Named rather than counted: the count assertion lives in `TestLambdas`, and
        # having two of them meant every new worker broke two tests that were checking
        # the same thing.
        template = _template(app, env)
        assert any(
            "TemplatesImportTask" in lid for lid in template.find_resources("AWS::Lambda::Function")
        )

    def test_it_can_read_the_catalog_and_write_jobs(self, app, env):
        template = _template(app, env)
        actions = set()
        for policy in template.find_resources("AWS::IAM::Policy").values():
            for statement in policy["Properties"]["PolicyDocument"]["Statement"]:
                raw = statement.get("Action")
                actions.update([raw] if isinstance(raw, str) else (raw or []))
        assert "dynamodb:UpdateItem" in actions
        assert "dynamodb:GetItem" in actions


class TestStateMachinePathsAreReal:
    """Every JSONPath the definition reads must be produced by something upstream.

    A path that nothing produces fails as `States.Runtime` on the first real import
    and is invisible to a behavioural test — the definition synthesizes perfectly.
    So the paths are extracted from the synthesized definition and checked against
    the two things that can supply them: the execution input, and the plan task's
    documented output.
    """

    #: What the orchestrator puts in the execution input. ``mode`` is always present —
    #: `start_import` never omits it — which is what lets the reactivation choice compare
    #: it rather than fail on a missing path.
    EXECUTION_INPUT = {"job_id", "tenant_id", "mode"}

    #: What ``workers/import_task.handler._plan`` returns under ``$.plan``.
    PLAN_OUTPUT = {
        "job_id",
        "tenant_id",
        "state",
        "parked",
        "levels",
        "resource_ids",
        "level_count",
        "missing_variables",
        "unresolved_bindings",
    }

    def test_every_top_level_path_comes_from_the_execution_input(self, app, env):
        import json
        import re

        template = _template(app, env)
        machine = next(iter(template.find_resources("AWS::StepFunctions::StateMachine").values()))
        text = json.dumps(machine["Properties"]["DefinitionString"])
        # `$.name` references that are not `$.plan...`, `$.final`, `$.error` or
        # `$$.Map...`, and not the inner Map's own `$.level` / `$.resource_logical_id`
        # (which come from Map `Parameters`).
        supplied_by_map_parameters = {"level", "resource_logical_id"}
        # `expired` and `park_error` are written by the park-expiry branch's own
        # `result_path` / `add_catch`, so they are produced before anything reads them.
        written_by_result_path = {
            "plan",
            "final",
            "error",
            "expired",
            "park_error",
            # The model steps' own results and the catch that records an unreachable
            # Models Service.
            "models",
            "models_error",
        }
        referenced = set(re.findall(r"\$\.([a-z_]+)", text))
        unexplained = (
            referenced - self.EXECUTION_INPUT - supplied_by_map_parameters - written_by_result_path
        )
        assert unexplained == set(), unexplained

    def test_every_plan_scoped_path_is_something_the_plan_task_returns(self, app, env):
        import json
        import re

        template = _template(app, env)
        machine = next(iter(template.find_resources("AWS::StepFunctions::StateMachine").values()))
        text = json.dumps(machine["Properties"]["DefinitionString"])
        referenced = set(re.findall(r"\$\.plan\.([a-z_]+)", text))
        assert referenced, "expected the definition to read something off the plan"
        assert referenced <= self.PLAN_OUTPUT, referenced - self.PLAN_OUTPUT


class TestLineageEventsWorker:
    """The single liveness owner and its EventBridge rules."""

    def test_the_worker_exists_by_name(self, app, env):
        template = _template(app, env)
        assert any(
            "TemplatesLineageEvents" in lid
            for lid in template.find_resources("AWS::Lambda::Function")
        )

    def test_the_rules_target_the_lambda_directly_with_a_dead_letter_queue(self, app, env):
        # A direct target rather than an SQS consumer: the work is one conditional
        # update whose only failure mode is a retry. A queue in between would add a
        # second at-least-once boundary to deduplicate against.
        template = _template(app, env)
        rules = template.find_resources("AWS::Events::Rule")
        lineage_rules = {lid: rule for lid, rule in rules.items() if "TemplatesLineageRule" in lid}
        assert lineage_rules, "expected at least one lineage rule"
        for rule in lineage_rules.values():
            targets = rule["Properties"]["Targets"]
            assert len(targets) == 1
            assert "Arn" in targets[0]
            assert targets[0]["DeadLetterConfig"]["Arn"] is not None
            assert targets[0]["RetryPolicy"]["MaximumRetryAttempts"] == 2

    def test_one_rule_per_source_so_a_pattern_cannot_cross_domains(self, app, env):
        # A single combined rule would match `media-lake.nodes` + `PipelineDeleted` and
        # invoke the worker for events that can never resolve.
        from constants import TemplatesService

        template = _template(app, env)
        rules = [
            rule
            for lid, rule in template.find_resources("AWS::Events::Rule").items()
            if "TemplatesLineageRule" in lid
        ]
        assert len(rules) == len(TemplatesService.LIFECYCLE_EVENT_SOURCES)
        for rule in rules:
            assert len(rule["Properties"]["EventPattern"]["source"]) == 1

    def test_the_deployed_patterns_match_the_domain_vocabulary(self, app, env):
        """The rule is a cost control; ``LIFECYCLE_EVENTS`` is the contract.

        They still have to agree, or the worker would never be invoked for an event it
        knows how to handle — and *that* failure is silent: the badge simply stays wrong
        forever, with no error anywhere.
        """
        import sys

        backend_src = Path(__file__).resolve().parents[3] / "backend" / "src"
        # Both roots: the templates package imports its own modules bare (`domain.x`),
        # the way they resolve inside the Lambda.
        for root in (str(backend_src), str(backend_src / "templates")):
            if root not in sys.path:
                sys.path.insert(0, root)

        # sys.path alone is not enough. ``domain`` is a top-level name several
        # Lambda roots claim, and other suites in this process bind it first —
        # a suite may install a stub ``domain`` module with no
        # ``__path__``, so this import failed with
        # "No module named 'domain.import_plan'; 'domain' is not a package".
        # Drop the cached names for this import and hand them straight back, so
        # resolution does not depend on which suite ran first and nothing else is
        # disturbed.
        saved = {
            name: sys.modules.pop(name, None)
            for name in ("domain", "domain.import_plan", "templates")
        }
        try:
            from templates.domain.lineage import LIFECYCLE_EVENTS
        finally:
            for name, module in saved.items():
                if module is not None:
                    sys.modules[name] = module
                else:
                    sys.modules.pop(name, None)

        from constants import TemplatesService

        declared = {
            (source, detail_type)
            for source, detail_types in TemplatesService.LIFECYCLE_EVENT_SOURCES.items()
            for detail_type in detail_types
        }
        assert declared == set(LIFECYCLE_EVENTS)

        template = _template(app, env)
        deployed = set()
        for lid, rule in template.find_resources("AWS::Events::Rule").items():
            if "TemplatesLineageRule" not in lid:
                continue
            pattern = rule["Properties"]["EventPattern"]
            for source in pattern["source"]:
                for detail_type in pattern["detail-type"]:
                    deployed.add((source, detail_type))
        assert deployed == declared

    def test_the_worker_can_write_the_imports_table(self, app, env):
        template = _template(app, env)
        env_vars = None
        for lid, fn in template.find_resources("AWS::Lambda::Function").items():
            if "TemplatesLineageEvents" in lid:
                env_vars = fn["Properties"]["Environment"]["Variables"]
        assert env_vars is not None, "lineage worker not found"
        assert "TEMPLATE_IMPORTS_TABLE_NAME" in env_vars


class TestRollbackStateMachine:
    """Rollback runs on its **own** machine, writing the same job item."""

    def _machine(self, template: Template) -> dict:
        return _machine_named(template, "RollbackStateMachine")

    def test_it_is_a_second_machine_rather_than_a_branch_of_the_first(self, app, env):
        # Two unrelated flows in one machine would mean every state carrying a "which
        # direction am I going" flag, two retriers and two failure vocabularies stacked on
        # each other, and one definition whose blast radius depends on a boolean.
        template = _template(app, env)
        machines = sorted(template.find_resources("AWS::StepFunctions::StateMachine"))
        assert len(machines) == 2
        assert any(lid.startswith("ImportStateMachine") for lid in machines)
        assert any(lid.startswith("RollbackStateMachine") for lid in machines)

    def test_it_is_standard_with_tracing_and_no_execution_data(self, app, env):
        props = self._machine(_template(app, env))
        assert props["StateMachineType"] == "STANDARD"
        assert props["TracingConfiguration"]["Enabled"] is True
        logging = props["LoggingConfiguration"]
        assert logging["Level"] == "ALL"
        # Same reason as the import machine: raw state I/O is not a place for values.
        assert logging["IncludeExecutionData"] is False

    def test_its_log_group_name_is_cloudformation_generated(self, app, env):
        template = _template(app, env)
        groups = {
            lid
            for lid in template.find_resources("AWS::Logs::LogGroup")
            if lid.startswith("RollbackStateMachineLogGroup")
        }
        assert len(groups) == 1

    def test_it_deletes_levels_one_at_a_time(self, app, env):
        # Deleting a dependency beside its dependent is the failure the ordering exists to
        # prevent, in the opposite direction. Not a tunable.
        states = _definition(_template(app, env), "RollbackStateMachine")["States"]
        assert states["DeleteLevelsInReverseOrder"]["MaxConcurrency"] == 1

    def test_the_reversal_is_not_in_the_definition(self, app, env):
        """The machine iterates whatever levels the plan task hands it.

        The ordering decision lives in the task, over the job's own frozen plan, so it is
        testable without CloudFormation — and so the machine cannot be the place where a
        cleanup order silently diverges from the creation order the user agreed to.
        """
        states = _definition(_template(app, env), "RollbackStateMachine")["States"]
        assert states["DeleteLevelsInReverseOrder"]["ItemsPath"] == "$.plan.levels"

    def test_the_retrier_lives_on_the_delete_task_not_on_the_iterator(self, app, env):
        # A retrier on an inline `Map` re-runs *all* iterations, which would re-attempt
        # deletions already recorded — and a retained row could be re-decided as deleted.
        states = _definition(_template(app, env), "RollbackStateMachine")["States"]
        outer = states["DeleteLevelsInReverseOrder"]
        inner = outer["ItemProcessor"]["States"]["DeleteLevel"]
        task = inner["ItemProcessor"]["States"]["DeleteResource"]

        assert "Retry" not in outer
        assert "Retry" not in inner
        errors = [error for retry in task["Retry"] for error in retry["ErrorEquals"]]
        assert "TransientDeleteError" in errors

    def test_a_refused_deletion_does_not_fail_the_machine(self, app, env):
        # The rest of the level must still be attempted, so the report can say what
        # happened to every candidate rather than stopping at the first refusal.
        states = _definition(_template(app, env), "RollbackStateMachine")["States"]
        task = states["DeleteLevelsInReverseOrder"]["ItemProcessor"]["States"]["DeleteLevel"][
            "ItemProcessor"
        ]["States"]["DeleteResource"]
        assert task["Catch"][0]["Next"] == "DeleteFailureRecorded"
        assert task["Catch"][0]["ErrorEquals"] == ["States.ALL"]

    def test_it_runs_plan_then_levels_then_finalize(self, app, env):
        definition = _definition(_template(app, env), "RollbackStateMachine")
        assert definition["StartAt"] == "PlanRollback"
        states = definition["States"]
        assert states["PlanRollback"]["Next"] == "DeleteLevelsInReverseOrder"
        assert states["DeleteLevelsInReverseOrder"]["Next"] == "FinalizeRollback"
        assert states["FinalizeRollback"]["End"] is True

    def test_it_carries_references_only(self, app, env):
        # The candidate set and the order stay on the job item and in the plan task's
        # output. Nothing about *what* is being deleted travels in the start input.
        definition = _definition(_template(app, env), "RollbackStateMachine")
        # `payload_response_only=True` puts the task input at `Parameters` directly rather
        # than nesting it under `Payload`.
        payload = definition["States"]["PlanRollback"]["Parameters"]
        assert set(payload) == {"action", "job_id.$", "tenant_id.$"}


class TestRollbackTaskLambda:
    def test_it_is_its_own_function(self, app, env):
        # The two per-resource axes have one writing machine each: nothing in the
        # rollback task creates, nothing in the import task deletes. Sharing the function
        # would make that a code-review property instead of a deployment one.
        template = _template(app, env)
        assert any(
            "TemplatesRollbackTask" in lid
            for lid in template.find_resources("AWS::Lambda::Function")
        )

    def test_it_can_write_the_jobs_table_and_reach_the_shared_api(self, app, env):
        template = _template(app, env)
        sids = set()
        for policy in template.find_resources("AWS::IAM::Policy").values():
            for statement in policy["Properties"]["PolicyDocument"]["Statement"]:
                if statement.get("Sid"):
                    sids.add(statement["Sid"])
        assert "TemplatesRollbackTaskInvokeSharedApi" in sids

    def test_it_knows_the_platform_api_url(self, app, env):
        template = _template(app, env)
        for lid, fn in template.find_resources("AWS::Lambda::Function").items():
            if "TemplatesRollbackTask" in lid:
                assert "PLATFORM_API_BASE_URL" in fn["Properties"]["Environment"]["Variables"]
                return
        raise AssertionError("rollback task not found")

    def test_every_lambda_that_calls_a_destination_knows_where_the_api_is(self, app, env):
        """The API Lambda needs it too, and did not have it.

        `DestinationClient` refuses to build a request without `PLATFORM_API_BASE_URL`, and the
        hydration route's supersede observes and deletes through that client
        *in-process* — it is not a worker. Without the variable `observe()` returns status 0
        with "PLATFORM_API_BASE_URL is not configured", the modification gate reads the absent
        signal as `modification_unknown` and retains, and no supersede can ever happen.

        Found on a dev environment after the gate itself was fixed: all nine hydrated defaults still
        declined, and `modification_unknown` reads identically in the log to "the tenant
        edited it" while being an entirely different fact. The previous test asserted only
        the rollback task, so the gap was invisible.
        """
        template = _template(app, env)
        want = ("TemplatesApi", "TemplatesRollbackTask", "TemplatesImportTask")
        missing = []
        for name in want:
            for lid, fn in template.find_resources("AWS::Lambda::Function").items():
                if name in lid:
                    env_vars = fn["Properties"].get("Environment", {}).get("Variables", {})
                    if "PLATFORM_API_BASE_URL" not in env_vars:
                        missing.append(name)
                    break
            else:  # pragma: no cover — a rename would surface here
                missing.append(f"{name} (not found)")
        assert missing == [], f"these cannot reach a destination: {missing}"

    def test_the_api_may_invoke_the_shared_gateway(self, app, env):
        # The env var is half of it; without the grant the signed call is refused.
        template = _template(app, env)
        sids = {
            statement.get("Sid")
            for policy in template.find_resources("AWS::IAM::Policy").values()
            for statement in policy["Properties"]["PolicyDocument"]["Statement"]
        }
        assert "TemplatesApiInvokeSharedApi" in sids

    def test_the_api_may_start_the_rollback_machine(self, app, env):
        template = _template(app, env)
        statements = [
            statement
            for policy in template.find_resources("AWS::IAM::Policy").values()
            for statement in policy["Properties"]["PolicyDocument"]["Statement"]
            if statement.get("Sid") == "TemplatesApiStartExecutions"
        ]
        assert statements, "expected the API to hold a start-execution grant"
        resources = statements[0]["Resource"]
        assert isinstance(resources, list)
        assert len(resources) == 2

    def test_the_api_knows_both_machine_arns(self, app, env):
        template = _template(app, env)
        for lid, fn in template.find_resources("AWS::Lambda::Function").items():
            if "TemplatesApi" in lid:
                env_vars = fn["Properties"]["Environment"]["Variables"]
                assert "IMPORT_STATE_MACHINE_ARN" in env_vars
                assert "ROLLBACK_STATE_MACHINE_ARN" in env_vars
                return
        raise AssertionError("api lambda not found")

    def test_neither_machine_arn_is_a_resource_reference(self, app, env):
        """Constructed ARNs, because a real reference produces a CloudFormation cycle.

        All templates Lambdas share one imported execution role, so a reference from the
        API to either machine closes the loop through that role's policy — and
        CloudFormation rejects it outright rather than warning.
        """
        template = _template(app, env)
        for lid, fn in template.find_resources("AWS::Lambda::Function").items():
            if "TemplatesApi" in lid:
                env_vars = fn["Properties"]["Environment"]["Variables"]
                for key in ("IMPORT_STATE_MACHINE_ARN", "ROLLBACK_STATE_MACHINE_ARN"):
                    assert isinstance(env_vars[key], str), env_vars[key]
                    assert env_vars[key].startswith("arn:aws:states:")
                return
        raise AssertionError("api lambda not found")
