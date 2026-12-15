"""CDK assertion tests for NodesServiceStack.

Tests that the NodesServiceStack correctly:
- Creates Lambda functions with Python 3.13 runtime and ARM64 architecture
- Creates DynamoDB table with PK/SK key schema
- Grants DynamoDB read access to API Lambda and read/write to Seeder
- Registers API Gateway routes under /nodes
- Grants EventBridge PutEvents permission to Seeder Lambda
- Creates a Custom Resource for the catalog seeder

"""

import json

import pytest
from aws_cdk import App, Environment
from aws_cdk.assertions import Match, Template

from stacks.core_stack import CoreStack, CoreStackProps
from stacks.nodes_service_stack import NodesServiceStack, NodesServiceStackProps


def _create_stack(
    environment: str = "dev",
    resource_prefix: str = "mlake",
) -> Template:
    app = App()
    env = Environment(account="123456789012", region="us-east-1")
    CoreStack(
        app,
        f"Core-{environment}",
        props=CoreStackProps(
            environment=environment,
            resource_prefix=resource_prefix,
        ),
        env=env,
    )
    stack = NodesServiceStack(
        app,
        f"Nodes-{environment}",
        props=NodesServiceStackProps(
            environment=environment,
            resource_prefix=resource_prefix,
            event_bus_name=f"{resource_prefix}-{environment}-events",
        ),
        env=env,
    )
    return Template.from_stack(stack)


@pytest.fixture(scope="module")
def template():
    """Module-scoped fixture: synthesize the stack once for all tests."""
    return _create_stack()


class TestLambdaCreation:
    """Lambda creation with Python 3.13 and ARM64."""

    def test_at_least_one_lambda_exists(self, template):
        """Stack creates at least one Lambda function (API + Seeder)."""

        resources = template.find_resources("AWS::Lambda::Function")
        app_lambdas = [
            lid
            for lid, res in resources.items()
            if "Custom" not in lid
            and "LogRetention" not in lid
            and "Provider" not in lid
            and "DeployFn" not in lid
        ]
        assert len(app_lambdas) >= 1

    def test_lambda_has_python_313_runtime(self, template):
        """At least one Lambda uses Python 3.13 runtime."""

        template.has_resource_properties(
            "AWS::Lambda::Function",
            {"Runtime": "python3.13"},
        )

    def test_lambda_has_arm64_architecture(self, template):
        """At least one Lambda uses ARM64 architecture."""

        template.has_resource_properties(
            "AWS::Lambda::Function",
            {"Architectures": ["arm64"]},
        )


class TestDynamoDBTable:
    """DynamoDB table with PK/SK key schema."""

    def test_dynamodb_table_created(self, template):
        """Stack creates a DynamoDB table."""

        template.resource_count_is("AWS::DynamoDB::GlobalTable", 1)

    def test_table_has_pk_sk_key_schema(self, template):
        """DynamoDB table has PK (HASH) and SK (RANGE) key schema."""

        template.has_resource_properties(
            "AWS::DynamoDB::GlobalTable",
            {
                "KeySchema": [
                    {"AttributeName": "PK", "KeyType": "HASH"},
                    {"AttributeName": "SK", "KeyType": "RANGE"},
                ],
            },
        )


class TestDynamoDBPermissions:
    """DynamoDB read for API Lambda, read/write for Seeder."""

    def test_dynamodb_read_access_granted(self, template):
        """IAM policy grants DynamoDB read access (for API Lambda)."""

        # Both API and Seeder share the OpenSearch FGAC role. The read grant
        # (grant_read_data) produces a statement with read-only actions.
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

    def test_dynamodb_write_access_granted(self, template):
        """IAM policy grants DynamoDB write access (for Seeder Lambda)."""

        # The read-write grant (grant_read_write_data) produces a statement
        # that includes both read and write DynamoDB actions.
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
                                            "dynamodb:PutItem",
                                            "dynamodb:UpdateItem",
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


class TestApiGatewayRoutes:
    """API Gateway routes registered under /nodes."""

    def test_api_gateway_resource_for_nodes(self, template):
        """Stack creates an API Gateway resource for /nodes path."""

        template.has_resource_properties(
            "AWS::ApiGateway::Resource",
            {"PathPart": "nodes"},
        )

    def test_api_deployment_trigger_exists(self, template):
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


class TestEventBridgePermissions:
    """Seeder Lambda has PutEvents permission."""

    def test_eventbridge_put_events_permission(self, template):
        """IAM policy grants events:PutEvents permission."""

        template.has_resource_properties(
            "AWS::IAM::Policy",
            {
                "PolicyDocument": {
                    "Statement": Match.array_with(
                        [
                            Match.object_like(
                                {
                                    "Action": "events:PutEvents",
                                    "Effect": "Allow",
                                }
                            )
                        ]
                    )
                }
            },
        )


