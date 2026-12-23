"""CDK assertion tests for EntityServiceStack.

Validates that the Entity Service stack correctly wires Neptune graph
read access and the Bedrock embedding model into the Entities API Lambda.

Tests verify task 8.3 wiring:
- The Entities API Lambda is created with the resource path "entities"
- The Lambda runs in the VPC (subnets + security group attached)
- NEPTUNE_ENDPOINT and NEPTUNE_PORT env vars are set from SSM-resolved values:
  the read endpoint for the API, the writer endpoint for the lineage projector
- The Lambda execution role has bedrock:InvokeModel permission scoped to
  the amazon.titan-embed-text-v2:0 foundation model
- An API Gateway deployment trigger custom resource is created


"""

import json
from fnmatch import fnmatch
from pathlib import Path

import pytest
from aws_cdk import App, Environment
from aws_cdk.assertions import Match, Template

from constants import OpenSearch as OsConst
from constants import PlatformObservability
from stacks.entity_service_stack import EntityServiceStack, EntityServiceStackProps
from tests._consumer_routes import consumer_template


def _actions(statement: dict) -> list[str]:
    """A policy statement's actions, always as a list (CDK emits either shape)."""
    actions = statement.get("Action", [])
    return [actions] if isinstance(actions, str) else list(actions)


def _resources(statement: dict) -> list[str]:
    """A statement's resources, always as a list of strings.

    CDK emits a bare string, a list, or a token dict depending on how the ARN was
    built; ``str()`` keeps the token comparable for the substring assertions here,
    which is all these pins need.
    """
    resources = statement.get("Resource", [])
    if isinstance(resources, (str, dict)):
        resources = [resources]
    return [str(r) for r in resources]


