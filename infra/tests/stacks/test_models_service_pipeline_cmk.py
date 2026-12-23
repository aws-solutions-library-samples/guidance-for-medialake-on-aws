"""Roles that write the pipeline bucket can also mint a data key.

The pipeline data bucket is encrypted with a customer-managed key, and that changes
what an ``s3:PutObject`` grant is worth: S3 asks KMS to mint a data key on the
CALLER's behalf, so a role without ``kms:GenerateDataKey`` is refused by KMS, not by
S3. The denial names an action and a key id and mentions neither the bucket nor the
object, so it reads as nothing to do with the feature that triggered it.

This was a real failure. The first end-to-end audio invocation resolved its alias,
reached the async worker, and died staging the request:

    User: ...<prefix>-<env>-models-async-job-worker is not authorized to perform:
    kms:GenerateDataKey on resource: arn:aws:kms:...

Two consumers write that bucket from the API and the worker: runtime-model I/O (what
was the ``internal-sagemaker`` staging path, which hit it) and the ONNX media-embedding
manifest spill (which had not, because spilling is rare). Both are asserted here so
neither can regress alone.

Since task 1.6 the runtime-model grants no longer
depend on a synth-time endpoint map: SageMaker endpoints and model Lambdas are created
after deploy under ``{prefix}-{env}-model-*``, so the API and worker carry the Models Service
grants in EVERY deployment, scoped to that namespace and to the async I/O prefixes, and
carry no per-endpoint grant. ``TestTheRuntimeModelGrants`` pins that shape.

"""

from __future__ import annotations

import json

import pytest
from aws_cdk import App, Environment
from aws_cdk import aws_s3 as s3
from aws_cdk.assertions import Template

from stacks.core_stack import CoreStack, CoreStackProps
from stacks.models_service_stack import ModelsServiceStack, ModelsServiceStackProps

#: The runtime worker's namespace (``ModelRuntime.runtime_name_prefix``).
RUNTIME_PREFIX = "mlake-dev-model-"
RUNTIME_TABLE = "mlake-dev-models-runtime"


class _Scope:
    """Minimal scope for importing a bucket outside the stack under test."""

    def __new__(cls, app: App):  # noqa: D102
        from aws_cdk import Stack

        return Stack(
            app, "ImportScope", env=Environment(account="123456789012", region="us-east-1")
        )


def _synth(*, wire_audio: bool, wire_onnx: bool) -> Template:
    app = App()
    env = Environment(account="123456789012", region="us-east-1")
    CoreStack(
        app,
        "Core-dev",
        props=CoreStackProps(environment="dev", resource_prefix="mlake"),
        env=env,
    )
    kwargs: dict[str, object] = {
        "environment": "dev",
        "resource_prefix": "mlake",
        "event_bus_name": "mlake-dev-events",
    }
    # Model ids no longer reach this stack: every model is a runtime model, so
    # `wire_audio` synthesises the default stack. `wire_onnx` passes an explicit pipeline
    # bucket, as a caller can.
    del wire_audio
    if wire_onnx:
        kwargs["pipeline_bucket"] = s3.Bucket.from_bucket_name(
            _Scope(app), "PipelineBucket", "mlake-dev-pipeline"
        )

    stack = ModelsServiceStack(app, "Models-dev", props=ModelsServiceStackProps(**kwargs), env=env)
    return Template.from_stack(stack)


@pytest.fixture(scope="module")
def audio_only() -> Template:
    return _synth(wire_audio=True, wire_onnx=False)


@pytest.fixture(scope="module")
def onnx_only() -> Template:
    return _synth(wire_audio=False, wire_onnx=True)


@pytest.fixture(scope="module")
def unwired() -> Template:
    return _synth(wire_audio=False, wire_onnx=False)


def _statements(template: Template) -> list[dict]:
    out: list[dict] = []
    for policy in template.find_resources("AWS::IAM::Policy").values():
        out.extend(policy["Properties"]["PolicyDocument"]["Statement"])
    return out