class TestFieldOptionReads:
    """The nodes API reads its pickers' options on its own identity (SigV4)."""

    def test_the_queue_picker_can_read_the_review_queues(self, template):
        statements = [
            statement
            for policy in template.find_resources("AWS::IAM::Policy").values()
            for statement in policy["Properties"]["PolicyDocument"]["Statement"]
            if statement.get("Action") == "execute-api:Invoke"
        ]
        resources = json.dumps([s["Resource"] for s in statements])
        assert "/v1/GET/reviews/queues" in resources
        # A read of the queue list only: no single review, no write.
        assert "/v1/GET/reviews/*" not in resources and "POST/reviews" not in resources


class TestSeederSSMPermissions:
    """Seeder Lambda can read artifact-s3-key SSM parameters written by the
    pipeline-nodes CodeBuild project.

    Without this permission the seeder fails on every manifest with an
    ``AccessDeniedException`` and the OpenSearch ``nodes`` index is never
    created, causing ``GET /nodes`` to return 500.

    The SSM path shape is
    ``/{resource_prefix}-{environment}/pipeline-nodes/{node_id}/{version}/artifact-s3-key``
    (writer: pipeline-nodes CodeBuild project). The seeder's IAM scope MUST
    use the same ``pipeline-nodes/`` prefix so reads on the reader side
    succeed — the old ``nodes/`` prefix would produce AccessDenied after the
    writer/reader parity fix.
    """

    def test_ssm_get_parameter_permission_on_pipeline_nodes_artifact_keys(self, template):
        """IAM policy grants ssm:GetParameter on the pipeline-nodes artifact-s3-key path."""
        import json

        policies = template.find_resources("AWS::IAM::Policy")
        needle = "/pipeline-nodes/*/*/artifact-s3-key"

        matched = False
        for policy in policies.values():
            statements = policy["Properties"]["PolicyDocument"]["Statement"]
            for statement in statements:
                actions = statement.get("Action")
                action_list = actions if isinstance(actions, list) else [actions]
                if "ssm:GetParameter" not in action_list:
                    continue
                if statement.get("Effect") != "Allow":
                    continue
                # Resource is an Fn::Join; serialize and substring-match.
                if needle in json.dumps(statement.get("Resource")):
                    matched = True
                    break
            if matched:
                break

        assert matched, (
            f"Expected an IAM policy with ssm:GetParameter on a resource containing "
            f"'{needle}' but none was found."
        )

    def test_ssm_get_parameter_permission_on_the_node_attachable_layer_allowlist(self, template):
        """The seeder must also read the node-attachable layer ALLOWLIST.

        ``_validate_layer_declarations`` reads
        ``/{prefix}/{env}/layers/node-attachable`` for any node whose manifest declares
        layers, and membership is checked in the seeder precisely because the domain model
        (Lambda code, no ``infra.constants``) cannot reach SSM.

        Omitting this grant is a partial-catalog failure rather than an obvious one: nodes
        declaring no layers seed fine, so the catalog comes up looking healthy while exactly
        the layer-declaring nodes are missing. Found on the first real deploy — 4 of 61
        absent, including ``extract-frames``, without which the shot-detection pipeline
        cannot be instantiated.
        """
        import json

        policies = template.find_resources("AWS::IAM::Policy")
        needle = "/layers/node-attachable"

        for policy in policies.values():
            for statement in policy["Properties"]["PolicyDocument"]["Statement"]:
                actions = statement.get("Action")
                action_list = actions if isinstance(actions, list) else [actions]
                if "ssm:GetParameter" not in action_list:
                    continue
                if statement.get("Effect") != "Allow":
                    continue
                if needle in json.dumps(statement.get("Resource")):
                    return

        raise AssertionError(
            f"no ssm:GetParameter grant covers a resource containing '{needle}'; "
            "every layer-declaring node will fail to seed with AccessDenied"
        )

    def test_no_seeder_policy_retains_old_nodes_prefix(self, template):
        """Regression guard: no IAM policy statement may reference the old
        ``/nodes/*/*/artifact-s3-key`` prefix.

        Catches future reverts of Task 3.1/3.2 that would re-introduce the
        writer/reader parity bug (Defect 3 in requirements.md).
        """
        import json

        policies = template.find_resources("AWS::IAM::Policy")
        old_needle = "/nodes/*/*/artifact-s3-key"

        offenders: list[tuple[str, str]] = []
        for logical_id, policy in policies.items():
            serialized = json.dumps(policy["Properties"]["PolicyDocument"])
            if old_needle in serialized:
                offenders.append((logical_id, serialized))

        assert not offenders, (
            f"Found IAM policy statement(s) still referencing the old "
            f"'{old_needle}' prefix (should be '/pipeline-nodes/*/*/artifact-s3-key'): "
            f"{[lid for lid, _ in offenders]}"
        )


