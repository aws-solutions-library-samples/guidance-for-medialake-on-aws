"""CDK assertions for the Models Service's media-embedding wiring.

Embedding models are runtime models now: the function is the routed Deployment's
``live`` alias, read from the runtime table, and the invoke grant is the runtime
namespace's (``test_models_service_pipeline_cmk.py``). What this file pins is what is
left of the old wiring and must stay narrow:

**No per-model wiring.** No ``ONNX_FUNCTION_ARNS`` map, no ``ONNX_MODEL_CATALOG`` and no
``AUDIO_MODEL_CATALOG`` on any function, and no invoke grant that lists one function.

**The API role gets `s3:PutObject` and NOT `s3:GetObject` on frames.** The route writes
spilled manifests; the FRAMES are read by the model function's own role under its own
grant. That separation is what makes the reference check in `media-embedding.ts` the
real boundary rather than a formality.

"""

from __future__ import annotations

import json

import pytest
from aws_cdk import App, Environment
from aws_cdk import aws_s3 as s3
from aws_cdk.assertions import Template

from stacks.core_stack import CoreStack, CoreStackProps
from stacks.models_service_stack import ModelsServiceStack, ModelsServiceStackProps

RETIRED_ENV = ("ONNX_FUNCTION_ARNS", "ONNX_MODEL_CATALOG", "AUDIO_MODEL_CATALOG")


def _synth() -> Template:
    app = App()
    env = Environment(account="123456789012", region="us-east-1")
    CoreStack(
        app,
        "Core-dev",
        props=CoreStackProps(environment="dev", resource_prefix="mlake"),
        env=env,
    )
    stack = ModelsServiceStack(
        app,
        "Models-dev",
        props=ModelsServiceStackProps(
            environment="dev",
            resource_prefix="mlake",
            event_bus_name="mlake-dev-events",
            pipeline_bucket=s3.Bucket.from_bucket_name(
                _Scope(app), "PipelineBucket", "mlake-dev-pipeline"
            ),
        ),
        env=env,
    )
    return Template.from_stack(stack)


class _Scope:
    """Minimal scope for importing a bucket outside a stack.

    ``Bucket.from_bucket_name`` needs a construct scope, and using the stack under
    test would make the imported bucket a child of it — which is fine at runtime but
    puts a construct in the template that the real wiring (where the bucket comes from
    DataPlaneStack) would not have.
    """

    def __new__(cls, app: App):  # noqa: D102 — see class docstring
        from aws_cdk import Stack

        return Stack(app, "BucketHolder")


@pytest.fixture(scope="module")
def wired() -> Template:
    return _synth()


def _statements(template: Template) -> list[dict]:
    statements: list[dict] = []
    for policy in template.find_resources("AWS::IAM::Policy").values():
        statements.extend(policy["Properties"]["PolicyDocument"]["Statement"])
    return statements


def _api_role_statements(template: Template) -> list[dict]:
    """Statements on the policies attached to the models-api Lambda's role, and no others."""
    statements: list[dict] = []
    for policy in template.find_resources("AWS::IAM::Policy").values():
        if "ModelsApi" in json.dumps(policy["Properties"].get("Roles", [])):
            statements.extend(policy["Properties"]["PolicyDocument"]["Statement"])
    return statements


def _api_env(template: Template) -> dict:
    for fn in template.find_resources("AWS::Lambda::Function").values():
        if fn["Properties"].get("FunctionName") == "mlake-dev-models-api":
            return fn["Properties"].get("Environment", {}).get("Variables", {})
    return {}


class TestNoPerModelWiringRemains:
    def test_no_function_carries_a_model_map_or_catalog(self, wired: Template) -> None:
        for fn in wired.find_resources("AWS::Lambda::Function").values():
            env = fn["Properties"].get("Environment", {}).get("Variables", {})
            assert not set(env) & set(RETIRED_ENV), sorted(set(env) & set(RETIRED_ENV))

    def test_the_api_lambda_has_the_frame_bucket(self, wired: Template) -> None:
        assert _api_env(wired).get("PIPELINE_BUCKET")
        assert _api_env(wired).get("DERIVED_BUCKET")

    def test_every_invoke_grant_is_the_runtime_live_alias_namespace(self, wired: Template) -> None:
        invokes = [
            stmt
            for stmt in _statements(wired)
            if "lambda:InvokeFunction" in str(stmt.get("Action"))
        ]
        assert invokes
        for stmt in invokes:
            rendered = json.dumps(stmt.get("Resource"))
            assert stmt.get("Resource") != "*"
            if "model-" in rendered:
                assert "mlake-dev-model-*:live" in rendered, rendered

    def test_the_internal_provider_is_always_seeded(self, wired: Template) -> None:
        (seed,) = [
            r
            for r in wired.find_resources("AWS::CloudFormation::CustomResource").values()
            if "SeedInternalProvider" in r["Properties"]
        ] or [
            r
            for r in wired.to_json()["Resources"].values()
            if "SeedInternalProvider" in r.get("Properties", {})
        ]
        assert seed["Properties"]["SeedInternalProvider"] == "true"


class TestTheGrantsAreNarrow:
    def test_the_manifest_write_is_scoped_to_the_embeddings_prefix(self, wired: Template) -> None:
        put = [stmt for stmt in _statements(wired) if "s3:PutObject" in str(stmt.get("Action"))]
        assert put, "no s3:PutObject statement found"
        assert "tenants/*/embeddings/*" in str(put)

    def test_the_api_role_gets_no_read_on_the_pipeline_bucket(self, wired: Template) -> None:
        """The frames are read by the INFERENCE FUNCTION's role under its own grant.
        If the API role could read them too, the reference check would only be
        stopping it from asking someone else to do what it could do itself.

        Only the API role's statements are checked. The async worker is allowed to read
        ``audio-models/audioshake/*`` on this bucket, because the AudioShake I/O path
        presigns from it (see test_models_service_audioshake_io.py). Checking every role
        would make this test about that grant too.

        The API role does read the runtime-model RESULT prefixes
        (``{audio-models,models-io}/*/async-{output,failure}/*``), which hold
        model outputs and never frames. A GetObject is allowed only when every resource
        it names is one of those.
        """
        api_pipeline_statements = [
            stmt
            for stmt in _api_role_statements(wired)
            if "mlake-dev-pipeline" in str(stmt.get("Resource"))
        ]
        # The API role does hold the spill grant on this bucket. Requiring it here keeps
        # the role filter from matching nothing and passing without checking anything.
        assert api_pipeline_statements, "found no API-role statement on the pipeline bucket"
        result_suffixes = ("/async-output/*", "/async-failure/*")
        result_roots = ("/audio-models/*/", "/models-io/*/")
        for stmt in api_pipeline_statements:
            actions = str(stmt.get("Action"))
            assert "s3:*" not in actions
            if stmt.get("Sid") == "ModelsAsyncOutputObjects":
                # The API's own prefix: model output and offloaded job payloads, never frames.
                assert str(stmt["Resource"]).endswith("/models/*")
                continue
            if "s3:GetObject" not in actions:
                continue
            resources = stmt.get("Resource")
            resources = resources if isinstance(resources, list) else [resources]
            for resource in map(str, resources):
                assert resource.endswith(result_suffixes) and any(
                    root in resource for root in result_roots
                ), f"the API role can read {resource!r} on the pipeline bucket"