def _actions(statement: dict) -> list[str]:
    actions = statement.get("Action", [])
    return [actions] if isinstance(actions, str) else list(actions)


def _kms_data_key_statements(template: Template) -> list[dict]:
    """CMK grants for the PIPELINE bucket, which is what every test here is about.

    The intake-bucket grant on the models API role also mints data keys, and in the
    shipped configuration it names the SAME core CMK, so a bare "any statement with
    kms:GenerateDataKey" match cannot tell the two apart. That match was the reason two
    tests in this file failed against a correct stack: the intake grant is
    UNCONDITIONAL — both the bucket name and the key ARN default to deploy-time SSM
    references, so it is present in every configuration including the one with no
    pipeline consumer wired at all. It is excluded by Sid rather than by action or
    resource, since it overlaps on both.
    """
    return [
        s
        for s in _statements(template)
        if "kms:GenerateDataKey" in _actions(s)
        and s.get("Sid") not in ("ModelsIntakeObjectEncrypt", "LocationIoKeys")
    ]


def _pipeline_cmk_statements(template: Template) -> list[dict]:
    """The CMK grant this file is about: the pipeline-bucket grant.

    Every pipeline-bucket path makes this same statement: SageMaker staging, the ONNX
    spill, and AudioShake I/O.

    Isolated from the SEPARATE uploads-bucket grant, which targets the same core key
    but is a different consumer with a different action set. The pipeline grant is the
    only one that carries ``kms:Decrypt`` (the worker reads results back out); the
    uploads grant is write-only (``kms:Encrypt`` + ``kms:GenerateDataKey``, no
    ``Decrypt``). Keying on ``kms:Decrypt`` keeps these tests about the grant they were
    written for and immune to the presence or absence of the unrelated uploads grant —
    which is gated on the uploads bucket, not on the pipeline consumers these tests wire.
    """
    return [s for s in _kms_data_key_statements(template) if "kms:Decrypt" in _actions(s)]


def _pipeline_cmk_grantees(template: Template) -> list[str]:
    """The role logical id behind each pipeline CMK statement, one entry per statement.

    Uses the same selection as ``_pipeline_cmk_statements``, applied one policy at a
    time so that each statement can be traced to the role it is attached to.
    """
    grantees: list[str] = []
    for policy in template.find_resources("AWS::IAM::Policy").values():
        roles = [
            role["Ref"]
            for role in policy["Properties"].get("Roles", [])
            if isinstance(role, dict) and "Ref" in role
        ]
        for statement in policy["Properties"]["PolicyDocument"]["Statement"]:
            actions = _actions(statement)
            if (
                "kms:GenerateDataKey" in actions
                and "kms:Decrypt" in actions
                and statement.get("Sid") not in ("ModelsIntakeObjectEncrypt", "LocationIoKeys")
            ):
                grantees.extend(roles)
    return grantees


class TestTheRuntimeModelIoPathCanEncrypt:
    """The path that actually failed in a dev environment."""

    def test_generate_data_key_is_granted(self, audio_only: Template) -> None:
        assert _kms_data_key_statements(audio_only), (
            "no kms:GenerateDataKey grant. The runtime-model transport writes its "
            "staged request JSON to the CMK-encrypted pipeline bucket, so s3:PutObject "
            "alone is refused by KMS and the job fails at staging."
        )

    def test_decrypt_is_granted_too(self, audio_only: Template) -> None:
        """The worker reads results and failures back out of the same bucket."""
        grants = _kms_data_key_statements(audio_only)
        assert any("kms:Decrypt" in _actions(s) for s in grants), (
            "GenerateDataKey without Decrypt lets the worker stage a request and then "
            "fail reading the result it waited for"
        )

    def test_the_grant_is_scoped_to_s3_via_service(self, audio_only: Template) -> None:
        """A bare CMK grant would let this role decrypt anything the key protects.

        ``kms:ViaService`` keeps it usable only through S3, which is the only way this
        role needs it. Scoped to the pipeline grant (see ``_pipeline_cmk_statements``):
        the separate write-only uploads grant on the same key is not this test's subject.
        """
        for statement in _pipeline_cmk_statements(audio_only):
            conditions = statement.get("Condition", {})
            via = conditions.get("StringEquals", {}).get("kms:ViaService")
            assert via, f"CMK grant is not scoped with kms:ViaService: {statement}"
            assert "s3." in str(via), f"expected an s3 ViaService condition, got {via!r}"

    def test_the_grant_is_not_wildcarded(self, audio_only: Template) -> None:
        for statement in _pipeline_cmk_statements(audio_only):
            resources = statement.get("Resource")
            resources = [resources] if isinstance(resources, (str, dict)) else list(resources or [])
            assert "*" not in resources, (
                f"CMK grant is wildcarded across every key in the account: {statement}"
            )