class TestCustomResource:
    """Custom Resource exists for the catalog seeder."""

    def test_custom_resource_exists(self, template):
        """Stack creates a CloudFormation Custom Resource for the seeder."""

        # The seeder CR has NodesTableName property
        template.has_resource_properties(
            "AWS::CloudFormation::CustomResource",
            Match.object_like(
                {
                    "NodesTableName": Match.any_value(),
                    "Environment": "dev",
                }
            ),
        )

    def test_the_seeder_gets_lambdas_full_fifteen_minutes(self, template):
        """A re-seed of every node version outran the 5-minute default under load.

        On a dev environment it took 210-230 s quiet and ~510 s with a few hundred pipelines running, so
        the custom resource timed out, NodesServiceStack rolled back, and the rollback's own
        re-seed timed out too: the account could not deploy until the timeout was raised.
        """
        template.has_resource_properties(
            "AWS::Lambda::Function",
            Match.object_like(
                {
                    "FunctionName": Match.string_like_regexp("nodes-catalog-seeder$"),
                    "Timeout": 900,
                }
            ),
        )

    def test_seeder_log_group_exists(self, template):
        """Stack creates a log group for the seeder Lambda."""

        template.has_resource_properties(
            "AWS::Logs::LogGroup",
            {
                "LogGroupName": Match.string_like_regexp(r".*nodes-catalog-seeder.*"),
            },
        )


class TestSSMOnlyReferences:
    """Test no direct cross-stack references (SSM only)."""

    def test_no_cfn_imports(self, template):
        """Stack does not use Fn::ImportValue (no direct cross-stack refs)."""

        template_json = template.to_json()
        _assert_no_import_value(template_json)


def _assert_no_import_value(obj, path=""):
    """Recursively check that no Fn::ImportValue exists in the template."""
    if isinstance(obj, dict):
        assert "Fn::ImportValue" not in obj, (
            f"Found Fn::ImportValue at {path} — use SSM Parameter Store instead"
        )
        for key, value in obj.items():
            _assert_no_import_value(value, f"{path}.{key}")
    elif isinstance(obj, list):
        for i, item in enumerate(obj):
            _assert_no_import_value(item, f"{path}[{i}]")


class TestPresetSearchIndexer:
    """The nodes table streams preset rows into the ``nodes-presets`` index.

    Streams rather than in-route indexing: a synchronous index would couple "save as
    preset" to OpenSearch availability and fail either by erroring after the preset
    is already saved, or by succeeding with the preset invisible in the library.
    """

    def test_the_nodes_table_has_a_stream(self, template):
        template.has_resource_properties(
            "AWS::DynamoDB::GlobalTable",
            {"StreamSpecification": Match.object_like({"StreamViewType": "NEW_AND_OLD_IMAGES"})},
        )

    def test_the_indexer_lambda_exists(self, template):
        template.has_resource_properties(
            "AWS::Lambda::Function",
            Match.object_like(
                {"FunctionName": Match.string_like_regexp(r".*nodes-preset-search-indexer.*")}
            ),
        )

    def test_the_indexer_consumes_the_stream_with_partial_batch_reporting(self, template):
        """Without ``FunctionResponseTypes`` the handler's per-record failure report
        is ignored and one bad row fails — and therefore discards — the batch."""
        template.has_resource_properties(
            "AWS::Lambda::EventSourceMapping",
            Match.object_like(
                {
                    "FunctionResponseTypes": ["ReportBatchItemFailures"],
                    "BisectBatchOnFunctionError": True,
                }
            ),
        )

    def test_the_stream_mapping_has_a_dead_letter_destination(self, template):
        """A stream mapping with retries and no ``on_failure`` DROPS the batch once
        they are exhausted: nothing holds it, nothing alarms, and the records age out
        of the 24h stream unrecoverably."""
        mappings = template.find_resources("AWS::Lambda::EventSourceMapping")
        preset_mappings = [
            props
            for props in mappings.values()
            if "DestinationConfig" in props.get("Properties", {})
        ]
        assert preset_mappings, "the preset indexer stream mapping has no DLQ destination"