def _create_stack(
    environment: str = "dev",
    resource_prefix: str = "mlake",
) -> Template:
    app = App()
    env = Environment(account="123456789012", region="us-east-1")
    """Create an EntityServiceStack for testing.

    The stack uses SSM deploy-time resolution (value_for_string_parameter)
    for all cross-stack lookups, which resolves to CDK tokens at synth time.
    No prerequisite stacks or actual SSM values are needed.
    """
    stack = EntityServiceStack(
        app,
        f"Entity-{environment}",
        props=EntityServiceStackProps(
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
# Lambda Function Tests
# ---------------------------------------------------------------------------


class TestEntitiesApiLambda:
    """Validates the Entities API Lambda is created with the correct config."""

    #: CDK's singleton handler for `AwsCustomResource`, whose logical id is a hash of the
    #: construct's own source and carries none of the words below. It is a Node function
    #: the framework provides and we neither write nor package, so the Python-runtime
    #: invariant does not apply to it — and it appears in this stack because the drift
    #: sweep is invoked once at deploy.
    _CDK_SDK_CALL_HANDLER_PREFIX = "AWS679f53fac002430cb0da5b7982bd2287"

    def _get_app_lambdas(self, template: Template) -> dict[str, dict]:
        """Return application Lambda logical IDs (exclude CDK internals)."""
        resources = template.find_resources("AWS::Lambda::Function")
        return {
            lid: res
            for lid, res in resources.items()
            if "Custom" not in lid
            and "LogRetention" not in lid
            and "Provider" not in lid
            and "DeployFn" not in lid
            and not lid.startswith(self._CDK_SDK_CALL_HANDLER_PREFIX)
        }

    def test_exactly_two_api_lambdas_created(self, template: Template) -> None:
        """Stack creates exactly two API Lambdas — the Entities API and the
        Entity Views API (one Lambda per root resource).
        Worker Lambdas (index/project/lineage) are counted separately.

        Repairs the quarantined ``test_exactly_one_app_lambda_created`` (it
        predated the worker functions and asserted a total of 1).
        """
        app_lambdas = self._get_app_lambdas(template)
        api_lambdas = [lid for lid, res in app_lambdas.items() if "ApiFn" in lid]
        assert sorted(api_lambdas) == sorted(
            lid for lid in app_lambdas if "EntitiesApiFn" in lid or "EntityViewsApiFn" in lid
        )
        assert len(api_lambdas) == 2, (
            f"Expected exactly 2 API Lambdas (Entities API + Entity Views API), found "
            f"{len(api_lambdas)}: {api_lambdas}"
        )

    @staticmethod
    def _ssm_parameter_for(template: Template, env_value: dict) -> str:
        """The SSM path an env var resolves from (``value_for_string_parameter``)."""
        ref = env_value["Ref"]
        parameters = template.to_json()["Parameters"]
        return parameters[ref]["Default"]

    def test_api_reads_from_the_read_endpoint(self, template: Template) -> None:
        """The API only reads, so NEPTUNE_ENDPOINT is the read endpoint parameter."""
        env = _api_env(template)
        assert self._ssm_parameter_for(template, env["NEPTUNE_ENDPOINT"]) == (
            "/mlake/dev/neptune/read-endpoint"
        )
        assert self._ssm_parameter_for(template, env["NEPTUNE_PORT"]) == "/mlake/dev/neptune/port"

    def test_lineage_projector_writes_through_the_writer_endpoint(self, template: Template) -> None:
        functions = template.find_resources("AWS::Lambda::Function")
        (projector,) = [res for lid, res in functions.items() if "LineageProjectorFn" in lid]
        env = projector["Properties"]["Environment"]["Variables"]
        assert self._ssm_parameter_for(template, env["NEPTUNE_ENDPOINT"]) == (
            "/mlake/dev/neptune/writer-endpoint"
        )

    def test_no_neptune_analytics_variables_remain(self, template: Template) -> None:
        for lid, res in template.find_resources("AWS::Lambda::Function").items():
            variables = res.get("Properties", {}).get("Environment", {}).get("Variables", {})
            stale = [k for k in variables if k.startswith("NEPTUNE_ANALYTICS")]
            assert not stale, f"{lid} still sets {stale}"

    def test_lambda_runs_in_vpc(self, template: Template) -> None:
        """Lambda has VpcConfig so it can reach the Neptune cluster inside the VPC."""
        template.has_resource_properties(
            "AWS::Lambda::Function",
            {
                "VpcConfig": Match.object_like(
                    {
                        "SecurityGroupIds": Match.any_value(),
                        "SubnetIds": Match.any_value(),
                    }
                ),
            },
        )

    def test_lambdas_use_python_runtime(self, template: Template) -> None:
        """Every application Lambda (APIs + workers) uses a Python 3.13 runtime.

        Repairs the quarantined ``test_lambda_uses_python_runtime`` (it assumed
        a single app Lambda).
        """
        app_lambdas = self._get_app_lambdas(template)
        assert len(app_lambdas) >= 2
        for logical_id, resource in app_lambdas.items():
            runtime = resource["Properties"]["Runtime"]
            assert runtime == "python3.13", (
                f"{logical_id}: expected python3.13 runtime, got {runtime}"
            )


# ---------------------------------------------------------------------------
# IAM Permission Tests
# ---------------------------------------------------------------------------


class TestIAMPermissions:
    """Validates IAM permissions for Bedrock and Neptune access."""

    def test_index_worker_may_allocate_the_search_sequence(self, template: Template) -> None:
        """The entity indexer's writes: UpdateItem on the SEQ row (next_doc_seq) and DeleteItem
        of it (discard_doc_seq).

        Without UpdateItem every entity event would fail with AccessDenied in a deployed
        stack; without DeleteItem the late row of an erased entity is re-created on every
        redelivery.
        """
        statements = [
            stmt
            for res in template.find_resources("AWS::IAM::Policy").values()
            for stmt in res["Properties"]["PolicyDocument"]["Statement"]
            if stmt.get("Effect") == "Allow"
            and sorted(_actions(stmt)) == ["dynamodb:DeleteItem", "dynamodb:UpdateItem"]
        ]
        assert statements, "Expected a statement granting the indexer UpdateItem and DeleteItem"
        assert all(stmt.get("Resource") != "*" for stmt in statements)

    def test_bedrock_invoke_model_permission_attached(self, template: Template) -> None:
        """Lambda execution role has bedrock:InvokeModel scoped to titan-embed-text-v2:0."""
        # The resource ARN includes a CDK token for the region, so we use
        # Match.any_value() for the resource and assert on the action.
        template.has_resource_properties(
            "AWS::IAM::Policy",
            {
                "PolicyDocument": {
                    "Statement": Match.array_with(
                        [
                            Match.object_like(
                                {
                                    "Action": "bedrock:InvokeModel",
                                    "Effect": "Allow",
                                    "Resource": Match.any_value(),
                                }
                            )
                        ]
                    )
                }
            },
        )

    def test_bedrock_resource_targets_titan_embed_text_v2(self, template: Template) -> None:
        """Bedrock InvokeModel resource targets the titan-embed-text-v2:0 model."""
        policies = template.find_resources("AWS::IAM::Policy")
        found_titan_embed = False
        for _pid, pres in policies.items():
            statements = pres.get("Properties", {}).get("PolicyDocument", {}).get("Statement", [])
            for stmt in statements:
                if stmt.get("Action") != "bedrock:InvokeModel":
                    continue
                resource = stmt.get("Resource")
                # Resource is a Fn::Join of [..., region, ..., 'amazon.titan-embed-text-v2:0']
                resource_str = str(resource)
                if "amazon.titan-embed-text-v2:0" in resource_str:
                    found_titan_embed = True
                    break
            if found_titan_embed:
                break
        assert found_titan_embed, (
            "Expected bedrock:InvokeModel statement scoped to "
            "amazon.titan-embed-text-v2:0 foundation model"
        )

    def test_static_map_render_permission_attached(self, template: Template) -> None:
        """The /entities/maps/static route calls the standalone geo-maps API with
        the Lambda's own role — geo-maps:GetStaticMap on the region's one
        provider ARN (there is no narrower resource; no Map resource exists)."""
        template.has_resource_properties(
            "AWS::IAM::Policy",
            {
                "PolicyDocument": {
                    "Statement": Match.array_with(
                        [
                            Match.object_like(
                                {
                                    "Sid": "EntitiesRenderStaticMap",
                                    "Action": "geo-maps:GetStaticMap",
                                    "Effect": "Allow",
                                    "Resource": Match.any_value(),
                                }
                            )
                        ]
                    )
                }
            },
        )

    def test_location_lookup_permission_is_exactly_the_five_places_calls(
        self, template: Template
    ) -> None:
        """
        this role. The grant is the five operations the gateway calls — no
        wildcard, no SearchText — on the region's one provider ARN. Autocomplete
        is the unbiased typeahead (Suggest requires a bias, found live)."""
        template.has_resource_properties(
            "AWS::IAM::Policy",
            {
                "PolicyDocument": {
                    "Statement": Match.array_with(
                        [
                            Match.object_like(
                                {
                                    "Sid": "EntitiesLocationLookup",
                                    "Action": [
                                        "geo-places:Suggest",
                                        "geo-places:Autocomplete",
                                        "geo-places:GetPlace",
                                        "geo-places:Geocode",
                                        "geo-places:ReverseGeocode",
                                    ],
                                    "Effect": "Allow",
                                    "Resource": Match.any_value(),
                                }
                            )
                        ]
                    )
                }
            },
        )


# ---------------------------------------------------------------------------
# API Gateway Tests
# ---------------------------------------------------------------------------


class TestApiGateway:
    """Validates API Gateway deployment trigger."""

    def test_api_deployment_custom_resource_exists(self, template: Template) -> None:
        """Stack creates an API Gateway deployment custom resource for stage v1."""
        template.has_resource_properties(
            "AWS::CloudFormation::CustomResource",
            Match.object_like(
                {
                    "RestApiId": Match.any_value(),
                    "StageName": "v1",
                }
            ),
        )


# ---------------------------------------------------------------------------
# Lineage Projector Tests
# ---------------------------------------------------------------------------


class TestLineageProjector:
    """Validates the lineage projector worker wiring."""

    def test_lineage_projector_queue_and_dlq_created(self, template: Template) -> None:
        """Projector queue exists with a DLQ redrive policy (max 3 receives)."""
        queues = template.find_resources("AWS::SQS::Queue")
        redrive_queues = [
            q
            for q in queues.values()
            if q.get("Properties", {}).get("RedrivePolicy", {}).get("maxReceiveCount") == 3
        ]
        # index-entities, project-schema-types, and lineage-projector queues
        assert len(redrive_queues) >= 3

    def test_node_run_rule_targets_projector_queue(self, template: Template) -> None:
        """An EventBridge rule routes NodeRunStarted/Completed to the projector."""
        template.has_resource_properties(
            "AWS::Events::Rule",
            Match.object_like(
                {
                    "EventPattern": {
                        "source": ["media-lake.pipelines"],
                        "detail-type": ["NodeRunStarted", "NodeRunCompleted"],
                    }
                }
            ),
        )

    def test_scope_owner_rule_targets_projector_queue(self, template: Template) -> None:
        """An EventBridge rule routes scope-owner metadata + representation events."""
        template.has_resource_properties(
            "AWS::Events::Rule",
            Match.object_like(
                {
                    "EventPattern": {
                        "source": [
                            "media-lake.assets",
                            "media-lake.entities",
                            "media-lake.collections",
                        ],
                        "detail-type": [
                            "AssetMetadataUpdated",
                            "EntityMetadataUpdated",
                            "MetadataAliasUpdated",
                            "RepresentationRegistered",
                            "EmbeddingSetReady",
                            "EntityCreated",
                        ],
                    }
                }
            ),
        )

    def test_projector_dlq_depth_alarm_in_watched_set(self, template: Template) -> None:
        """DLQ-depth alarm exists (watched set).

        Now owned by ManagedQueue, so the alarm is named after the queue rather than
        carrying a hand-written "Lineage projector DLQ" description — and it fires
        above zero rather than above one, which the projector-specific alarm it
        replaced did not.
        """
        alarms = template.find_resources("AWS::CloudWatch::Alarm")
        dlq_alarms = [
            a
            for a in alarms.values()
            if a.get("Properties", {})
            .get("AlarmName", "")
            .endswith("entities-lineage-projector-dlq-depth")
        ]
        assert len(dlq_alarms) == 1
        props = dlq_alarms[0]["Properties"]
        assert props["MetricName"] == "ApproximateAgeOfOldestMessage"
        assert (
            props["Threshold"]
            == PlatformObservability.ESCALATOR_DLQ_VISIBILITY_TIMEOUT_SECONDS
            + PlatformObservability.DLQ_STUCK_GRACE_SECONDS
        )
        assert props["ComparisonOperator"] == "GreaterThanThreshold"

    def test_projector_lag_alarm_in_watched_set(self, template: Template) -> None:
        """Projector-lag alarm (oldest message age) exists (watched set)."""
        alarms = template.find_resources("AWS::CloudWatch::Alarm")
        lag_alarms = [
            a
            for a in alarms.values()
            if "Lineage projector lag" in a.get("Properties", {}).get("AlarmDescription", "")
        ]
        assert len(lag_alarms) == 1
        assert lag_alarms[0]["Properties"]["MetricName"] == "ApproximateAgeOfOldestMessage"


# ---------------------------------------------------------------------------
# Identity feature flags
# ---------------------------------------------------------------------------


def _stack_with_faces(**overrides) -> Template:
    """Synthesize with an explicit faces block.

    Overrides are applied over the WITHHELD posture, not over the model defaults.
    The defaults are permissive now (the feature is opt-out), so building on them
    would mean a test asking for "enrollment off" silently also got
    `unattended_identities: true` — which the validator refuses, because unattended
    naming needs enrollment. Starting from withheld keeps each test's flags meaning
    exactly what they say, which is what they meant when the defaults were
    restrictive.
    """
    from config.models.merged_models import FacesConfig, OnnxConfig, ShotsConfig

    withheld = FacesConfig.withheld().model_dump()
    app = App()
    stack = EntityServiceStack(
        app,
        "Entity-flags",
        props=EntityServiceStackProps(
            environment="dev",
            resource_prefix="mlake",
            event_bus_name="mlake-dev-events",
            faces=FacesConfig(**{**withheld, **overrides}),
            shots=ShotsConfig(),
            onnx=OnnxConfig(),
        ),
        env=Environment(account="123456789012", region="us-east-1"),
    )
    return consumer_template(Template.from_stack(stack))


def _api_env(template: Template) -> dict:
    """The Entities API Lambda's environment variables."""
    functions = template.find_resources(
        "AWS::Lambda::Function",
        {
            "Properties": {
                "Environment": {"Variables": {"ENTITIES_DATA_TABLE_NAME": Match.any_value()}}
            }
        },
    )
    for fn in functions.values():
        variables = fn["Properties"]["Environment"]["Variables"]
        if "NEPTUNE_ENDPOINT" in variables:
            return variables
    raise AssertionError("Entities API Lambda not found")


class TestIdentityFeatureFlagEnvVars:
    """The API enforces two flags on the REQUEST path, so it needs them as env
    vars rather than only as SSM parameters — an env var is read with no IAM call
    and no failure mode, which is the right shape for a per-request check."""

    def test_every_faces_flag_reaches_the_api_lambda(self, template):
        from shared_utilities.identity_features import (
            ENV_FACES_AUTO_ACCEPT_MATCHES,
            ENV_FACES_CELEBRITY_NAMING_ENABLED,
            ENV_FACES_ENABLED,
            ENV_FACES_ENROLLMENT_ENABLED,
            ENV_FACES_SUGGESTION_ENABLED,
            ENV_FACES_UNATTENDED_IDENTITIES,
        )

        variables = _api_env(template)
        for name in (
            ENV_FACES_ENABLED,
            ENV_FACES_SUGGESTION_ENABLED,
            ENV_FACES_AUTO_ACCEPT_MATCHES,
            ENV_FACES_ENROLLMENT_ENABLED,
            ENV_FACES_UNATTENDED_IDENTITIES,
            ENV_FACES_CELEBRITY_NAMING_ENABLED,
        ):
            assert name in variables, name

    def test_flags_are_written_as_lowercase_literals(self, template):
        """Never ``str(bool)``.

        ``"True"`` would make every consumer doing ``== "true"`` read an ENABLED
        flag as disabled — a failure that turns a feature off silently and looks
        like a config problem rather than a wiring bug.
        """
        variables = _api_env(template)
        for name, value in variables.items():
            if name.startswith(("FACES_", "SHOTS_", "ONNX_")):
                assert value in ("true", "false"), f"{name}={value!r}"

    def test_omitted_props_reach_the_lambda_as_off(self, template):
        """The OMITTED-props path, which is not the default posture any more.

        The base fixture builds the stack with no faces prop at all. That is a wiring
        bug rather than a configuration, so it resolves through
        `FacesConfig.withheld()` and the gates read false — even though a deployment
        whose config says nothing now gets them true. Those are different questions
        and this is the one where withholding is right.
        """
        variables = _api_env(template)
        assert variables["FACES_SUGGESTION_ENABLED"] == "false"
        assert variables["FACES_ENROLLMENT_ENABLED"] == "false"
        assert variables["FACES_UNATTENDED_IDENTITIES"] == "false"
        assert variables["FACES_ENABLED"] == "true"

    def test_an_unattended_deployment_reaches_the_lambda_as_on(self):
        variables = _api_env(
            _stack_with_faces(
                suggestion_enabled=True,
                enrollment_enabled=True,
                unattended_identities=True,
            )
        )
        assert variables["FACES_UNATTENDED_IDENTITIES"] == "true"
        assert variables["FACES_ENROLLMENT_ENABLED"] == "true"

    def test_omitted_props_fall_to_the_RESTRICTIVE_posture(self, template):
        """A missed wiring must withhold capability, not grant it.

        This is the assertion that caught the face feature becoming opt-out: the call
        site was `props.faces or FacesConfig()`, so reversing the model default also
        reversed what a forgotten prop does. It now resolves through
        `FacesConfig.withheld()`, which exists so those two cannot share a definition
        again.
        """
        variables = _api_env(template)
        assert variables["FACES_ENROLLMENT_ENABLED"] == "false"
        assert variables["FACES_UNATTENDED_IDENTITIES"] == "false"


def _sweeper_env(template: Template) -> dict:
    """The Identity Retention Sweeper Lambda's environment variables."""
    functions = template.find_resources(
        "AWS::Lambda::Function",
        {"Properties": {"Handler": "sweeper.handler"}},
    )
    assert functions, "Identity Retention Sweeper Lambda not found"
    return next(iter(functions.values()))["Properties"]["Environment"]["Variables"]


class TestRunArtifactRetention:
    """The artifact prefix holds face crops, so its retention window is a
    reviewed configuration value, not the sweeper's compiled-in fallback."""

    def test_the_ttl_reaches_the_sweeper(self, template):
        assert _sweeper_env(template)["RUN_ARTIFACT_TTL_DAYS"] == "30"

    def test_a_configured_ttl_overrides_the_default(self):
        assert (
            _sweeper_env(_stack_with_faces(run_artifact_ttl_days=7))["RUN_ARTIFACT_TTL_DAYS"] == "7"
        )

    def test_the_sweeper_knows_which_bucket_holds_the_artifacts(self, template):
        """Without the bucket the sweeper has nothing to enumerate, and the
        expiry silently never happens."""
        assert "RUNTIME_DATA_BUCKET" in _sweeper_env(template)


class TestSweeperOrphanReconciliation:
    """Pass 4 deletes tenant-collection vectors that no face row owns — invisible to
    erasure otherwise. It may list and delete faces on the TENANT pattern, nothing more."""

    def test_the_sweeper_may_list_and_delete_tenant_faces_only(self, template):
        statement = _statement(template, "SweeperReconcileTenantFaces")
        assert statement is not None
        assert set(_actions(statement)) == {"rekognition:ListFaces", "rekognition:DeleteFaces"}
        resources = _resources(statement)
        assert len(resources) == 1
        assert "collection/mlake-dev-t-*" in resources[0]

    def test_the_sweeper_still_cannot_store_a_vector(self, template):
        """Reconciling is deleting what nothing owns; storing stays the attach route's."""
        for statement in _policy_statements(template):
            if str(statement.get("Sid", "")).startswith("Sweeper"):
                assert "rekognition:IndexFaces" not in _actions(statement)


class TestIdentityFeatureFlagSSM:
    """Published rather than passed: the consumers are the pipeline provisioner and
    the face node Lambdas, and the node Lambdas do not exist at synth — they are
    created at runtime when a pipeline deploys, so there is no prop to give them."""

    def test_every_flag_is_published(self, template):
        from constants import IdentityFeatures

        paths = {
            param["Properties"]["Name"]
            for param in template.find_resources("AWS::SSM::Parameter").values()
        }
        expected = {
            IdentityFeatures.SSMPaths.faces_enabled("mlake", "dev"),
            IdentityFeatures.SSMPaths.faces_suggestion_enabled("mlake", "dev"),
            IdentityFeatures.SSMPaths.faces_auto_accept_matches("mlake", "dev"),
            IdentityFeatures.SSMPaths.faces_enrollment_enabled("mlake", "dev"),
            IdentityFeatures.SSMPaths.faces_unattended_identities("mlake", "dev"),
            IdentityFeatures.SSMPaths.faces_celebrity_naming_enabled("mlake", "dev"),
            IdentityFeatures.SSMPaths.shots_enabled("mlake", "dev"),
            IdentityFeatures.SSMPaths.onnx_enabled("mlake", "dev"),
        }
        assert expected <= paths

    def test_no_onnx_model_list_is_published(self, template):
        """ONNX models are runtime models installed through the API, so the
        stack publishes only the flag, never a model list."""
        names = [
            p["Properties"]["Name"] for p in template.find_resources("AWS::SSM::Parameter").values()
        ]
        assert not [n for n in names if isinstance(n, str) and n.endswith("/onnx/models")]

    def test_published_values_are_the_same_literals_as_the_env_vars(self, template):
        from constants import IdentityFeatures

        params = template.find_resources(
            "AWS::SSM::Parameter",
            {
                "Properties": {
                    "Name": IdentityFeatures.SSMPaths.faces_unattended_identities("mlake", "dev")
                }
            },
        )
        value = next(iter(params.values()))["Properties"]["Value"]
        assert value == _api_env(template)["FACES_UNATTENDED_IDENTITIES"]


class TestFlagNameParity:
    """The synth-side writer (``constants.IdentityFeatures``) and the runtime-side
    reader (``shared_utilities.identity_features``) are two files that must agree on
    every env-var name. A drift means a Lambda reads a variable nothing sets, which
    reads as "flag off" — silent, and in the safe direction, which is exactly why it
    would go unnoticed."""

    def test_the_two_modules_declare_the_same_env_var_names(self):
        from shared_utilities.identity_features import IDENTITY_FEATURE_ENV_VARS

        from constants import IdentityFeatures

        synth_side = {
            value
            for name, value in vars(IdentityFeatures).items()
            if name.startswith("ENV_") and isinstance(value, str)
        }
        assert synth_side == set(IDENTITY_FEATURE_ENV_VARS)

    def test_the_two_modules_agree_on_the_rekognition_action_groups(self):
        """The IAM half of the same drift, and it cost two failed live runs.

        The synth side builds the permissions BOUNDARY from `constants.IdentityFeatures`;
        the runtime side builds each pipeline's INLINE policy from
        `shared_utilities.identity_features` (via `provisioner.py`). A boundary caps an
        inline grant, so the two must list the same actions or the narrower one silently
        wins.

        `SearchFacesByImage` was added to the runtime copy first. The inline policy then
        allowed it and the boundary did not, and the run failed with
        "no permissions boundary allows the rekognition:SearchFacesByImage action" — a
        different message from the same missing action, one deploy later.

        Asserted per group rather than on the union: the union hid this, because
        `SearchFacesByImage` was already in it via the tenant read set while being absent
        from the transient set that needed it.
        """
        from shared_utilities import identity_features as runtime

        from constants import IdentityFeatures as synth

        for group in (
            "REKOGNITION_DETECTION_ACTIONS",
            "REKOGNITION_TRANSIENT_COLLECTION_ACTIONS",
            "REKOGNITION_TENANT_COLLECTION_READ_ACTIONS",
        ):
            assert set(getattr(synth, group)) == set(getattr(runtime, group)), (
                f"{group} differs between the synth-side boundary and the runtime-side "
                "inline policy; the narrower of the two silently caps the other"
            )

    def test_the_three_copies_of_the_custom_index_cap_agree(self):
        """``MAX_CUSTOM_FACE_INDEXES`` lives in three places that cannot import each
        other (synth constants, the runtime layer, the entities domain). The API
        enforces the domain's copy; the platform UI displays the layer's; a drift
        would show one number and refuse at another."""
        import importlib.util
        from pathlib import Path

        from shared_utilities import identity_features as runtime

        from constants import IdentityFeatures as synth

        domain_path = (
            Path(__file__).resolve().parents[2]
            / "backend"
            / "src"
            / "entities"
            / "domain"
            / "face_collection.py"
        )
        spec = importlib.util.spec_from_file_location("_face_collection_domain", domain_path)
        assert spec is not None and spec.loader is not None
        domain = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(domain)

        assert synth.MAX_CUSTOM_FACE_INDEXES == runtime.MAX_CUSTOM_FACE_INDEXES
        assert synth.MAX_CUSTOM_FACE_INDEXES == domain.MAX_CUSTOM_FACE_INDEXES
        assert synth.FACE_INDEX_CLAIM_LEASE_SECONDS == domain.CLAIM_LEASE_SECONDS

    def test_the_two_modules_agree_on_the_truthy_literal(self):
        from shared_utilities.identity_features import is_enabled

        from constants import IdentityFeatures

        assert is_enabled(IdentityFeatures.env_value(True)) is True
        assert is_enabled(IdentityFeatures.env_value(False)) is False


def _policy_statements(template: Template) -> list[dict]:
    """Every inline-policy statement in the stack, flattened."""
    statements: list[dict] = []
    for policy in template.find_resources("AWS::IAM::Policy").values():
        statements.extend(policy["Properties"]["PolicyDocument"]["Statement"])
    for role in template.find_resources("AWS::IAM::Role").values():
        for policy in role["Properties"].get("Policies") or []:
            statements.extend(policy["PolicyDocument"]["Statement"])
    return statements


def _statement(template: Template, sid: str) -> dict | None:
    for statement in _policy_statements(template):
        if statement.get("Sid") == sid:
            return statement
    return None


class TestTenantCollectionWriteGrant:
    """`POST /entities/{id}/faces` is the deployment's ONLY IndexFaces call site on a
    tenant collection. No pipeline role has it — the pipeline's grant covers
    detection, the transient per-run clustering collection, and tenant-collection
    *reads*, and stops there. That split is what makes "a biometric vector is stored
    only because an identity was named" a property of IAM rather than of everybody
    remembering."""

    def test_the_grant_is_withheld_when_enrollment_is_off(self, template):
        """The base fixture has no faces prop, so enrollment is off. A grant that
        cannot be exercised should not exist — the route 404s in that deployment."""
        assert _statement(template, "EntitiesIndexTenantFaces") is None

    def test_the_grant_appears_when_enrollment_is_on(self):
        enrolled = _stack_with_faces(suggestion_enabled=True, enrollment_enabled=True)
        statement = _statement(enrolled, "EntitiesIndexTenantFaces")
        assert statement is not None
        assert "rekognition:IndexFaces" in _actions(statement)

    def test_the_grant_is_scoped_to_the_tenant_collection_pattern(self):
        """The `t-` infix keeps this disjoint from `…-transient-*`: a `-` must follow
        the `t`, and `transient` continues with `r`. Without it this wildcard would
        also grant IndexFaces on every run's clustering sandbox."""
        import fnmatch

        enrolled = _stack_with_faces(suggestion_enabled=True, enrollment_enabled=True)
        statement = _statement(enrolled, "EntitiesIndexTenantFaces")
        resources = statement["Resource"]
        resources = resources if isinstance(resources, list) else [resources]
        assert len(resources) == 1
        pattern = resources[0].split("collection/")[-1]
        assert pattern == "mlake-dev-t-*"
        assert fnmatch.fnmatch("mlake-dev-t-tenant-1-a1a1a1a1", pattern)
        assert not fnmatch.fnmatch("mlake-dev-transient-nr-run-1", pattern)

    def test_the_grant_never_carries_a_delete(self):
        """Erasure runs in its own Lambda with its own role. A request-path role able
        to delete a tenant's stored vectors is a blast radius no route needs — and the
        one case the attach route must undo (a vector whose transaction failed) is
        assigned to the sweeper, not to this role."""
        enrolled = _stack_with_faces(suggestion_enabled=True, enrollment_enabled=True)
        statement = _statement(enrolled, "EntitiesIndexTenantFaces")
        actions = _actions(statement)
        assert "rekognition:DeleteFaces" not in actions
        assert "rekognition:DeleteCollection" not in actions

    def test_creation_is_granted_because_provisioning_is_an_attachment_side_effect(self):
        """The collection is created lazily on the first attachment, never by an
        operator, so its only caller is this route."""
        enrolled = _stack_with_faces(suggestion_enabled=True, enrollment_enabled=True)
        assert "rekognition:CreateCollection" in _actions(
            _statement(enrolled, "EntitiesIndexTenantFaces")
        )

    def test_the_crop_check_is_granted_alone_and_only_with_enrollment(self, template):
        """``DetectFaces`` refuses an unusable crop before ``IndexFaces`` stores its
        vector — which this role could not delete. It has no collection, so ``*`` is its
        only scope; its own statement keeps that wildcard off the collection grant, and
        nothing else (``RecognizeCelebrities``) rides along."""
        assert _statement(template, "EntitiesCheckFaceCrops") is None
        enrolled = _stack_with_faces(suggestion_enabled=True, enrollment_enabled=True)
        statement = _statement(enrolled, "EntitiesCheckFaceCrops")
        assert statement is not None
        assert set(_actions(statement)) == {"rekognition:DetectFaces"}
        assert statement["Resource"] == "*"
        # The collection grant stays collection-scoped.
        index = _statement(enrolled, "EntitiesIndexTenantFaces")
        resources = (
            index["Resource"] if isinstance(index["Resource"], list) else [index["Resource"]]
        )
        assert "*" not in resources

    def test_the_crop_read_is_scoped_to_the_tenant_subtree(self):
        """A request-path role able to read any object in the derived bucket would be a
        cross-tenant media grant, not a crop grant."""
        enrolled = _stack_with_faces(suggestion_enabled=True, enrollment_enabled=True)
        statement = _statement(enrolled, "EntitiesReadFaceCrops")
        assert statement is not None
        assert set(_actions(statement)) == {"s3:GetObject"}
        resources = statement["Resource"]
        resources = resources if isinstance(resources, list) else [resources]
        assert all("/tenants/" in str(resource) for resource in resources)

    def test_the_write_action_group_is_cdk_side_only(self):
        """Deliberately NOT mirrored into ``shared_utilities``: the runtime mirror
        exists so the pipeline provisioner can build the pipeline role's grant, and no
        pipeline role gets these actions. Mirroring them would put the tenant-write
        actions one import away from the code that writes pipeline policies."""
        from shared_utilities import identity_features as runtime

        from constants import IdentityFeatures

        assert IdentityFeatures.REKOGNITION_TENANT_COLLECTION_WRITE_ACTIONS
        assert not hasattr(runtime, "REKOGNITION_TENANT_COLLECTION_WRITE_ACTIONS")


class TestTenantCollectionReadGrant:
    """`POST /entities/identify` (person-evidence-bindings F3) reads the collection,
    and READS follow `faces.enabled` alone — wider than the write gate on purpose.
    The vectors an identification searches may well have been stored before
    enrollment was turned OFF, and reading what exists is not storage: the same
    principle that keeps `GET /entities/{id}/faces` ungated."""

    def test_the_read_grant_exists_with_enrollment_off(self, template):
        """The base fixture: faces enabled, enrollment off. Identification must
        still work there — that deployment holds exactly the historical vectors
        an operator most wants to be able to query."""
        statement = _statement(template, "EntitiesSearchTenantFaces")
        assert statement is not None
        assert "rekognition:SearchFacesByImage" in _actions(statement)

    def test_the_read_grant_never_carries_a_write(self, template):
        """A deployment that decided not to store vectors must not find that a
        read-path grant quietly re-opened storage."""
        actions = _actions(_statement(template, "EntitiesSearchTenantFaces"))
        assert "rekognition:IndexFaces" not in actions
        assert "rekognition:CreateCollection" not in actions
        assert "rekognition:DeleteFaces" not in actions

    def test_the_read_grant_is_scoped_to_the_tenant_pattern(self, template):
        import fnmatch

        statement = _statement(template, "EntitiesSearchTenantFaces")
        resources = statement["Resource"]
        resources = resources if isinstance(resources, list) else [resources]
        pattern = resources[0].split("collection/")[-1]
        assert pattern == "mlake-dev-t-*"
        assert not fnmatch.fnmatch("mlake-dev-transient-nr-run-1", pattern)

    def test_everything_is_withheld_when_faces_is_off_entirely(self):
        """No surface, no grant — the identify route 404s in that deployment."""
        disabled = _stack_with_faces(enabled=False)
        assert _statement(disabled, "EntitiesSearchTenantFaces") is None
        assert _statement(disabled, "EntitiesIndexTenantFaces") is None
        assert _statement(disabled, "EntitiesReadFaceCrops") is None

    def test_the_probe_read_follows_the_read_gate(self, template):
        """The crop/probe S3 read moved with the read grant: an identification
        needs to read its probe in an enrollment-off deployment too."""
        statement = _statement(template, "EntitiesReadFaceCrops")
        assert statement is not None
        assert set(_actions(statement)) == {"s3:GetObject"}

    def test_no_pipeline_action_group_carries_index_faces_on_a_tenant_collection(self):
        """The pipeline union is the permissions-boundary ceiling. IndexFaces appears
        in it only via the TRANSIENT group, whose resource pattern is the per-run
        sandbox — so a face pipeline can index into its own sandbox and never into a
        tenant's persistent collection."""
        from shared_utilities.identity_features import (
            REKOGNITION_TENANT_COLLECTION_READ_ACTIONS,
            REKOGNITION_TRANSIENT_COLLECTION_ACTIONS,
        )

        assert "rekognition:IndexFaces" not in REKOGNITION_TENANT_COLLECTION_READ_ACTIONS
        assert "rekognition:IndexFaces" in REKOGNITION_TRANSIENT_COLLECTION_ACTIONS


class TestFaceCropWiring:
    def test_the_api_lambda_knows_the_derived_bucket(self, template):
        """The crop the vector is indexed from must outlive the run, so it is read from
        the derived bucket. Without this the attach route refuses rather than falling
        back to the execution prefix."""
        assert "DERIVED_BUCKET" in _api_env(template)

    def test_the_api_lambda_can_derive_the_collection_id(self, template):
        """The id is DERIVED at call time from these two, never configured — which is
        what stops every tenant landing in one shared collection (the defect the
        external stack shipped)."""
        variables = _api_env(template)
        assert variables["RESOURCE_PREFIX"] == "mlake"
        assert variables["ENVIRONMENT"] == "dev"


# OpenSearch IAM coverage
# ---------------------------------------------------------------------------


class TestOpenSearchIamCoversTheIndexTheLambdaReads:
    """The es:ESHttp* grant must cover the index the API reads.

    FGAC role mapping is necessary but NOT sufficient: the identity policy has to allow
    the target index as well, or IAM denies the read before FGAC is evaluated and the
    route answers a 403 that looks like an authorization bug. Asserted as a glob match
    against real alias names, so renaming the aliases or the granted patterns cannot
    leave the pair silently inconsistent.
    """

    @staticmethod
    def _granted_index_patterns(template: Template) -> list[str]:
        """Extract the index-name globs from every es:ESHttp* statement.

        `f"{domain_arn}/entities-*"` synthesizes to an Fn::Join whose trailing
        literal is the index suffix, so the pattern is recovered from that tail
        rather than from the (tokenized) domain ARN.
        """
        patterns: list[str] = []
        for policy in template.find_resources("AWS::IAM::Policy").values():
            statements = policy.get("Properties", {}).get("PolicyDocument", {}).get("Statement", [])
            if isinstance(statements, dict):
                statements = [statements]
            for stmt in statements:
                actions = stmt.get("Action") or []
                if isinstance(actions, str):
                    actions = [actions]
                if not any(isinstance(a, str) and a.startswith("es:ESHttp") for a in actions):
                    continue
                resources = stmt.get("Resource") or []
                if isinstance(resources, (str, dict)):
                    resources = [resources]
                for res in resources:
                    if isinstance(res, dict):
                        join = res.get("Fn::Join") or ["", []]
                        literals = [p for p in join[1] if isinstance(p, str) and p.strip("/")]
                        if literals:
                            patterns.append(literals[-1].lstrip("/"))
                    elif isinstance(res, str):
                        patterns.append(res.rsplit("/", 1)[-1])
        return patterns

    def test_an_eshttp_statement_exists(self, template: Template) -> None:
        assert self._granted_index_patterns(template), (
            "no es:ESHttp* statement on the entities read role — attribute search "
            "cannot reach OpenSearch at all"
        )

    @pytest.mark.parametrize(
        "index_name",
        ["entities_tnt_0123456789abcdef_read", "entities_default_read"],
    )
    def test_the_tenant_entities_read_alias_is_covered(
        self, template: Template, index_name: str
    ) -> None:
        """Entity search, sections, counts and art all read ``entities_{t}_read``."""
        patterns = self._granted_index_patterns(template)
        assert any(fnmatch(index_name, pattern) for pattern in patterns), (
            f"{index_name!r} matches none of the granted es:ESHttp* index patterns "
            f"{sorted(set(patterns))}. IAM denies the read before FGAC is consulted."
        )

    def test_the_top_level_msearch_is_covered(self, template: Template) -> None:
        """``content_indexes.msearch`` names each index in its sub-request headers."""
        assert "_msearch" in self._granted_index_patterns(template)


# Project Read Plane worker
# ---------------------------------------------------------------------------


class TestProjectReadPlane:
    """Validates the read-plane projector wiring (queue, worker, rules, grants)."""

    def _worker_lambda(self, template: Template) -> tuple[str, dict]:
        """Return (logical_id, resource) of the ProjectReadPlaneFn Lambda."""
        resources = template.find_resources("AWS::Lambda::Function")
        matches = {
            lid: res
            for lid, res in resources.items()
            if "projectreadplanefn" in str(res.get("Properties", {}).get("FunctionName", ""))
        }
        assert len(matches) == 1, (
            f"Expected exactly one projectreadplanefn Lambda, found: {list(matches)}"
        )
        return next(iter(matches.items()))

    def test_queue_with_dlq_and_depth_alarm(self, template: Template) -> None:
        """ManagedQueue: entities-project-read-plane queue + DLQ redrive + depth alarm."""
        queues = template.find_resources("AWS::SQS::Queue")
        primary = [
            q
            for q in queues.values()
            if str(q.get("Properties", {}).get("QueueName", "")).endswith(
                "entities-project-read-plane"
            )
        ]
        assert len(primary) == 1
        assert primary[0]["Properties"]["RedrivePolicy"]["maxReceiveCount"] == 3
        assert primary[0]["Properties"]["VisibilityTimeout"] == 360

        alarms = template.find_resources("AWS::CloudWatch::Alarm")
        dlq_alarms = [
            a
            for a in alarms.values()
            if a.get("Properties", {})
            .get("AlarmName", "")
            .endswith("entities-project-read-plane-dlq-depth")
        ]
        assert len(dlq_alarms) == 1
        assert (
            dlq_alarms[0]["Properties"]["Threshold"]
            == PlatformObservability.ESCALATOR_DLQ_VISIBILITY_TIMEOUT_SECONDS
            + PlatformObservability.DLQ_STUCK_GRACE_SECONDS
        )

    def test_worker_env_vars(self, template: Template) -> None:
        """No index names (derived per tenant); the API base URL for the assets snapshot."""
        _, resource = self._worker_lambda(template)
        env = resource["Properties"]["Environment"]["Variables"]
        for gone in ("RELATIONSHIPS_INDEX_NAME", "ASSET_LINKS_INDEX_NAME", "ASSETS_INDEX_NAME"):
            assert gone not in env
        assert "ENTITIES_DATA_TABLE_NAME" in env and "ENTITIES_CONTROL_TABLE_NAME" in env
        assert "OPENSEARCH_ENDPOINT" in env
        assert "OPENSEARCH_REGION" in env
        assert "PLATFORM_API_BASE_URL" in env

    def test_entities_family_rule(self, template: Template) -> None:
        """One rule per source family (AND semantics): the entities-family rule."""
        template.has_resource_properties(
            "AWS::Events::Rule",
            Match.object_like(
                {
                    "EventPattern": {
                        "source": ["media-lake.entities"],
                        "detail-type": [
                            "RelationshipCreated",
                            "AssetRelationshipCreated",
                            "RelationshipUpdated",
                            "RelationshipDeleted",
                            "EntityUpdated",
                            "EntityDeleted",
                            "EntityMerged",
                            # Lifecycle: trash / restore / purge start.
                            "EntityTrashed",
                            "EntityRestored",
                            "EntityPurging",
                            "EntityMetadataUpdated",
                            "MetadataAliasUpdated",
                        ],
                    }
                }
            ),
        )

    def test_schema_publish_rule(self, template: Template) -> None:
        """The publish rule (re-display + predicate-set refresh).

        `BlockVersionPublished` is the publish. A rule that named another detail-type matched
        nothing and the read plane never re-resolved a type's presentation bindings. The
        order is the order the pattern declares them in.

        `BlockPresentationUpdated` is the third subscription: a mutable
        presentation PATCH can move the display-role bindings without a
        publish, and the worker diffs the event's own before/after to decide
        whether a sweep is needed.

        `BlockSettingsUpdated` is the fourth: an index flag turned on in place can add a
        filterable asset field, so the worker re-reads the asset predicate set.
        """
        template.has_resource_properties(
            "AWS::Events::Rule",
            Match.object_like(
                {
                    "EventPattern": {
                        "source": ["media-lake.schema"],
                        "detail-type": [
                            "BlockVersionPublished",
                            "BlockPresentationUpdated",
                            "BlockSettingsUpdated",
                        ],
                    }
                }
            ),
        )

    def test_content_index_reconciled_rule(self, template: Template) -> None:
        """A tenant catches up after a SYSTEM publish through its own reconcile run.

        The schema rule's publish names the reserved partition and is skipped by the worker,
        so without this rule a tenant's asset predicates and display values stay stale.
        """
        template.has_resource_properties(
            "AWS::Events::Rule",
            Match.object_like(
                {
                    "EventPattern": {
                        "source": ["media-lake.indexes"],
                        "detail-type": ["ContentIndexReconciled"],
                    }
                }
            ),
        )

    def test_assets_family_rule(self, template: Template) -> None:
        """The asset detail-types the assets domain actually emits today.

        RepresentationRegistered is the thumbnail/proxy-appeared signal: an
        asset linked before its pipeline ran refreshes its
        ``asset_display.thumbnail`` snapshot when the representation lands.
        """
        template.has_resource_properties(
            "AWS::Events::Rule",
            Match.object_like(
                {
                    "EventPattern": {
                        "source": ["media-lake.assets"],
                        "detail-type": [
                            "AssetMetadataUpdated",
                            "AssetReclassified",
                            "AssetMovedToTrash",
                            "AssetRestoredFromTrash",
                            "AssetPermanentlyDeleted",
                            "RepresentationRegistered",
                        ],
                    }
                }
            ),
        )

    def test_no_grant_reaches_the_tenant_assets_index(self, template: Template) -> None:
        """The asset snapshot comes from the assets API; this stack reads no assets index."""
        for pres in template.find_resources("AWS::IAM::Policy").values():
            for stmt in pres.get("Properties", {}).get("PolicyDocument", {}).get("Statement", []):
                actions = stmt.get("Action", [])
                actions = [actions] if isinstance(actions, str) else actions
                if any(str(a).startswith("es:") for a in actions):
                    resources = str(stmt.get("Resource"))
                    assert "assets_" not in resources and "segments_" not in resources

    def test_capabilities_execute_api_grant(self, template: Template) -> None:
        """The cold-path capabilities read is IAM-SigV4 through the shared gateway."""
        policies = template.find_resources("AWS::IAM::Policy")
        found = False
        for pres in policies.values():
            for stmt in pres.get("Properties", {}).get("PolicyDocument", {}).get("Statement", []):
                actions = stmt.get("Action", [])
                if isinstance(actions, str):
                    actions = [actions]
                if "execute-api:Invoke" not in actions:
                    continue
                if "GET/v1/schemas/capabilities" in str(stmt.get("Resource")):
                    found = True
                    break
            if found:
                break
        assert found, (
            "Expected an execute-api:Invoke statement scoped to "
            "GET/v1/schemas/capabilities (predicate-set cold-path read)"
        )


# ---------------------------------------------------------------------------
# Entity Views (entity-views table + /entity-views API Lambda)
# ---------------------------------------------------------------------------


class TestEntityViews:
    """Validates the entity-views table and the Entity Views API wiring."""

    def _views_lambda(self, template: Template) -> tuple[str, dict]:
        """Return (logical_id, resource) of the Entity Views API Lambda."""
        resources = template.find_resources("AWS::Lambda::Function")
        matches = {
            lid: res
            for lid, res in resources.items()
            if "entity-views-api" in str(res.get("Properties", {}).get("FunctionName", ""))
        }
        assert len(matches) == 1, (
            f"Expected exactly one entity-views-api Lambda, found: {list(matches)}"
        )
        return next(iter(matches.items()))

    def test_entity_views_table_created_with_name_pattern(self, template: Template) -> None:
        """The entity-views table exists as {prefix}-{env}-entity-views (PK/SK strings)."""
        tables = template.find_resources("AWS::DynamoDB::GlobalTable")
        views_tables = {
            lid: res
            for lid, res in tables.items()
            if str(res.get("Properties", {}).get("TableName", "")).endswith("-entity-views")
        }
        assert len(views_tables) == 1, (
            f"Expected exactly one *-entity-views table, found: {list(tables)}"
        )
        props = next(iter(views_tables.values()))["Properties"]
        assert props["KeySchema"] == [
            {"AttributeName": "PK", "KeyType": "HASH"},
            {"AttributeName": "SK", "KeyType": "RANGE"},
        ]
        attr_types = {a["AttributeName"]: a["AttributeType"] for a in props["AttributeDefinitions"]}
        assert attr_types == {"PK": "S", "SK": "S"}
        # On-demand billing (DynamoDBTable construct default).
        assert props.get("BillingMode") == "PAY_PER_REQUEST"

    def test_views_api_lambda_exists_with_table_env_vars(self, template: Template) -> None:
        """The entity-views API Lambda exists and both table names are wired."""
        _, resource = self._views_lambda(template)
        env = resource["Properties"]["Environment"]["Variables"]
        assert "ENTITY_VIEWS_TABLE_NAME" in env
        assert "ENTITIES_DATA_TABLE_NAME" in env and "ENTITIES_CONTROL_TABLE_NAME" in env

    def test_views_api_lambda_can_reach_the_schema_resolve_cold_path(
        self, template: Template
    ) -> None:
        """Without this the semantic validator's field rules never run.

        The field-set resolver walks local ``SCHEMA_PTR`` → in-container artifact
        memo → cold-path ``GET /v1/schemas/blocks/{blockId}/versions/{major}/artifact``. On a cold
        container a pointer HIT still misses the memo and falls through to HTTP, so
        with no endpoint configured the chain dead-ends every time and every
        field-level rule silently SKIPS — the validator would look clean because it
        never ran. That failure has no symptom, which is why it is pinned here.
        """
        _, resource = self._views_lambda(template)
        env = resource["Properties"]["Environment"]["Variables"]
        assert "PLATFORM_API_BASE_URL" in env

    def test_views_api_lambda_is_authorized_to_call_the_resolver(self, template: Template) -> None:
        """The env var is only half of it, and the missing half had no symptom.

        ``/v1/schemas/...`` internal routes are IAM-authorized, so a resolve
        without an ``execute-api:Invoke`` grant is REJECTED, the resolver swallows
        the failure (unresolvable is a legal state, by design), and the field rules
        skip forever — with ``PLATFORM_API_BASE_URL`` present, so the deployment
        looks correctly configured. Asserting the env var alone was the false green
        this row exists to close.

        The path is the V2 compiled artifact. It was ``GET /v1/schemas/entity-types/*/resolve``
        until the V1 surface was retired — and a grant that names a deleted route fails in
        exactly the direction this row guards, silently and while looking configured.
        """
        resolve_grants = [
            stmt
            for pres in template.find_resources("AWS::IAM::Policy").values()
            for stmt in pres.get("Properties", {}).get("PolicyDocument", {}).get("Statement", [])
            if "execute-api:Invoke" in _actions(stmt)
            and "/versions/*/artifact" in str(stmt.get("Resource"))
        ]
        assert resolve_grants, "no execute-api grant for the schema compiled-artifact resolver"
        # Narrow: one method, one path family — not the whole schema surface.
        for stmt in resolve_grants:
            assert "*/*/GET/v1/schemas/blocks/*/versions/*/artifact" in str(stmt["Resource"])

    def test_views_api_lambda_is_authorized_to_read_the_entity_type_collection(
        self, template: Template
    ) -> None:
        """The cold path needs a DIFFERENT grant from the resolver's.

        On a type-catalog projection miss the definition gate asks the owner whether the
        type exists — because a miss is the normal state of affairs for a type published
        seconds ago, which is exactly what the Schema Builder hand-off and the import
        engine produce.

        In V2 that question is a POINT read: the namespace IS the identity, so
        ``entity_type_authority`` asks ``GET /v1/schemas/blocks/by-namespace/{id}/config``.
        Under V1 it had to be the typed COLLECTION, because schema ids were minted rather
        than derived from the name and no read took a slug — so confirming one type meant
        holding a grant to enumerate all of them. This assertion therefore pins a narrowing,
        not a rename.

        The artifact-resolver grant does not cover it: that path ends in
        ``/versions/*/artifact``, so a signed config read against it is refused — a 403 the
        fallback correctly reports as ``ENTITYVIEW-038``, meaning every projection miss in
        the deployment would answer 503 instead of working.
        """
        collection_grants = [
            stmt
            for pres in template.find_resources("AWS::IAM::Policy").values()
            for stmt in pres.get("Properties", {}).get("PolicyDocument", {}).get("Statement", [])
            if "execute-api:Invoke" in _actions(stmt)
            and "*/*/GET/v1/schemas/blocks/by-namespace/*/config" in str(stmt.get("Resource"))
        ]
        assert collection_grants, (
            "no execute-api grant for GET /v1/schemas/blocks/by-namespace/*/config — the "
            "cold path would answer ENTITYVIEW-038 on every projection miss"
        )
        # Narrow: the one config path, not the whole /v1/schemas surface.
        for stmt in collection_grants:
            resource = str(stmt["Resource"])
            assert "*/*/GET/v1/schemas/blocks/by-namespace/*/config" in resource
            assert "/v1/schemas/*" not in resource

    def test_views_api_lambda_can_reach_the_templates_currency_surface(
        self, template: Template
    ) -> None:
        """Without the endpoint every Source column reads ``unknown``.

        Version currency and the template diff are live reads of the Templates
        Service (Templates owns lineage, so nothing here caches its answer).
        The gateway is written to degrade rather than raise, which is right for the
        surface and wrong for the deployment: an unset endpoint is indistinguishable
        from "this tenant imported nothing", forever, with no error anywhere.
        """
        _, resource = self._views_lambda(template)
        env = resource["Properties"]["Environment"]["Variables"]
        assert "PLATFORM_API_BASE_URL" in env

    def test_views_api_lambda_carries_the_models_endpoint_and_the_configured_alias(
        self, template: Template
    ) -> None:
        """The endpoint is wired, the alias comes from CONFIG.

        Both are asserted together because they mean different things. The ENDPOINT is
        infrastructure — it is the shared API's base URL and there is no reason for a
        deployment not to have it. The ALIAS is an operator's CHOICE of model, threaded from
        ``config.agents.entity_view_model_alias`` in ``app.py``; shipping a default would
        spend a tenant's model budget on a decision nobody made.

        This template is synthesized with the prop DEFAULT, so the alias is empty here, and
        empty is the honest posture: ``generation_configured()`` reads false, the wizard hides
        the AI starting point, and a client that posts to generate anyway gets the
        deterministic draft with ``outcome: model-unavailable`` rather than a silent charge.

        The sibling row below is the one that matters — it proves a CONFIGURED alias actually
        arrives. Without it this assertion documents an unreachable state, which is what the
        first version of this test did: the prop existed and nothing in ``app.py`` set it.
        """
        _, resource = self._views_lambda(template)
        env = resource["Properties"]["Environment"]["Variables"]
        assert "PLATFORM_API_BASE_URL" in env
        assert env["ENTITY_VIEW_MODEL_ALIAS"] == ""

    def test_a_configured_alias_reaches_the_views_lambda(self) -> None:
        """The wiring, end to end: prop → env var. Synthesizes its own stack because the
        module-scoped template deliberately uses the default.

        A prop with no producer is the failure this pins. `entity_view_model_alias` was
        added, documented and asserted-as-empty while `app.py` never passed it — so the AI
        path was unreachable in EVERY environment and the empty assertion above read as a
        deliberate posture rather than as a dead wire.
        """
        alias = "entity-view-composer"
        stack = EntityServiceStack(
            App(),
            "TestEntityServiceStackWithAlias",
            props=EntityServiceStackProps(
                environment="dev",
                resource_prefix="mlake",
                event_bus_name="mlake-dev-events",
                entity_view_model_alias=alias,
            ),
            env=Environment(account="123456789012", region="us-east-1"),
        )
        _, resource = self._views_lambda(consumer_template(Template.from_stack(stack)))

        assert (
            resource["Properties"]["Environment"]["Variables"]["ENTITY_VIEW_MODEL_ALIAS"] == alias
        )

    def test_the_config_model_carries_the_alias_with_an_empty_default(self) -> None:
        """The other end of the same wire: the field `app.py` reads has to exist and default
        to empty. Asserted here rather than only in the config suite because the DEFAULT is
        the security-relevant half — a non-empty default would silently enable model spend on
        every existing deployment the moment this ships.
        """
        from config.models.merged_models import AgentsSection

        field = AgentsSection.model_fields["entity_view_model_alias"]
        assert field.default == ""

    def test_app_py_actually_PASSES_the_alias_to_this_stack(self) -> None:
        """The middle of the wire, and the one part no synthesized template can show.

        ``app.py`` constructs the props. A prop with a default and no producer synthesizes
        perfectly and is dead in every environment — which is exactly what shipped for one
        revision: the prop existed, the env var existed, the IAM grant existed, and nothing set
        the alias, so the AI path could not be enabled anywhere. The template-level rows above
        cannot see that, because they construct the props themselves.

        Read as SOURCE rather than by importing ``app.py`` (importing it synthesizes the whole
        app, which needs config, context and credentials). Brittle to a rename, which is the
        trade: a rename that breaks this row is a rename that has to be made in two places
        anyway, and the alternative is no coverage at all.
        """
        source = (Path(__file__).resolve().parents[2] / "app.py").read_text(encoding="utf-8")
        start = source.index("EntityServiceStackProps(")
        # Slice to the BALANCED closing paren, not to the first `"),"`. A prose comment
        # inside the call ("...enforces them on the request path), so...") contains that
        # literal, so the naive slice truncated the block and reported a missing kwarg
        # that was in fact present a few lines further down.
        depth = 0
        for offset, char in enumerate(source[start:], start):
            if char == "(":
                depth += 1
            elif char == ")":
                depth -= 1
                if depth == 0:
                    end = offset + 1
                    break
        else:  # pragma: no cover - defensive
            raise AssertionError("unbalanced EntityServiceStackProps( call in app.py")
        entity_stack_call = source[start:end]

        assert "entity_view_model_alias=" in entity_stack_call, (
            "app.py does not pass entity_view_model_alias — the AI generation path is dead in "
            "every environment while the stack, the env var and the IAM grant all read correct"
        )
        assert "config.agents.entity_view_model_alias" in entity_stack_call, (
            "the alias is not sourced from config, so an operator has no way to set it"
        )

    def test_views_api_lambda_is_authorized_on_exactly_ONE_models_route(
        self, template: Template
    ) -> None:
        """Invoke, and nothing else on the ``/v1/models`` prefix.

        A wildcard here would hand a view generator the prompt catalog, the model registry
        and the invocation history — three surfaces it has no reason to touch. Same caveat as
        the Templates grant: the registry ceiling is the authorization gate, this bounds the
        SigV4 identity.
        """
        granted = {
            res
            for pres in template.find_resources("AWS::IAM::Policy").values()
            for stmt in pres.get("Properties", {}).get("PolicyDocument", {}).get("Statement", [])
            if "execute-api:Invoke" in _actions(stmt) and "/v1/models" in str(stmt.get("Resource"))
            for res in _resources(stmt)
        }
        assert granted, (
            "no execute-api grant for POST /v1/models/invoke — every generation would fall "
            "back while the alias and endpoint read as correctly wired"
        )
        assert any(r.endswith("*/*/POST/v1/models/invoke") for r in granted), granted
        for resource_arn in granted:
            assert resource_arn.endswith("*/*/POST/v1/models/invoke"), resource_arn

    def test_views_api_lambda_is_authorized_on_exactly_the_templates_reads_it_makes(
        self, template: Template
    ) -> None:
        """The grant must stay ENUMERATED, and it is not the authorization gate.

        Every method on the shared API is ``AuthorizationType: CUSTOM``, so API Gateway
        never evaluates this role's policy — the authorizer resolves the service
        principal against its registry ceiling instead (pinned in
        ``test_service_registry_ceilings.py``). What this statement does is bound the
        SigV4 identity: it records the reads the views API is entitled to, holds if a
        method is ever moved to ``AWS_IAM``, and keeps the authoring / availability /
        import surface sharing the ``/v1/templates`` prefix out of reach — which is the
        same reason re-adopt is initiated with the user's own JWT.

        A later change adds the archetype ROOT read (the catalog has no "latest body" route,
        so the wizard asks what the current release is first). That resource does subsume
        the body path under IAM matching; what the assertions below hold is the property
        that actually matters — the grant stays inside the ``resources`` READ plane and
        never becomes a ``/v1/templates`` prefix or reaches a write verb.
        """
        grants = [
            stmt
            for pres in template.find_resources("AWS::IAM::Policy").values()
            for stmt in pres.get("Properties", {}).get("PolicyDocument", {}).get("Statement", [])
            if "execute-api:Invoke" in _actions(stmt)
            and "/v1/templates/" in str(stmt.get("Resource"))
        ]
        assert grants, "no execute-api grant for the Templates currency/body reads"
        granted = {res for stmt in grants for res in _resources(stmt)}
        assert any(r.endswith("*/*/POST/v1/templates/update-availability") for r in granted)
        assert any(r.endswith("*/*/GET/v1/templates/resources/*/releases/*/body") for r in granted)
        # The archetype root read the wizard's version discovery needs.
        assert any(r.endswith("*/*/GET/v1/templates/resources/*") for r in granted)
        # No blanket prefix: a wildcard here would hand the views API the import
        # and availability verbs, which is the whole thing the user-JWT re-adopt
        # decision avoids.
        for resource_arn in granted:
            assert not resource_arn.endswith("/v1/templates/*"), resource_arn
            assert not resource_arn.endswith("/v1/templates"), resource_arn
        # And every grant is a READ of the resources plane or the currency POST —
        # nothing on packages, imports, availability, hydrate or authoring.
        for resource_arn in granted:
            assert "/GET/v1/templates/resources/" in resource_arn or resource_arn.endswith(
                "*/*/POST/v1/templates/update-availability"
            ), resource_arn

    def test_views_api_lambda_granted_entity_views_table_access(self, template: Template) -> None:
        """A policy grants the views Lambda read/write on the entity-views table."""
        policies = template.find_resources("AWS::IAM::Policy")
        found = False
        for pres in policies.values():
            statements = pres.get("Properties", {}).get("PolicyDocument", {}).get("Statement", [])
            for stmt in statements:
                actions = stmt.get("Action", [])
                if isinstance(actions, str):
                    actions = [actions]
                if "dynamodb:PutItem" not in actions or "dynamodb:Query" not in actions:
                    continue
                if "EntityViewsTable" in str(stmt.get("Resource")):
                    found = True
                    break
            if found:
                break
        assert found, (
            "Expected an IAM policy statement granting read/write "
            "(incl. dynamodb:PutItem + dynamodb:Query) on the EntityViewsTable"
        )

    def _entities_api_lambda(self, template: Template) -> tuple[str, dict]:
        """Return (logical_id, resource) of the Entities API Lambda."""
        resources = template.find_resources("AWS::Lambda::Function")
        matches = {
            lid: res
            for lid, res in resources.items()
            if "entities-api" in str(res.get("Properties", {}).get("FunctionName", ""))
        }
        assert len(matches) == 1, (
            f"Expected exactly one *-entities-api Lambda, found: {list(matches)}"
        )
        return next(iter(matches.items()))

    def test_entities_api_has_context_summary_env_vars(self, template: Template) -> None:
        """Context-summary wiring: the route reads the entity-views table (view echo);
        its counts read the tenant's relationship documents, which need no index name."""
        _, resource = self._entities_api_lambda(template)
        env = resource["Properties"]["Environment"]["Variables"]
        assert "ENTITY_VIEWS_TABLE_NAME" in env
        for gone in ("RELATIONSHIPS_INDEX_NAME", "ASSET_LINKS_INDEX_NAME", "ENTITIES_INDEX_NAME"):
            assert gone not in env

    def test_read_role_granted_entity_views_read_only(self, template: Template) -> None:
        """The echo ladder is read-only: a policy grants the API role read
        (GetItem/Query) on the EntityViewsTable WITHOUT write actions —
        distinct from the views fn's read/write grant."""
        policies = template.find_resources("AWS::IAM::Policy")
        found = False
        for pres in policies.values():
            statements = pres.get("Properties", {}).get("PolicyDocument", {}).get("Statement", [])
            for stmt in statements:
                actions = stmt.get("Action", [])
                if isinstance(actions, str):
                    actions = [actions]
                if "dynamodb:GetItem" not in actions or "dynamodb:Query" not in actions:
                    continue
                if any(
                    a.startswith("dynamodb:Put") or a.startswith("dynamodb:Delete") for a in actions
                ):
                    continue  # a read/write grant — not the read-only one
                if "EntityViewsTable" in str(stmt.get("Resource")):
                    found = True
                    break
            if found:
                break
        assert found, (
            "Expected a READ-ONLY IAM policy statement (GetItem/Query, no writes) "
            "on the EntityViewsTable for the Entities API role (view-echo ladder)"
        )

    def test_msearch_named_in_the_entities_es_grant(self, template: Template) -> None:
        """The ONE-msearch counts call is index-scoped: the es:ESHttp* grant
        names entities-*/_msearch alongside _search (never top-level)."""
        policies = template.find_resources("AWS::IAM::Policy")
        found = False
        for pres in policies.values():
            for stmt in pres.get("Properties", {}).get("PolicyDocument", {}).get("Statement", []):
                actions = stmt.get("Action", [])
                if isinstance(actions, str):
                    actions = [actions]
                if "es:ESHttpGet" not in actions:
                    continue
                if "entities-*/_msearch" in str(stmt.get("Resource")):
                    found = True
                    break
            if found:
                break
        assert found, (
            "Expected the entities-* es:ESHttp* statement to name "
            "entities-*/_msearch explicitly (context-summary counts call shape)"
        )

    def test_views_api_lambda_granted_put_events_on_app_bus(self, template: Template) -> None:
        """A policy on the views fn's OWN role grants events:PutEvents.

        The lifecycle verbs (publish/archive/rollback) call
        ``publish_event``; without this grant the fire-and-forget helper
        silently drops every EntityViewPublished/Archived/RolledBack event.
        Anchored to the views Lambda's execution role — the imported
        NeptuneReadRole has its own PutEvents grant in this same
        template, so a template-wide action match would pass vacuously.
        """
        _, resource = self._views_lambda(template)
        # CDK renders the execution role as Fn::GetAtt [<RoleLogicalId>, Arn].
        role_logical_id = resource["Properties"]["Role"]["Fn::GetAtt"][0]

        policies = template.find_resources("AWS::IAM::Policy")
        found = False
        for pres in policies.values():
            props = pres.get("Properties", {})
            roles = [r.get("Ref") for r in props.get("Roles", []) if isinstance(r, dict)]
            if role_logical_id not in roles:
                continue
            for stmt in props.get("PolicyDocument", {}).get("Statement", []):
                actions = stmt.get("Action", [])
                if isinstance(actions, str):
                    actions = [actions]
                if "events:PutEvents" in actions:
                    found = True
                    break
            if found:
                break
        assert found, (
            "Expected an IAM policy on the Entity Views API Lambda's execution "
            "role granting events:PutEvents on the app event bus (lifecycle "
            "events)"
        )


# ---------------------------------------------------------------------------
# The drift plane — worker, rules, sweep schedule, alarms
# ---------------------------------------------------------------------------


class TestRevalidateViewsDriftPlane:
    """The revalidation worker's wiring.

    The behaviour is covered by the backend suite; what only a synth can check is that the
    Lambda is subscribed to the events it claims to consume, can write the rows it claims
    to write, and is not sharing a queue with the type-catalog projector.
    """

    def _fn(self, template: Template, needle: str) -> tuple[str, dict]:
        resources = template.find_resources("AWS::Lambda::Function")
        matches = {
            lid: res
            for lid, res in resources.items()
            if needle in str(res.get("Properties", {}).get("FunctionName", ""))
        }
        assert len(matches) == 1, f"Expected exactly one {needle} Lambda, found: {list(matches)}"
        return next(iter(matches.items()))

    def _rule_for(self, template: Template, source: str, detail_type: str) -> list[dict]:
        """Every rule matching one (source, detail-type) pair."""
        out = []
        for rule in template.find_resources("AWS::Events::Rule").values():
            pattern = rule.get("Properties", {}).get("EventPattern", {})
            if source in (pattern.get("source") or []) and detail_type in (
                pattern.get("detail-type") or []
            ):
                out.append(rule)
        return out

    def test_it_has_its_OWN_queue_with_a_dlq_and_a_depth_alarm(self, template: Template) -> None:
        """A separate queue from ProjectSchemaTypes, which consumes the same schema events.

        Sharing one would put a multi-second fan-out behind the type catalog on every
        publish, and one unreadable view would DLQ the CATALOG — taking down link-time
        endpoint enforcement to report a drift finding.
        """
        queues = template.find_resources("AWS::SQS::Queue")
        primary = [
            q
            for q in queues.values()
            if str(q.get("Properties", {}).get("QueueName", "")).endswith(
                "entities-revalidate-views"
            )
        ]
        assert len(primary) == 1
        assert primary[0]["Properties"]["RedrivePolicy"]["maxReceiveCount"] == 3
        # Must EXCEED the consumer's own 5-minute BACKGROUND timeout, or a slow batch is
        # delivered twice and two workers write the same conclusion to the same row.
        assert primary[0]["Properties"]["VisibilityTimeout"] == 360

        alarms = template.find_resources("AWS::CloudWatch::Alarm")
        dlq_alarms = [
            a
            for a in alarms.values()
            if a.get("Properties", {})
            .get("AlarmName", "")
            .endswith("entities-revalidate-views-dlq-depth")
        ]
        assert len(dlq_alarms) == 1
        assert (
            dlq_alarms[0]["Properties"]["Threshold"]
            == PlatformObservability.ESCALATOR_DLQ_VISIBILITY_TIMEOUT_SECONDS
            + PlatformObservability.DLQ_STUCK_GRACE_SECONDS
        )

    def test_the_queue_is_not_the_type_catalogs_queue(self, template: Template) -> None:
        names = {
            str(q.get("Properties", {}).get("QueueName", ""))
            for q in template.find_resources("AWS::SQS::Queue").values()
        }
        drift = {n for n in names if n.endswith("entities-revalidate-views")}
        catalog = {n for n in names if n.endswith("entities-project-schema-types")}
        assert len(drift) == 1 and len(catalog) == 1
        assert drift != catalog

    def test_it_consumes_the_schema_lifecycle_family(self, template: Template) -> None:
        """The block lifecycle the type catalog also consumes.

        Deliberately identical: the two workers answer different questions about the same
        facts, and a detail-type one reacts to and the other ignores would mean a view
        judged against a catalog nobody updated.
        """
        for detail_type in ("BlockVersionPublished", "BlockDeprecated", "BlockArchived"):
            rules = self._rule_for(template, "media-lake.schema", detail_type)
            # Two consumers now: the type catalog and the drift plane.
            assert len(rules) >= 2, detail_type

    def test_it_consumes_the_workflow_lifecycle_family(self, template: Template) -> None:
        """`workflowId` is a pipelines-domain id per the view-definition contract, so the
        projection is fed by pipeline events."""
        for detail_type in (
            "PipelineCreated",
            "PipelineCreatedFromTemplate",
            "PipelineUpdated",
            "PipelineDeployed",
            "PipelineDeleted",
        ):
            assert self._rule_for(template, "media-lake.pipelines", detail_type), detail_type

    def test_it_does_NOT_subscribe_to_deployment_failures(self, template: Template) -> None:
        """A failed deploy does not unmake a pipeline. Subscribing would have flapped a
        flag on somebody else's build failures."""
        assert self._rule_for(template, "media-lake.pipelines", "PipelineDeploymentFailed") == []

    def test_it_does_NOT_subscribe_to_execution_events(self, template: Template) -> None:
        """A RUN is not a workflow's existence — and these are the busiest events in the
        platform, so subscribing would be the most expensive no-op here."""
        for detail_type in ("ExecutionStarted", "ExecutionCompleted", "ExecutionFailed"):
            rules = self._rule_for(template, "media-lake.pipelines", detail_type)
            targets = [t for r in rules for t in r["Properties"].get("Targets", [])]
            queue_targets = [str(t.get("Arn")) for t in targets]
            assert not any("RevalidateViews" in arn for arn in queue_targets), detail_type

    def test_the_worker_can_read_bodies_and_WRITE_flag_rows(self, template: Template) -> None:
        """Read-write on the views table, not read-only: the FLAGS row is a write."""
        logical_id, _resource = self._fn(template, "revalidateviewsfn")
        role_ref = _resource["Properties"]["Role"]["Fn::GetAtt"][0]
        writes = set()
        for policy in template.find_resources("AWS::IAM::Policy").values():
            props = policy.get("Properties", {})
            roles = [r.get("Ref") for r in props.get("Roles", []) if isinstance(r, dict)]
            if role_ref not in roles:
                continue
            for stmt in props.get("PolicyDocument", {}).get("Statement", []):
                actions = stmt.get("Action", [])
                writes.update(actions if isinstance(actions, list) else [actions])
        assert "dynamodb:PutItem" in writes
        assert "dynamodb:UpdateItem" in writes
        assert "dynamodb:Query" in writes
        assert logical_id  # the Lambda exists at all

    def test_it_has_the_schema_endpoint_or_every_rule_silently_skips(
        self, template: Template
    ) -> None:
        """Without the cold-path resolve the schema-pointer chain dead-ends on every cold container
        and every field-level rule skips — so a drifted view would come back CLEAN, which
        is the one answer this worker must never give by accident.
        """
        _lid, resource = self._fn(template, "revalidateviewsfn")
        env = resource["Properties"]["Environment"]["Variables"]
        assert "PLATFORM_API_BASE_URL" in env
        assert "ENTITY_VIEWS_TABLE_NAME" in env
        assert "ENTITIES_DATA_TABLE_NAME" in env and "ENTITIES_CONTROL_TABLE_NAME" in env


class TestTheReconciliationSweep:
    """The backstop's schedule, its payload, and the two alarms that watch it."""

    def _sweep_rule(self, template: Template) -> dict:
        rules = [
            r
            for r in template.find_resources("AWS::Events::Rule").values()
            if str(r.get("Properties", {}).get("Name", "")).endswith("entity-views-drift-sweep")
        ]
        assert len(rules) == 1
        return rules[0]

    def test_the_sweep_is_a_SEPARATE_entry_point_on_the_same_asset(
        self, template: Template
    ) -> None:
        """The hydration sweep's precedent: one asset, two handlers.

        A sweep with its own copy of the revalidation core would be a second drift plane,
        and a second place a flag could be computed differently from the publish gate.
        """
        functions = template.find_resources("AWS::Lambda::Function")
        worker = [
            r
            for r in functions.values()
            if "revalidateviewsfn" in str(r["Properties"].get("FunctionName", ""))
        ]
        sweep = [
            r
            for r in functions.values()
            if "revalidateviewssweepfn" in str(r["Properties"].get("FunctionName", ""))
        ]
        assert len(worker) == 1 and len(sweep) == 1
        assert worker[0]["Properties"]["Handler"] == "handler.handler"
        assert sweep[0]["Properties"]["Handler"] == "sweep.handler"
        # Same code asset — the whole point of two entry points.
        assert worker[0]["Properties"]["Code"] == sweep[0]["Properties"]["Code"]

    def test_it_runs_on_the_declared_cadence(self, template: Template) -> None:
        from constants import EntityViewDrift

        rule = self._sweep_rule(template)
        assert rule["Properties"]["ScheduleExpression"] == (
            f"rate({EntityViewDrift.SWEEP_SCHEDULE_HOURS} hours)"
        )

    def test_the_expected_seed_list_rides_the_rules_own_input(self, template: Template) -> None:
        """Generated at synth from the same constant the hydration seeder pins.

        So the deployment and the sweep cannot disagree about which platform views are
        supposed to exist, and no 4 KB environment-variable budget sits between them.
        """
        import json

        from constants import EntityViewDrift

        target = self._sweep_rule(template)["Properties"]["Targets"][0]
        assert json.loads(target["Input"]) == {
            "expectedSeeds": list(EntityViewDrift.EXPECTED_PLATFORM_SEEDS)
        }
        # And that list is derived from the hydration entries, not hand-written.
        assert "person" in EntityViewDrift.EXPECTED_PLATFORM_SEEDS

    def test_the_payload_declares_NO_partitions_because_the_sweep_discovers_them(
        self, template: Template
    ) -> None:
        """The absence is the fix, not an omission.

        A declared partition list was the first design, and the rule could only ever name
        the SYSTEM partition — so the reconciliation backstop covered ZERO tenant views on
        every deployment, while every test around it passed. A schedule cannot enumerate
        tenants, and adding a cross-domain tenant-list dependency for a cron job is worse
        than the problem; the sweep asks its own table which partitions hold published
        views, which is authoritative for exactly this question.

        Pinned here so nobody "helpfully" reintroduces a partition list in the payload:
        the sweep ignores one, and a test that only checked the Input's shape would not
        notice it had gone back to being decorative.
        """
        import json

        payload = json.loads(self._sweep_rule(template)["Properties"]["Targets"][0]["Input"])
        assert "partitions" not in payload
        assert set(payload) == {"expectedSeeds"}

    def test_the_sweep_can_SCAN_the_views_table(self, template: Template) -> None:
        """Discovery is a table Scan, so the grant has to cover it.

        ``grant_read_write_data`` includes ``dynamodb:Scan``; asserted rather than assumed
        because a narrower grant would make discovery fail at runtime and the sweep would
        quietly fall back to SYSTEM-only — the precise failure this design removed, with an
        AccessDenied buried in a log nobody reads.
        """

        def _actions(statement: dict) -> list[str]:
            action = statement.get("Action")
            return action if isinstance(action, list) else [action]

        scan_statements = [
            statement
            for policy in template.find_resources("AWS::IAM::Policy").values()
            for statement in policy["Properties"]["PolicyDocument"]["Statement"]
            if "dynamodb:Scan" in _actions(statement)
        ]
        assert scan_statements, "no policy in the stack grants dynamodb:Scan"

    def test_the_seed_list_matches_what_hydration_actually_imports(self) -> None:
        """The derivation, pinned. A hand-written list would silently stop matching."""
        from constants import EntityViewDrift, TemplatesService

        assert set(EntityViewDrift.EXPECTED_PLATFORM_SEEDS) == {
            entry_id.removesuffix("-entity-view")
            for entry_id, _v in TemplatesService.HYDRATED_ENTITY_VIEWS
        }

    def test_the_schedule_does_not_retry(self, template: Template) -> None:
        """A missed sweep is picked up by the next one; a retried sweep just re-does work
        that is idempotent anyway."""
        target = self._sweep_rule(template)["Properties"]["Targets"][0]
        assert target["RetryPolicy"]["MaximumRetryAttempts"] == 0

    def test_a_platform_seeds_drift_reaches_the_OPS_plane(self, template: Template) -> None:
        """The AC's last clause. ``needs_attention`` never fires for a platform view — no
        tenant admin can act on one — so without this alarm a drifted shipped seed is
        invisible to everybody.
        """
        from constants import EntityViewDrift

        alarms = [
            a
            for a in template.find_resources("AWS::CloudWatch::Alarm").values()
            if str(a["Properties"].get("AlarmName", "")).endswith("entity-view-platform-drift")
        ]
        assert len(alarms) == 1
        props = alarms[0]["Properties"]
        assert props["MetricName"] == EntityViewDrift.PLATFORM_DRIFT_METRIC
        assert props["Namespace"] == EntityViewDrift.METRIC_NAMESPACE
        assert props["Threshold"] == 1
        assert props["AlarmActions"]

    def test_a_STOPPED_sweep_is_itself_an_alarm(self, template: Template) -> None:
        """The failure mode with no other symptom.

        A drift plane that has silently stopped looks exactly like a healthy one from the
        tenant surface — the flags simply stop changing. So the sweep publishes a
        checked-count on every run including an empty one, and missing data is BREACHING;
        the hydration failure alarm takes the same posture for the same reason.
        """
        from constants import EntityViewDrift

        alarms = [
            a
            for a in template.find_resources("AWS::CloudWatch::Alarm").values()
            if str(a["Properties"].get("AlarmName", "")).endswith("entity-view-drift-sweep-stalled")
        ]
        assert len(alarms) == 1
        props = alarms[0]["Properties"]
        assert props["MetricName"] == EntityViewDrift.SWEEP_CHECKED_METRIC
        assert props["TreatMissingData"] == "breaching"
        assert props["ComparisonOperator"] == "LessThanThreshold"
        assert props["AlarmActions"]

    def test_the_stalled_alarm_evaluates_two_cadences_of_sample_counts(
        self, template: Template
    ) -> None:
        """Two periods so one skipped or slow run is not a page.

        This does NOT by itself keep a fresh deploy quiet — see the deploy-time invocation
        test below for the thing that does.
        """
        from constants import EntityViewDrift

        props = next(
            a["Properties"]
            for a in template.find_resources("AWS::CloudWatch::Alarm").values()
            if str(a["Properties"].get("AlarmName", "")).endswith("entity-view-drift-sweep-stalled")
        )
        assert props["Period"] == EntityViewDrift.SWEEP_SCHEDULE_HOURS * 3600
        assert props["EvaluationPeriods"] == 2
        assert props["Statistic"] == "SampleCount"

    def test_the_sweep_RUNS_AT_DEPLOY_so_the_breaching_alarm_has_a_datapoint(
        self, template: Template
    ) -> None:
        """Found by deploying, not by reading.

        The stalled alarm treats missing data as BREACHING and an EventBridge rate schedule
        first fires one full interval AFTER creation, so the freshly deployed stack sat in
        ALARM — observed on ``<prefix>-<env>``. Raising ``evaluation_periods`` does not fix it:
        CloudWatch evaluates the trailing window at alarm creation and treats each missing
        period as breaching, so the alarm opens immediately whatever the count. The only
        fix that keeps the alarm honest is to produce the first datapoint, which is also
        what the hydration stack does (its custom resource runs the seeder at deploy).

        Second reason, independent of the alarm: without this the first FLAGS rows appear
        up to six hours after the feature ships, so the management surface would open onto
        "never checked" for every type.
        """
        from constants import EntityViewDrift

        create = self._sweep_invoker(template)["Create"]
        assert create["service"] == "Lambda"
        assert create["action"] == "invoke"
        # Async, so a sweep over every partition cannot hold the deployment open.
        assert create["parameters"]["InvocationType"] == "Event"
        # The same seed list the schedule passes, from the same constant.
        assert json.loads(create["parameters"]["Payload"]) == {
            "expectedSeeds": list(EntityViewDrift.EXPECTED_PLATFORM_SEEDS)
        }

    def test_the_deploy_invocation_RE_RUNS_on_every_update(self, template: Template) -> None:
        """A deploy is exactly when the check may have changed, and a revalidation is
        idempotent — so an `on_create`-only resource would leave the first deploy's
        conclusions standing over new code."""
        props = self._sweep_invoker(template)
        assert props.get("Update")
        assert props["Update"]["action"] == "invoke"

    @staticmethod
    def _decode_sdk_call(value: object) -> dict | None:
        """Parse an `AwsCustomResource` call out of its synthesized form.

        CDK serializes the call to JSON, but the payload embeds a CFN token for the target
        function name — so the property arrives as an ``Fn::Join`` of JSON fragments with
        ``{"Ref": ...}`` between them, not as a string. Tokens are replaced with a
        placeholder before parsing: this test is about the call's SHAPE (service, action,
        invocation type, payload), and the resolved function name is CloudFormation's
        business. A plain string is also accepted so a future change that removes the token
        does not silently skip these assertions.
        """
        if isinstance(value, str):
            return json.loads(value)
        if isinstance(value, dict) and "Fn::Join" in value:
            separator, parts = value["Fn::Join"]
            rendered = separator.join(part if isinstance(part, str) else "TOKEN" for part in parts)
            return json.loads(rendered)
        return None

    def _sweep_invoker(self, template: Template) -> dict:
        """The one `Custom::AWS` resource that invokes the sweep, with its calls decoded."""
        matches = []
        for resource in template.find_resources("Custom::AWS").values():
            create = self._decode_sdk_call(resource["Properties"].get("Create"))
            if create and create.get("action") == "invoke":
                matches.append(
                    {
                        **resource["Properties"],
                        "Create": create,
                        "Update": self._decode_sdk_call(resource["Properties"].get("Update")),
                    }
                )
        assert len(matches) == 1, f"expected one sweep invoker, found {len(matches)}"
        return matches[0]

    def test_a_sweep_that_ran_but_could_not_LOOK_has_its_own_alarm(
        self, template: Template
    ) -> None:
        """Failing open is right for this plane and invisible without this.

        Partition discovery, a partition listing and the seed check all report "nothing
        found" when they cannot read — the correct direction for output that accuses
        people, and one that makes "no gaps" and "could not look" the same datapoint. A
        separate alarm is what separates them, and it is separate from the liveness alarm
        because the remediations differ: restart the schedule versus fix the read.
        """
        from constants import EntityViewDrift

        alarms = [
            a
            for a in template.find_resources("AWS::CloudWatch::Alarm").values()
            if str(a["Properties"].get("AlarmName", "")).endswith(
                "entity-view-drift-sweep-failures"
            )
        ]
        assert len(alarms) == 1
        props = alarms[0]["Properties"]
        assert props["MetricName"] == EntityViewDrift.SWEEP_FAILURES_METRIC
        assert props["Statistic"] == "Sum"
        assert props["ComparisonOperator"] == "GreaterThanOrEqualToThreshold"
        # NOT_BREACHING: the liveness alarm already owns "the sweep is not running", and
        # two alarms for one condition is one page too many.
        assert props["TreatMissingData"] == "notBreaching"
        assert props["AlarmActions"]

    def test_a_MISSING_platform_seed_has_an_alarm(self, template: Template) -> None:
        """The gap is invisible to every tenant — the page just falls back to the generic
        screen — and unfixable by them, so the metric was already published and nothing
        watched it. Detection that nobody is told about is not detection."""
        from constants import EntityViewDrift

        alarms = [
            a
            for a in template.find_resources("AWS::CloudWatch::Alarm").values()
            if str(a["Properties"].get("AlarmName", "")).endswith("entity-view-seed-gaps")
        ]
        assert len(alarms) == 1
        assert alarms[0]["Properties"]["MetricName"] == EntityViewDrift.SEED_GAP_METRIC
        assert alarms[0]["Properties"]["AlarmActions"]

    def _drift_functions(self, template: Template) -> list[dict]:
        return [
            r
            for r in template.find_resources("AWS::Lambda::Function").values()
            if any(
                name in str(r["Properties"].get("FunctionName", ""))
                for name in ("revalidateviewsfn", "revalidateviewssweepfn")
            )
        ]

    def test_both_functions_PUBLISH_where_the_alarms_are_WATCHING(self, template: Template) -> None:
        """The assertion whose absence made every alarm above decorative.

        ``BaseLambda`` defaults ``POWERTOOLS_METRICS_NAMESPACE`` to the platform-wide
        ``MediaLake`` and ``POWERTOOLS_SERVICE_NAME`` to the lowercased construct id, so
        left alone these functions published to ``MediaLake`` under ``revalidateviewsfn``
        / ``revalidateviewssweepfn`` while the alarms watched a namespace nothing wrote to.
        Every alarm was permanently silent, and the sweep-stalled one — which treats
        missing data as breaching — was permanently OPEN.

        Comparing the alarm's namespace to the constant cannot catch that, because both
        sides read the same constant. Only the synthesized ENVIRONMENT can, which is what
        this reads.
        """
        from constants import EntityViewDrift

        functions = self._drift_functions(template)
        assert len(functions) == 2
        for function in functions:
            env = function["Properties"]["Environment"]["Variables"]
            assert env["POWERTOOLS_METRICS_NAMESPACE"] == EntityViewDrift.METRIC_NAMESPACE
            assert env["POWERTOOLS_SERVICE_NAME"] == EntityViewDrift.METRIC_SERVICE

    def test_the_two_emitters_share_ONE_service_dimension(self, template: Template) -> None:
        """They emit the same metric names from the same shared core, so a per-function
        ``service`` would split one signal into two half-signals — and dimension every
        alarm on neither of them."""
        services = {
            f["Properties"]["Environment"]["Variables"]["POWERTOOLS_SERVICE_NAME"]
            for f in self._drift_functions(template)
        }
        assert len(services) == 1

    def test_every_alarm_is_dimensioned_on_that_same_service(self, template: Template) -> None:
        """An undimensioned alarm averages across every service in the namespace; one
        dimensioned on a stale value can never fire."""
        from constants import EntityViewDrift

        # By suffix, not by substring: `entity-views-api-errors` is a Lambda-errors alarm
        # dimensioned on FunctionName and has nothing to do with the drift plane.
        suffixes = (
            "entity-view-platform-drift",
            "entity-view-drift-sweep-stalled",
            "entity-view-drift-sweep-failures",
            "entity-view-seed-gaps",
        )
        drift_alarms = [
            a
            for a in template.find_resources("AWS::CloudWatch::Alarm").values()
            if str(a["Properties"].get("AlarmName", "")).endswith(suffixes)
        ]
        assert len(drift_alarms) == len(suffixes)
        for alarm in drift_alarms:
            dimensions = {d["Name"]: d["Value"] for d in alarm["Properties"].get("Dimensions", [])}
            assert dimensions.get("service") == EntityViewDrift.METRIC_SERVICE, alarm["Properties"][
                "AlarmName"
            ]

    def test_both_drift_functions_can_REACH_the_schema_resolver(self, template: Template) -> None:
        """The grant the endpoint env var is useless without — found by deploying.

        The resolve route is IAM-authorized, so setting ``PLATFORM_API_BASE_URL`` without
        ``execute-api:Invoke`` produces a function that looks configured and resolves
        nothing: the gateway rejects the signed request, the adapter swallows the non-2xx as
        "unresolvable", and every field-level rule skips forever. On the first deployment
        both platform seeds came back ``field_set_resolved: false`` with nothing in the
        Schema API's log at all.

        The views API already carried this grant with a comment describing exactly this
        failure. The two new functions were given the env var and not the policy, which is
        why the statement is now one shared helper.
        """
        wanted = "GET/v1/schemas/blocks/*/versions/*/artifact"
        policies = template.find_resources("AWS::IAM::Policy")
        granting_roles = {
            ref
            for policy in policies.values()
            for statement in policy["Properties"]["PolicyDocument"]["Statement"]
            if wanted in json.dumps(statement.get("Resource"), default=str)
            for role in policy["Properties"].get("Roles", [])
            for ref in [role.get("Ref") if isinstance(role, dict) else None]
            if ref
        }
        # Asserted per FUNCTION: the revalidate worker and sweep share one execution
        # role (permission class "entity-view-revalidation"), so counting roles would
        # undercount the identities that can call the resolver.
        functions = template.find_resources("AWS::Lambda::Function")
        reaching = [
            lid
            for lid, fn in functions.items()
            if fn["Properties"].get("Role", {}).get("Fn::GetAtt", [None])[0] in granting_roles
        ]
        for name in ("RevalidateViewsFn", "RevalidateViewsSweepFn", "EntityViewsApiFn"):
            assert any(name in lid for lid in reaching), (name, sorted(reaching))

    def test_a_plane_that_resolves_NOTHING_has_an_alarm(self, template: Template) -> None:
        """Running and concluding nothing is the failure that survived the first deploy.

        Every view written ``unchecked`` looks healthy in every other signal: the liveness
        metric is fine, zero drift is reported, and the rows are honest. Alarmed as a RATE
        at 100%, because a few genuinely ungoverned types are a supported state and every
        view being unchecked never is.
        """
        from constants import EntityViewDrift

        alarms = [
            a
            for a in template.find_resources("AWS::CloudWatch::Alarm").values()
            if str(a["Properties"].get("AlarmName", "")).endswith("entity-view-drift-unchecked")
        ]
        assert len(alarms) == 1
        props = alarms[0]["Properties"]
        assert props["Threshold"] == 100
        assert props["AlarmActions"]
        metrics = json.dumps(props["Metrics"], default=str)
        assert EntityViewDrift.VIEWS_UNCHECKED_METRIC in metrics
        assert EntityViewDrift.METRIC_SERVICE in metrics
        # The denominator is the TENANT-scope count, not the all-scope one. A platform seed
        # is unresolvable by construction, so counting it in one half of the ratio and not
        # the other makes the rate meaningless in whichever direction it leans: numerator
        # only ⇒ 100% on every fresh deployment, denominator only ⇒ never fires.
        assert EntityViewDrift.TENANT_VIEWS_CHECKED_METRIC in metrics
        assert f'"{EntityViewDrift.VIEWS_CHECKED_METRIC}"' not in metrics

    def test_the_metric_names_are_the_ones_the_lambda_publishes(self) -> None:
        """The alarms and the worker read the same constants, and a typo in either
        direction produces an alarm that can never fire. Pinned against the worker's own
        source rather than against a literal.
        """
        from pathlib import Path

        from constants import EntityViewDrift

        worker_src = (
            Path(__file__).resolve().parents[2]
            / "backend"
            / "src"
            / "entities"
            / "workers"
            / "revalidate_views"
        )
        assert worker_src.is_dir(), worker_src
        sources = "\n".join(
            (worker_src / name).read_text() for name in ("revalidate.py", "sweep.py", "handler.py")
        )
        for metric in (
            EntityViewDrift.PLATFORM_DRIFT_METRIC,
            EntityViewDrift.SWEEP_CHECKED_METRIC,
            EntityViewDrift.SEED_GAP_METRIC,
            EntityViewDrift.SWEEP_FAILURES_METRIC,
            EntityViewDrift.SWEEP_PARTITIONS_METRIC,
            EntityViewDrift.VIEW_FAILURES_METRIC,
            EntityViewDrift.VIEWS_UNCHECKED_METRIC,
            EntityViewDrift.VIEWS_CHECKED_METRIC,
            EntityViewDrift.TENANT_VIEWS_CHECKED_METRIC,
        ):
            assert f'"{metric}"' in sources, metric


def _consumer_ceilings(template, function_fragment: str) -> list[int | None]:
    """MaximumConcurrency of every SQS mapping whose target function id contains the fragment."""
    out: list[int | None] = []
    for mapping in template.find_resources("AWS::Lambda::EventSourceMapping").values():
        target = str(mapping["Properties"].get("FunctionName"))
        if function_fragment in target:
            scaling = mapping["Properties"].get("ScalingConfig") or {}
            out.append(scaling.get("MaximumConcurrency"))
    return out


class TestQueueConsumerCeiling:
    """An unbounded SQS consumer scales until it owns the account's Lambda pool.

    On a 38-asset bulk ingest the lineage projector reached 707 concurrent executions,
    the audit worker 410 and the playback writer 171 of the account's 1000, which
    throttled the Models Service control plane into 500s on synchronous calls and failed
    two diarizations. These consumers are asynchronous fan-in work: the queue is the
    right place for the wait.
    """

    def test_lineage_projector_is_bounded(self, template):
        ceilings = _consumer_ceilings(template, "LineageProjector")
        assert ceilings, "no event source mapping found for LineageProjector"
        assert ceilings == [50] * len(ceilings)


# ---------------------------------------------------------------------------
# Entity Embedding Worker — entity vectors in OpenSearch (neptune-serverless)
# ---------------------------------------------------------------------------


class TestEntityEmbeddingWorker:
    """Entity vectors moved off the graph: Neptune Database has no vector index.

    The worker lives here, beside the entity indexer, and runs as the same entities
    FGAC role: both write entity projections into OpenSearch from the authoritative
    DynamoDB row.
    """

    @staticmethod
    def _worker(template: Template) -> tuple[str, dict]:
        functions = template.find_resources("AWS::Lambda::Function")
        matches = [(lid, res) for lid, res in functions.items() if "EntityEmbeddingFn" in lid]
        assert len(matches) == 1, [lid for lid, _ in matches]
        return matches[0]

    def test_worker_targets_the_vector_index(self, template: Template) -> None:
        _, worker = self._worker(template)
        env = worker["Properties"]["Environment"]["Variables"]
        assert env["ENTITY_VECTORS_INDEX"] == OsConst.INDEX_ENTITY_VECTORS
        assert "OPENSEARCH_ENDPOINT" in env
        assert "ENTITIES_DATA_TABLE_NAME" in env and "ENTITIES_CONTROL_TABLE_NAME" in env
        assert not any(k.startswith("NEPTUNE") for k in env), (
            "the worker no longer touches the graph"
        )

    def test_worker_does_not_run_as_the_entity_indexer(self, template: Template) -> None:
        """The indexer has its own role (it alone may delete the search sequence row of an
        entity that is gone); the embedding worker stays on the shared entities category role,
        which removes no entity row."""
        _, worker = self._worker(template)
        functions = template.find_resources("AWS::Lambda::Function")
        (indexer,) = [res for lid, res in functions.items() if "IndexEntitiesFn" in lid]
        assert worker["Properties"]["Role"] != indexer["Properties"]["Role"]
        assert "IndexEntitiesRole" in json.dumps(indexer["Properties"]["Role"])

    def test_bedrock_is_scoped_to_titan_v2(self, template: Template) -> None:
        resources = []
        for res in template.find_resources("AWS::IAM::Policy").values():
            for stmt in res["Properties"]["PolicyDocument"]["Statement"]:
                if stmt.get("Action") == "bedrock:InvokeModel":
                    resources.append(str(stmt["Resource"]))
        assert any(OsConst.ENTITY_EMBEDDING_MODEL_ID in r for r in resources)
        assert not any("*" in r for r in resources)

    def test_rule_covers_every_lifecycle_event(self, template: Template) -> None:
        rules = template.find_resources(
            "AWS::Events::Rule",
            {
                "Properties": {
                    "EventPattern": {
                        "source": ["media-lake.entities"],
                        "detail-type": [
                            "EntityCreated",
                            "EntityUpdated",
                            "EntityDeleted",
                            "EntityMerged",
                            # Lifecycle, then the purge's completion.
                            "EntityTrashed",
                            "EntityRestored",
                            "EntityPurging",
                            "EntityPurged",
                            # The type's own description is embedded and changes through
                            # a metadata write (the worker ignores the asset scope).
                            "EntityMetadataUpdated",
                            "MetadataAliasUpdated",
                        ],
                    }
                }
            },
        )
        targets = [str(t["Arn"]) for r in rules.values() for t in r["Properties"]["Targets"]]
        assert any("EntitiesEmbedding" in t for t in targets), targets

    def test_worker_carries_the_entities_domain_layer(self, template: Template) -> None:
        """It reads the type catalog and the assembled metadata through the domain
        repository, which exists only at ``/opt/python`` from that layer."""
        _, worker = self._worker(template)
        domain_params = {
            lid
            for lid, param in (template.to_json().get("Parameters") or {}).items()
            if "domain-entities" in str(param.get("Default", ""))
        }
        assert domain_params, "the entities domain layer ARN parameter is missing"
        layers = worker["Properties"].get("Layers") or []
        assert any(
            isinstance(layer, dict) and layer.get("Ref") in domain_params for layer in layers
        )

    def test_consumer_is_bounded(self, template: Template) -> None:
        ceilings = _consumer_ceilings(template, "EntityEmbeddingFn")
        assert ceilings == [10]

    def test_the_api_searches_the_same_index(self, template: Template) -> None:
        assert _api_env(template)["ENTITY_VECTORS_INDEX"] == OsConst.INDEX_ENTITY_VECTORS

    def test_the_api_read_grant_covers_the_vector_index(self, template: Template) -> None:
        patterns = TestOpenSearchIamCoversTheIndexTheLambdaReads._granted_index_patterns(template)
        assert any(fnmatch(f"{OsConst.INDEX_ENTITY_VECTORS}/_search", p) for p in patterns)


class TestVoiceRegistry:
    """the voice registry's route-less cluster index is reachable by the
    entities API, erasure worker and sweeper only, on that index only."""

    @pytest.mark.parametrize(
        ("sid", "actions"),
        [
            (
                "EntitiesVoiceClusterVectors",
                {
                    "s3vectors:QueryVectors",
                    "s3vectors:GetVectors",
                    "s3vectors:PutVectors",
                    "s3vectors:DeleteVectors",
                },
            ),
            (
                "ErasureVoiceClusterVectors",
                {
                    "s3vectors:DeleteVectors",
                    "s3vectors:ListVectors",
                    "s3vectors:GetVectors",
                    "s3vectors:PutVectors",
                },
            ),
            (
                "SweeperVoiceClusterVectors",
                {"s3vectors:DeleteVectors", "s3vectors:GetVectors", "s3vectors:PutVectors"},
            ),
            (
                "IdentityReviewApplyVoiceClusterVectors",
                {
                    "s3vectors:QueryVectors",
                    "s3vectors:GetVectors",
                    "s3vectors:PutVectors",
                    "s3vectors:DeleteVectors",
                },
            ),
        ],
    )
    def test_each_role_holds_exactly_its_cluster_index_actions(self, template, sid, actions):
        statement = _statement(template, sid)
        assert statement is not None, sid
        assert set(_actions(statement)) == actions
        resources = _resources(statement)
        assert len(resources) == 1 and "vec-s3-voice-cluster" in resources[0]

    def test_no_other_statement_names_the_cluster_index(self, template):
        allowed = {
            "EntitiesVoiceClusterVectors",
            "ErasureVoiceClusterVectors",
            "SweeperVoiceClusterVectors",
            "IdentityReviewApplyVoiceClusterVectors",
        }
        for statement in _policy_statements(template):
            if any("vec-s3-voice-cluster" in r for r in _resources(statement)):
                assert statement.get("Sid") in allowed, statement

    def test_the_api_knows_the_cluster_index(self, template):
        assert _api_env(template)["VOICE_CLUSTER_INDEX"] == "vec-s3-voice-cluster"

    def test_the_review_apply_worker_can_merge_voices_and_art(self, template):
        # A merge decided in the identity queue runs voice_registry_ops.merge_clusters
        # (cluster vectors) and merge_key_art (display bucket), like the decide route.
        functions = template.find_resources(
            "AWS::Lambda::Function",
            {"Properties": {"Description": Match.string_like_regexp("Identity Review Apply")}},
        )
        assert len(functions) == 1
        variables = next(iter(functions.values()))["Properties"]["Environment"]["Variables"]
        for name in (
            "S3_VECTOR_BUCKET_NAME",
            "VOICE_CLUSTER_INDEX",
            "VOICE_VECTOR_INDEX",
            "DISPLAY_BUCKET",
        ):
            assert name in variables, name
        art = _statement(template, "IdentityReviewApplyPresentationArt")
        assert art is not None
        assert "s3:DeleteObject" not in _actions(art)
        assert {"s3:GetObject", "s3:PutObject", "s3:PutObjectTagging"} <= set(_actions(art))
        (resource,) = _resources(art)
        assert "/tenant/*" in resource

    def test_a_permanently_deleted_asset_reaches_the_erasure_worker(self, template):
        resources = template.to_json()["Resources"]
        rendered = json.dumps(
            {k: v for k, v in resources.items() if k.startswith("VoiceClusterAssetPurgedRule")}
        )
        assert "AssetPermanentlyDeleted" in rendered and "media-lake.assets" in rendered

    def test_the_registry_full_alarm_exists(self, template):
        template.has_resource_properties(
            "AWS::CloudWatch::Alarm",
            {"MetricName": "VoiceRegistryFull", "Namespace": "MediaLake"},
        )


# ---------------------------------------------------------------------------
# Index Entities worker: parked writes
# ---------------------------------------------------------------------------


class TestIndexEntitiesParkedWrites:
    """A write to a tenant index still provisioning is parked for 24 h, not dead-lettered."""

    @staticmethod
    def _indexer(template: Template) -> tuple[str, dict]:
        matches = {
            lid: res
            for lid, res in template.find_resources("AWS::Lambda::Function").items()
            if "indexentitiesfn" in str(res.get("Properties", {}).get("FunctionName", ""))
        }
        assert len(matches) == 1, list(matches)
        return next(iter(matches.items()))

    @staticmethod
    def _parked_queue(template: Template) -> tuple[str, dict]:
        matches = {
            lid: q
            for lid, q in template.find_resources("AWS::SQS::Queue").items()
            if str(q.get("Properties", {}).get("QueueName", "")).endswith("entities-index-parked")
        }
        assert len(matches) == 1, list(matches)
        return next(iter(matches.items()))

    def test_the_parked_queue_retries_for_24_hours(self, template: Template) -> None:
        _, queue = self._parked_queue(template)
        props = queue["Properties"]
        assert props["VisibilityTimeout"] == 900
        assert props["RedrivePolicy"]["maxReceiveCount"] == 96

    def test_the_indexer_names_its_parked_queue_and_no_index(self, template: Template) -> None:
        queue_id, _ = self._parked_queue(template)
        _, fn = self._indexer(template)
        env = fn["Properties"]["Environment"]["Variables"]
        assert env["PARKED_WRITES_QUEUE_URL"] == {"Ref": queue_id}
        assert "INDEX_NAME" not in env

    def test_the_indexer_consumes_its_parked_queue(self, template: Template) -> None:
        queue_id, _ = self._parked_queue(template)
        fn_id, _ = self._indexer(template)
        mappings = template.find_resources("AWS::Lambda::EventSourceMapping")
        sources = {
            str(m["Properties"]["EventSourceArn"])
            for m in mappings.values()
            if m["Properties"].get("FunctionName", {}).get("Ref") == fn_id
        }
        assert any(queue_id in arn for arn in sources), sources

    def test_the_indexer_may_announce_documents_on_the_app_bus(self, template: Template) -> None:
        """DocumentIndexed / DocumentDeleted are published by the indexer itself."""
        _, fn = self._indexer(template)
        # The worker runs as an imported role, so its grants land on that role's policy.
        role = json.dumps(fn["Properties"]["Role"])
        statements = []
        for res in template.find_resources("AWS::IAM::Policy").values():
            roles = res["Properties"].get("Roles", [])
            if roles and all(json.dumps(r) in role or str(r.get("Ref")) in role for r in roles):
                statements += res["Properties"]["PolicyDocument"]["Statement"]
        assert any("events:PutEvents" in json.dumps(s.get("Action")) for s in statements)


class TestReadPlaneCallsTheAssetsSnapshotRoute:
    def test_execute_api_grant_names_the_link_snapshot_route(self, template: Template) -> None:
        granted: list[str] = []
        for policy in template.find_resources("AWS::IAM::Policy").values():
            for stmt in policy["Properties"]["PolicyDocument"]["Statement"]:
                if stmt.get("Action") != "execute-api:Invoke":
                    continue
                resources = stmt["Resource"]
                for res in resources if isinstance(resources, list) else [resources]:
                    granted.append(str(res))
        assert any("*/*/GET/v1/assets/*/link-snapshot" in r for r in granted), granted


class TestVerificationInvokeGrants:
    """The execution verifier's grant names real routes, in stage/METHOD/path form."""

    def _invoke_resources(self) -> list[str]:
        template = _create_stack()
        out: list[str] = []
        for pol in template.find_resources("AWS::IAM::Policy").values():
            for stmt in pol["Properties"]["PolicyDocument"]["Statement"]:
                if "execute-api:Invoke" in _actions(stmt):
                    out.extend(_resources(stmt))
        return out

    def test_no_grant_for_the_nonexistent_agents_verification_route(self):
        assert not any("agents/invocations" in r for r in self._invoke_resources())

    def test_node_run_verification_grant_uses_the_stage_then_method_form(self):
        resources = self._invoke_resources()
        assert any(r.endswith(":*/v1/GET/pipelines/node-runs/*") for r in resources), resources