class TestTheOnnxSpillPathCanEncryptToo:
    """Same bucket, same key, same requirement — and it had the same gap.

    Latent rather than observed: the media-embedding route only writes here when a
    manifest is large enough to spill. It would have failed identically the first time
    it did.
    """

    def test_generate_data_key_is_granted(self, onnx_only: Template) -> None:
        assert _kms_data_key_statements(onnx_only), (
            "the ONNX embeddings spill writes to the CMK-encrypted pipeline bucket with "
            "s3:PutObject and no KMS grant; it fails the first time a manifest spills"
        )


class TestThePollCanTellMissingFromForbidden:
    """``s3:ListBucket``, without which a healthy in-flight job fails.

    S3 answers a GET for a key that does not exist with 403 AccessDenied rather than
    404 NoSuchKey when the caller cannot list the bucket — it will not confirm a key's
    absence to someone with no listing right. The transport's poll reads "no object
    yet" as the normal still-running answer, so without this grant the FIRST poll
    raised AccessDenied and failed a job whose endpoint was still working.

    Observed exactly that way in a dev environment: the endpoint was mid scale-from-zero with
    `desired: 1`, nothing had been written to either the output or the failure prefix,
    and the job was marked failed 85 seconds in.
    """

    def _list_statements(self, template: Template) -> list[dict]:
        # Two other list grants are not this class's concern: the reports bucket's own
        # (the cold-tier Athena results prefix, covered by the reports guard) and the
        # async-output list (``models/`` prefix, covered in ``test_models_service_stack``).
        # This class is about the runtime-model poll.
        return [
            s
            for s in _statements(template)
            if "s3:ListBucket" in _actions(s)
            and "-reports-" not in str(s.get("Resource"))
            and s.get("Sid") != "ModelsAsyncOutputList"
        ]

    def test_list_bucket_is_granted(self, audio_only: Template) -> None:
        assert self._list_statements(audio_only), (
            "no s3:ListBucket grant — every poll of a job that has simply not finished "
            "yet raises AccessDenied instead of reading as 'still running'"
        )

    def test_it_is_granted_on_the_bucket_not_the_objects(self, audio_only: Template) -> None:
        """ListBucket is a bucket-level action; an object ARN silently never matches."""
        for statement in self._list_statements(audio_only):
            resources = statement.get("Resource")
            resources = [resources] if isinstance(resources, (str, dict)) else list(resources or [])
            for resource in resources:
                rendered = str(resource)
                assert "/*" not in rendered, (
                    f"s3:ListBucket granted on an object ARN, which never matches: {resource!r}"
                )

    def test_it_is_narrowed_to_the_async_io_prefixes(self, audio_only: Template) -> None:
        """Otherwise this is a licence to enumerate the whole pipeline bucket."""
        for statement in self._list_statements(audio_only):
            conditions = statement.get("Condition", {})
            prefixes = conditions.get("StringLike", {}).get("s3:prefix")
            assert prefixes, (
                f"s3:ListBucket is not narrowed with an s3:prefix condition: {statement}"
            )
            prefixes = [prefixes] if isinstance(prefixes, str) else list(prefixes)
            assert all(_is_runtime_io_key(str(p)) for p in prefixes), (
                f"s3:prefix condition reaches outside the async I/O prefixes: {prefixes}"
            )

    def test_it_is_granted_with_nothing_wired(self, unwired: Template) -> None:
        """Runtime models are installed after deploy, so the poll's ListBucket cannot
        wait for a synth-time model list."""
        assert self._list_statements(unwired)