class TestPresetsParticipateInTheContentHash:
    """A preset edit must re-run the seeder.

    ``ContentHash`` is the ONLY thing that makes the catalog seeder custom resource
    receive an Update, and presets are seeded by that same resource. If preset files
    were not hashed, adding a preset — or bumping an existing one's immutable
    version — would deploy the files to S3 and then never re-run the seeder, so the
    registry would keep serving the previous preset set while the deploy reported
    success. That is the same silent-staleness class the per-node manifest hashing
    was added to close.

    These assert the PROPERTY (a preset file changes the hash) rather than a
    hardcoded digest, which would have to be updated by hand on every preset edit
    and would therefore be deleted the first time it was inconvenient.
    """

    @staticmethod
    def _hash_over(files: dict[str, bytes]) -> str:
        """The stack's own hashing rule over a synthetic source tree."""
        import pathlib
        import tempfile

        from stacks.nodes_service_stack import catalog_content_hash

        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            for rel, body in files.items():
                path = root / rel
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(body)
            return catalog_content_hash(root, root / "_no_blocks")

    _BASE = {
        "mediaconvert-submit/README.md": b"# MediaConvert Submit\n",
        "mediaconvert-submit/2.2.0/node-manifest.json": b'{"node_id": "mediaconvert-submit"}',
        "mediaconvert-submit/2.2.0/release.json": b'{"released_at": "2026-09-01"}',
        "mediaconvert-submit/2.2.0/presets/web-proxy.json": b'{"preset_id": "web-proxy"}',
    }

    def test_editing_the_artifact_readme_changes_the_hash(self):
        """The seeder stamps the README onto the NODE# item (R7), so it is a catalog
        input: an edit that never reached the catalog would leave the node page stale."""
        changed = {
            **self._BASE,
            "mediaconvert-submit/README.md": b"# MediaConvert Submit\n\nNew.\n",
        }
        assert self._hash_over(self._BASE) != self._hash_over(changed)

    def test_editing_a_release_record_changes_the_hash(self):
        """``release.json`` (the synth-time conversion of release.yaml) carries
        released_at / change_kind onto the version row (R2)."""
        changed = {
            **self._BASE,
            "mediaconvert-submit/2.2.0/release.json": b'{"released_at": "2026-09-02"}',
        }
        assert self._hash_over(self._BASE) != self._hash_over(changed)

    def test_editing_a_preset_body_changes_the_hash(self):
        changed = {
            **self._BASE,
            "mediaconvert-submit/2.2.0/presets/web-proxy.json": b'{"preset_id": "web-proxy", "version": "1.1.0"}',
        }
        assert self._hash_over(self._BASE) != self._hash_over(changed)

    def test_editing_a_locale_file_changes_the_hash(self):
        """The seeder stores a version's locales/<locale>.json (R46)."""
        base = {**self._BASE, "mediaconvert-submit/2.2.0/locales/fr.json": b'{"title": "A"}'}
        changed = {**self._BASE, "mediaconvert-submit/2.2.0/locales/fr.json": b'{"title": "B"}'}
        assert self._hash_over(base) != self._hash_over(changed)
        assert self._hash_over(self._BASE) != self._hash_over(base)

    def test_editing_a_block_locale_file_changes_the_hash(self):
        """The seeder stores a block's newest locales/fr.json on its row."""
        import pathlib
        import tempfile

        from stacks.nodes_service_stack import catalog_content_hash

        def digest(text: bytes) -> str:
            with tempfile.TemporaryDirectory() as tmp:
                root = pathlib.Path(tmp)
                blocks = root / "_blocks"
                path = blocks / "b" / "1.0.0" / "locales" / "fr.json"
                path.parent.mkdir(parents=True)
                path.write_bytes(text)
                return catalog_content_hash(root / "nodes", blocks)

        assert digest(b'{"name": "A"}') != digest(b'{"name": "B"}')

    def test_editing_a_readme_translation_changes_the_hash(self):
        """The seeder stamps README.<locale>.md onto the NODE# record (R47)."""
        base = {**self._BASE, "mediaconvert-submit/README.fr.md": b"# A\n"}
        changed = {**self._BASE, "mediaconvert-submit/README.fr.md": b"# B\n"}
        assert self._hash_over(base) != self._hash_over(changed)

    def test_adding_a_preset_changes_the_hash(self):
        added = {**self._BASE, "mediaconvert-submit/2.2.0/presets/archive.json": b'{"a": 1}'}
        assert self._hash_over(self._BASE) != self._hash_over(added)

    def test_removing_a_preset_changes_the_hash(self):
        removed = {k: v for k, v in self._BASE.items() if "presets/" not in k}
        assert self._hash_over(self._BASE) != self._hash_over(removed)

    def test_renaming_a_preset_changes_the_hash_even_with_identical_bytes(self):
        # The relative PATH is hashed as well as the body, which is what makes a
        # pure rename visible. Without it, moving a preset between node versions
        # would not re-run the seeder.
        renamed = {
            "mediaconvert-submit/README.md": self._BASE["mediaconvert-submit/README.md"],
            "mediaconvert-submit/2.2.0/release.json": self._BASE[
                "mediaconvert-submit/2.2.0/release.json"
            ],
            "mediaconvert-submit/2.2.0/node-manifest.json": self._BASE[
                "mediaconvert-submit/2.2.0/node-manifest.json"
            ],
            "mediaconvert-submit/2.1.0/presets/web-proxy.json": b'{"preset_id": "web-proxy"}',
        }
        assert self._hash_over(self._BASE) != self._hash_over(renamed)

    def test_the_hash_is_stable_for_unchanged_inputs(self):
        # Otherwise every deploy re-runs the seeder, which is the opposite failure:
        # a force-reseed on every unrelated stack change.
        assert self._hash_over(self._BASE) == self._hash_over(self._BASE)

    def test_the_real_stack_hashes_the_shipped_presets(self):
        """The rule above is only useful if the real stack applies it to real files.

        Asserts against the source tree rather than the transcription: shipped
        presets exist at the glob the stack uses, so the loop is not scanning an
        empty set.
        """
        import pathlib

        repo_root = pathlib.Path(__file__).resolve().parents[2].parent
        extensions = repo_root / "extensions" / "nodes"
        shipped = sorted(extensions.glob("*/*/presets/*.json"))
        assert shipped, f"no shipped presets found under {extensions} — the glob is stale"

    def test_the_custom_resource_carries_a_content_hash(self, template):
        """The hash has to reach the resource, or computing it changes nothing."""
        resources = template.find_resources("AWS::CloudFormation::CustomResource")
        hashes = [
            props
            for resource in resources.values()
            if (props := resource.get("Properties", {}).get("ContentHash"))
        ]
        assert hashes, "no custom resource carries a ContentHash property"


