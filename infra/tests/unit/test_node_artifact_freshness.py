"""A service stack refuses a Node.js artifact built from other source (test deployment, 2026-11-20).

ModelsServiceStack was deployed a day after the caller-proof change, but NodeBuildStack
was not, so models-api ran the previous build and every prompt-bound model call was
refused by the authorizer ("Service call sent no caller proof").
"""

from __future__ import annotations

import json
from pathlib import Path

from aws_cdk import App, Environment, RemovalPolicy, Stack
from aws_cdk import aws_s3 as s3
from aws_cdk.assertions import Template

from constants import NodeLambdaBuild
from constructs.compute.node_artifact_digest import node_service_source_digest
from stacks.node_build_stack import NodeBuildStack, NodeBuildStackProps, NodeLambdaBuildDef

REPO = Path(__file__).resolve().parents[3]


def _tree(root: Path) -> None:
    (root / "backend/src/models/api").mkdir(parents=True)
    (root / "backend/src/models/api/index.ts").write_text("export const a = 1;\n")
    (root / "backend/src/models/node_modules/x").mkdir(parents=True)
    (root / "backend/src/models/node_modules/x/i.js").write_text("ignored")
    (root / "backend/src/shared-node/utilities").mkdir(parents=True)
    (root / "backend/src/shared-node/utilities/u.ts").write_text("export const u = 1;\n")


class TestDigest:
    def test_changes_with_service_or_shared_source_not_node_modules(self, tmp_path):
        _tree(tmp_path)
        first = node_service_source_digest.__wrapped__("backend/src/models", tmp_path)
        (tmp_path / "backend/src/models/node_modules/x/i.js").write_text("changed")
        assert node_service_source_digest.__wrapped__("backend/src/models", tmp_path) == first
        (tmp_path / "backend/src/shared-node/utilities/u.ts").write_text("export const u = 2;\n")
        second = node_service_source_digest.__wrapped__("backend/src/models", tmp_path)
        assert second != first
        (tmp_path / "backend/src/models/api/index.ts").write_text("export const a = 2;\n")
        assert node_service_source_digest.__wrapped__("backend/src/models", tmp_path) != second

    def test_the_real_models_source_digests(self):
        assert node_service_source_digest("backend/src/models").startswith("sha256:")


class TestNodeBuildStack:
    def test_seeds_a_source_digest_parameter_per_function(self):
        app = App()
        env = Environment(account="123456789012", region="us-east-1")
        bucket = s3.Bucket(Stack(app, "H", env=env), "B")
        stack = NodeBuildStack(
            app,
            "N",
            props=NodeBuildStackProps(
                environment="dev",
                resource_prefix="mlake",
                artifact_bucket=bucket,
                removal_policy=RemovalPolicy.DESTROY,
                trigger_builds=False,
                lambda_builds=[
                    NodeLambdaBuildDef("models", "models-api", "backend/src/models", "api/index")
                ],
            ),
            env=env,
        )
        Template.from_stack(stack).has_resource_properties(
            "AWS::SSM::Parameter",
            {
                "Name": NodeLambdaBuild.SSMPaths.source_digest(
                    "mlake", "dev", "models", "models-api"
                ),
                "Value": "not-built",
            },
        )

    def test_the_build_gets_each_digest_and_the_tracked_manifest_does_not(self):
        app = App()
        env = Environment(account="123456789012", region="us-east-1")
        bucket = s3.Bucket(Stack(app, "H", env=env), "B")
        stack = NodeBuildStack(
            app,
            "N",
            props=NodeBuildStackProps(
                environment="dev",
                resource_prefix="mlake",
                artifact_bucket=bucket,
                removal_policy=RemovalPolicy.DESTROY,
                trigger_builds=False,
                lambda_builds=[
                    NodeLambdaBuildDef("models", "models-api", "backend/src/models", "api/index")
                ],
            ),
            env=env,
        )
        assert stack.source_digests() == {
            "models/models-api": node_service_source_digest("backend/src/models")
        }
        assert "sourceDigest" not in json.dumps(stack._manifest)

    def test_the_build_writes_the_digest_after_the_artifact_key(self):
        spec = (REPO / "layers/build_config/buildspec-node-lambda.yml").read_text()
        key = spec.index('--name "$SSM_BASE/s3-key"')
        digest = spec.index('--name "$SSM_BASE/source-digest"')
        assert digest > key
        assert "SOURCE_DIGESTS" in spec and '"$SERVICE/$FUNC_NAME"' in spec


class TestModelsStackRule:
    def test_refuses_a_stale_artifact(self):
        from tests.stacks.test_models_service_stack import _create_stack

        template = _create_stack().to_json()
        rule = template["Rules"]["ModelsArtifactIsCurrent"]["Assertions"][0]
        assert "NodeBuildStack first" in rule["AssertDescription"]
        assert node_service_source_digest("backend/src/models") in str(rule["Assert"])
        param = template["Parameters"]["ModelsArtifactSourceDigest"]
        assert param["Default"] == NodeLambdaBuild.SSMPaths.source_digest(
            "mlake", "dev", "models", "models-api"
        )