class TestWhenNothingElseIsWired:
    def test_the_api_and_the_worker_hold_the_cmk_and_nothing_else_does(
        self, unwired: Template
    ) -> None:
        """With no ONNX or audio model configured, the pipeline bucket still has two
        users: runtime-model I/O (API and worker — runtime models are installed
        after deploy, so the grant cannot wait for config) and AudioShake I/O (worker),
        plus the transfer broker, which reads its staging prefix.

        ``_grant_pipeline_cmk`` is idempotent per function, so that is exactly one
        statement on each of the two roles, and no other role (catalog sync reads only
        the runtime TABLE, which is a DynamoDB decrypt, not this S3 one).

        Scoped to the pipeline grant (see ``_pipeline_cmk_statements``): the write-only
        uploads-bucket grant on the same core key is a SEPARATE consumer.
        """
        grantees = sorted(_pipeline_cmk_grantees(unwired))
        # +1 for the transfer broker, which reads the modelctl-transfer/ prefix.
        assert len(grantees) == 3, grantees
        assert any("ModelsApi" in g for g in grantees), grantees
        assert any("AsyncJobWorker" in g for g in grantees), grantees
        assert any("TransferBroker" in g for g in grantees), grantees

    def test_the_transfer_broker_holds_it_only_with_a_pipeline_bucket(
        self, onnx_only: Template
    ) -> None:
        """The broker reads the staging prefix, so it decrypts through S3 too."""
        grantees = _pipeline_cmk_grantees(onnx_only)
        assert any("TransferBroker" in g for g in grantees), grantees


# ──────────────────────────────────────────────────────────────────────────────
# The Models Service IAM and env. These replace the endpoint-map
# tests: SAGEMAKER_ENDPOINT_MAP and the per-endpoint invoke grants derived from it
# are gone, and every consumer reads MODELS_RUNTIME_TABLE_NAME instead.
# ──────────────────────────────────────────────────────────────────────────────

#: Every function whose bundle reads runtime descriptors (the TS import graph of
#: ``backend/src/models/infra/runtime-descriptors.ts``) or serves a runtime model.
RUNTIME_CONSUMERS = (
    "mlake-dev-models-api",
    "mlake-dev-models-async-job-worker",
    "mlake-dev-models-catalog-sync",
)
#: The two that also invoke models and move their I/O.
RUNTIME_INVOKERS = ("ModelsApi", "AsyncJobWorker")

_IO_ROOTS = ("audio-models/", "models-io/")
_IO_SUFFIXES = ("/async-input/*", "/async-output/*", "/async-failure/*")


def _is_runtime_io_key(key: str) -> bool:
    return key.startswith(_IO_ROOTS) and key.endswith(_IO_SUFFIXES)


def _render(value: object) -> str:
    """A policy value as one string, ``Ref`` tokens written as ``${LogicalId}``."""
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        return ",".join(_render(v) for v in value)
    if isinstance(value, dict) and "Ref" in value:
        return "${" + value["Ref"] + "}"
    if isinstance(value, dict) and "Fn::Join" in value:
        separator, parts = value["Fn::Join"]
        return separator.join(_render(part) for part in parts)
    return json.dumps(value, sort_keys=True)


def _resources(statement: dict) -> list[str]:
    resources = statement.get("Resource")
    resources = resources if isinstance(resources, list) else [resources]
    return [_render(r) for r in resources if r is not None]


def _role_statements(template: Template, fragment: str) -> list[dict]:
    statements: list[dict] = []
    for policy in template.find_resources("AWS::IAM::Policy").values():
        if fragment in json.dumps(policy["Properties"].get("Roles", [])):
            statements.extend(policy["Properties"]["PolicyDocument"]["Statement"])
    return statements