class TestReleaseJsonStaging:
    def test_orphaned_release_json_is_removed_and_declared_ones_written(self, tmp_path) -> None:
        """release.json is git-ignored; one whose release.yaml is gone must not survive."""
        from stacks.nodes_service_stack import _stage_release_json

        live = tmp_path / "alpha" / "1.0.0"
        live.mkdir(parents=True)
        (live / "release.yaml").write_text(
            "api_version: medialake.release/v1\nreleased_at: 2026-09-19\nchange_kind: feature\nnotes: n\n"
        )
        gone = tmp_path / "alpha" / "0.9.0"
        gone.mkdir(parents=True)
        (gone / "release.json").write_text("{}")

        assert _stage_release_json(tmp_path) == 1
        assert (live / "release.json").is_file()
        assert not (gone / "release.json").exists()

    def test_retired_yaml_is_staged_as_json_and_removed_with_its_source(self, tmp_path):
        """The seeder reads retired.json (no yaml in its runtime); a deleted list must
        not leave yesterday's JSON retiring versions."""
        import json

        from stacks.nodes_service_stack import _stage_retired_json

        (tmp_path / "retired.yaml").write_text(
            "nodes:\n  alpha:\n    since: 2026-11-17\n    versions: [1.0.0]\n"
            "    replacement: 1.0.1\n    reason: gone\n"
        )
        assert _stage_retired_json(tmp_path) is True
        staged = json.loads((tmp_path / "retired.json").read_text())
        assert staged["nodes"]["alpha"]["versions"] == ["1.0.0"]
        assert staged["nodes"]["alpha"]["replacement"] == "1.0.1"
        assert staged["nodes"]["alpha"]["since"] == "2026-11-17"

        (tmp_path / "retired.yaml").unlink()
        assert _stage_retired_json(tmp_path) is False
        assert not (tmp_path / "retired.json").exists()


class TestContentDeploymentsKeepAnOldDestination:
    def test_no_content_deployment_removes_a_destination_it_moved_away_from(self, template):
        """``RetainOnDelete: false`` makes the handler ``s3 rm`` the old destination on a move.

        The handler's role reaches only ``nodes-content/`` in the artifacts bucket. The
        content used to live in the stack's own bucket, so that removal was denied and
        failed the update of a deployed stack, and then its rollback.
        """
        deployments = template.find_resources("Custom::CDKBucketDeployment")
        assert len(deployments) == 2
        for logical_id, resource in deployments.items():
            assert resource["Properties"]["RetainOnDelete"] is True, logical_id
            assert resource["Properties"]["Prune"] is True, logical_id