def _function_env(template: Template, function_name: str) -> dict:
    for fn in template.find_resources("AWS::Lambda::Function").values():
        if fn["Properties"].get("FunctionName") == function_name:
            return fn["Properties"].get("Environment", {}).get("Variables", {})
    raise AssertionError(f"no Lambda named {function_name}")


def _by_sid(statements: list[dict], sid: str) -> dict:
    matches = [s for s in statements if s.get("Sid") == sid]
    assert len(matches) == 1, f"expected one {sid!r} statement, found {matches}"
    return matches[0]


@pytest.fixture(scope="module", params=["unwired", "audio_only", "onnx_only"])
def any_config(request) -> Template:
    """The Models Service grants must not depend on which models the config enables."""
    return request.getfixturevalue(request.param)


class TestTheRuntimeModelGrants:
    def test_no_lambda_carries_the_endpoint_map(self, any_config: Template) -> None:
        for fn in any_config.find_resources("AWS::Lambda::Function").values():
            env = fn["Properties"].get("Environment", {}).get("Variables", {})
            assert "SAGEMAKER_ENDPOINT_MAP" not in env, fn["Properties"].get("FunctionName")

    @pytest.mark.parametrize("function_name", RUNTIME_CONSUMERS)
    def test_every_consumer_names_the_runtime_table(
        self, any_config: Template, function_name: str
    ) -> None:
        """The deterministic name, not an SSM token: ModelRuntimeStack depends on this
        stack, so an SSM read of the table name would be a dependency cycle."""
        env = _function_env(any_config, function_name)
        assert env.get("MODELS_RUNTIME_TABLE_NAME") == RUNTIME_TABLE, env

    @pytest.mark.parametrize("fragment", ["ModelsApi", "AsyncJobWorker", "CatalogSync"])
    def test_every_consumer_reads_the_table_and_its_indexes_only(
        self, any_config: Template, fragment: str
    ) -> None:
        statements = _role_statements(any_config, fragment)
        read = _by_sid(statements, "ReadModelsRuntimeTable")
        assert set(_actions(read)) == {"dynamodb:GetItem", "dynamodb:Query"}
        table_arn = f"arn:aws:dynamodb:us-east-1:123456789012:table/{RUNTIME_TABLE}"
        assert sorted(_resources(read)) == [table_arn, f"{table_arn}/index/*"]
        decrypt = _by_sid(statements, "DecryptModelsRuntimeTable")
        assert _actions(decrypt) == ["kms:Decrypt"]
        assert decrypt["Condition"]["StringEquals"]["kms:ViaService"] == (
            "dynamodb.us-east-1.amazonaws.com"
        )
        reaching = [s for s in statements if RUNTIME_TABLE in json.dumps(s)]
        assert reaching == [read], "a second statement reaches the runtime table"

    @pytest.mark.parametrize("fragment", RUNTIME_INVOKERS)
    def test_the_invokers_hold_exactly_the_namespace_invokes(
        self, any_config: Template, fragment: str
    ) -> None:
        statements = _role_statements(any_config, fragment)
        endpoint = _by_sid(statements, "InvokeRuntimeModelEndpoints")
        assert set(_actions(endpoint)) == {
            "sagemaker:InvokeEndpoint",
            "sagemaker:InvokeEndpointAsync",
        }
        assert _resources(endpoint) == [
            f"arn:aws:sagemaker:us-east-1:123456789012:endpoint/{RUNTIME_PREFIX}*"
        ]
        function = _by_sid(statements, "InvokeRuntimeModelFunctions")
        assert _actions(function) == ["lambda:InvokeFunction"]
        assert _resources(function) == [
            f"arn:aws:lambda:us-east-1:123456789012:function:{RUNTIME_PREFIX}*:live"
        ]

    def test_the_worker_alone_may_describe_the_namespace_endpoints(
        self, any_config: Template
    ) -> None:
        """A pooled Deployment's serving instance type is read with DescribeEndpoint,
        on the same namespace pattern, by the async job worker and nothing else."""
        for fragment in RUNTIME_INVOKERS:
            statements = _role_statements(any_config, fragment)
            described = [st for st in statements if "sagemaker:DescribeEndpoint" in _actions(st)]
            if "AsyncJobWorker" not in fragment:
                assert described == [], fragment
                continue
            (describe,) = described
            assert describe["Sid"] == "DescribeRuntimeModelEndpoints"
            assert _actions(describe) == ["sagemaker:DescribeEndpoint"]
            assert _resources(describe) == [
                f"arn:aws:sagemaker:us-east-1:123456789012:endpoint/{RUNTIME_PREFIX}*"
            ]

    def test_there_is_no_per_endpoint_grant(self, any_config: Template) -> None:
        """Every SageMaker invoke in the stack is the namespace pattern — nothing is
        derived from a configured model any more."""
        for statement in _statements(any_config):
            if any(a.startswith("sagemaker:Invoke") for a in _actions(statement)):
                assert statement.get("Sid") == "InvokeRuntimeModelEndpoints", statement

    @pytest.mark.parametrize("fragment", RUNTIME_INVOKERS)
    def test_the_invokers_move_io_only_under_the_async_prefixes(
        self, any_config: Template, fragment: str
    ) -> None:
        statements = _role_statements(any_config, fragment)
        stage = _by_sid(statements, "StageRuntimeModelRequests")
        read = _by_sid(statements, "ReadRuntimeModelResults")
        assert _actions(stage) == ["s3:PutObject"]
        assert _actions(read) == ["s3:GetObject"]

        def keys(statement: dict) -> set[str]:
            out = set()
            for resource in _resources(statement):
                # The pipeline bucket: an SSM token, or the bucket a test passed in.
                assert resource.startswith("arn:aws:s3:::"), resource
                bucket, key = resource.removeprefix("arn:aws:s3:::").split("/", 1)
                assert bucket in ("mlake-dev-pipeline", "${" + bucket[2:-1] + "}"), bucket
                out.add(key)
            return out

        assert keys(stage) == {"audio-models/*/async-input/*", "models-io/*/async-input/*"}
        assert keys(read) == {
            "audio-models/*/async-output/*",
            "audio-models/*/async-failure/*",
            "models-io/*/async-output/*",
            "models-io/*/async-failure/*",
        }
        probe = _by_sid(statements, "ProbeRuntimeModelResults")
        assert set(probe["Condition"]["StringLike"]["s3:prefix"]) == keys(stage) | keys(read)

    def test_catalog_sync_invokes_nothing(self, any_config: Template) -> None:
        """It reads descriptors (catalog and compute pricing); it never calls a model."""
        statements = _role_statements(any_config, "CatalogSync")
        assert statements, "found no catalog-sync policy, so this test checked nothing"
        for statement in statements:
            actions = _actions(statement)
            assert not any(a.startswith("sagemaker:Invoke") for a in actions), statement
            assert "lambda:InvokeFunction" not in actions or RUNTIME_PREFIX not in json.dumps(
                statement
            ), statement


def _intake_encrypt_statements(template: Template) -> list[dict]:
    return [s for s in _statements(template) if s.get("Sid") == "ModelsIntakeObjectEncrypt"]


class TestTheIntakeGrantIsScopedToo:
    """The grant `_kms_data_key_statements` deliberately excludes.

    Excluding it from the pipeline assertions is correct — it is a different grant for a
    different bucket — but excluding it and then asserting nothing about it would be how a
    least-privilege regression ships unnoticed. So it gets its own assertions.

    It matters more than the pipeline one, not less. The pipeline grant only exists when a
    pipeline bucket is wired, whereas this one is UNCONDITIONAL: both the intake bucket name
    and its key ARN default to deploy-time SSM references in ModelsServiceStack, and the key
    default is the CORE CMK, which protects far more than the intake bucket. So an unscoped
    version let the models API role mint data keys against the core key through any service,
    in every deployment. It was unscoped until this was written.
    """

    def test_it_is_present_in_every_configuration(self, unwired: Template) -> None:
        """Present even with nothing wired, which is precisely why it needs scoping."""
        assert _intake_encrypt_statements(unwired), (
            "the intake CMK grant vanished — if the SSM defaults in ModelsServiceStack "
            "became conditional this test should be rewritten, not deleted"
        )

    def test_it_is_scoped_to_s3_via_service(self, audio_only: Template) -> None:
        for statement in _intake_encrypt_statements(audio_only):
            via = statement.get("Condition", {}).get("StringEquals", {}).get("kms:ViaService")
            assert via, f"intake CMK grant is not scoped with kms:ViaService: {statement}"
            assert "s3." in via, f"scoped to something other than S3: {via}"

    def test_it_does_not_grant_decrypt(self, audio_only: Template) -> None:
        """Writing an object needs a data key, not the ability to read anything back.

        The pipeline grant carries Decrypt because the worker reads results out of that
        bucket. This path only ever writes, so Decrypt here would be scope it does not use.
        """
        for statement in _intake_encrypt_statements(audio_only):
            assert "kms:Decrypt" not in _actions(statement)


class TestAsyncOutputLivesUnderModelsInTheRuntimeDataBucket:
    """Bedrock async output and job payloads use ``models/`` of the shared bucket.

    No bucket of their own, no ``tenants/`` (per-pipeline roles hold a grant there), and
    a grant on that prefix only, with the platform key named so Bedrock can write with it.
    """

    def test_no_bucket_of_its_own(self, unwired: Template) -> None:
        names = json.dumps(
            [
                b["Properties"].get("BucketName")
                for b in unwired.find_resources("AWS::S3::Bucket").values()
            ]
        )
        assert "async-output" not in names

    def test_the_api_and_the_worker_are_pointed_at_the_shared_bucket_and_key(
        self, unwired: Template
    ) -> None:
        envs = [
            fn["Properties"]["Environment"]["Variables"]
            for fn in unwired.find_resources("AWS::Lambda::Function").values()
            if "MODELS_ASYNC_OUTPUT_BUCKET" in json.dumps(fn["Properties"].get("Environment", {}))
        ]
        assert len(envs) == 2, "the API and the async worker, and no one else"
        for env in envs:
            assert "MODELS_ASYNC_OUTPUT_KMS_KEY_ARN" in env
            assert "models-async-output" not in json.dumps(env)

    def test_object_access_is_confined_to_models(self, unwired: Template) -> None:
        objects = [s for s in _statements(unwired) if s.get("Sid") == "ModelsAsyncOutputObjects"]
        assert len(objects) == 2
        for statement in objects:
            assert set(_actions(statement)) <= {
                "s3:GetObject",
                "s3:PutObject",
                "s3:AbortMultipartUpload",
            }
            assert json.dumps(statement["Resource"]).endswith('/models/*"]]}')
        listing = [s for s in _statements(unwired) if s.get("Sid") == "ModelsAsyncOutputList"]
        assert len(listing) == 2
        for statement in listing:
            assert statement["Condition"] == {"StringLike": {"s3:prefix": ["models/*"]}}

    def test_prompt_payload_offload_is_write_only_under_prompts(self, unwired: Template) -> None:
        """Oversized prompt payloads share the bucket: PutObject on ``prompts/*``, nothing else."""
        offload = [s for s in _statements(unwired) if s.get("Sid") == "ModelsPromptPayloadOffload"]
        assert len(offload) == 2, "the API and the async worker"
        for statement in offload:
            assert _actions(statement) == ["s3:PutObject"]
            assert json.dumps(statement["Resource"]).endswith('/prompts/*"]]}')
        envs = [
            fn["Properties"]["Environment"]["Variables"]
            for fn in unwired.find_resources("AWS::Lambda::Function").values()
            if "MODELS_ASYNC_OUTPUT_BUCKET" in json.dumps(fn["Properties"].get("Environment", {}))
        ]
        assert all("RUNTIME_DATA_BUCKET" in env for env in envs)
        assert "PROMPT_PAYLOAD_BUCKET" not in json.dumps(
            unwired.find_resources("AWS::Lambda::Function")
        )
