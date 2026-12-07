"""The async worker is wired for AudioShake I/O in every deployment.

AudioShake is a SaaS provider that an operator onboards at runtime, so nothing at synth
says whether a deployment will use it. So the worker always carries
``AUDIOSHAKE_IO_PREFIX`` and the grants behind it, whatever models the config enables.

What the worker does under ``audio-models/audioshake/`` on the pipeline-data bucket, and
which grant each step needs:

* It writes cropped region WAVs to ``async-input/`` and gives AudioShake a URL presigned
  by its own role. That needs ``s3:GetObject`` as well as ``s3:PutObject``. It also needs
  the CMK, because S3 decrypts a presigned GET with the signer's permissions.
* It streams multi-GB stems and a manifest to ``async-output/results/{tenantId}/{jobId}/``
  by multipart upload. ``s3:PutObject`` covers every step except the abort.
* It aborts a copy it cannot finish, which needs ``s3:AbortMultipartUpload``.

The pipeline nodes that read the results (``separation-collect``, ``stem-register``) need
nothing here. Their per-pipeline roles get ``audio-models/*`` on the pipeline-data bucket
from ``backend/src/pipelines/infra/provisioner.py``, which is why the prefix sits in that
tree.

"""

from __future__ import annotations

import ast
import json
from pathlib import Path

import pytest
from aws_cdk import App, Environment
from aws_cdk.assertions import Template

from constants import EnvVars, ModelsServiceConstants, SSMPaths
from stacks.core_stack import CoreStack, CoreStackProps
from stacks.models_service_stack import ModelsServiceStack, ModelsServiceStackProps

#: The backend module that writes the per-pipeline node role policy (read, not imported).
PROVISIONER = (
    Path(__file__).resolve().parents[3]
    / "backend"
    / "src"
    / "pipelines"
    / "infra"
    / "provisioner.py"
)

AUDIOSHAKE_ACTIONS = {"s3:PutObject", "s3:GetObject", "s3:AbortMultipartUpload"}


def _stack(*, wire_audio: bool) -> ModelsServiceStack:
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
    # Internal models are runtime models now and never reach this stack's
    # props, so both fixtures synthesise the same stack; the grants must not depend on
    # which models are installed.
    del wire_audio
    return ModelsServiceStack(app, "Models-dev", props=ModelsServiceStackProps(**kwargs), env=env)


@pytest.fixture(scope="module")
def unwired() -> Template:
    """No internal audio model and no ONNX model: the deployment AudioShake matters most to."""
    return Template.from_stack(_stack(wire_audio=False))


@pytest.fixture(scope="module")
def audio_only_stack() -> ModelsServiceStack:
    """An internal audio model configured. The worker is granted the pipeline CMK by two
    paths in every deployment (runtime-model I/O and AudioShake I/O, both unconditional);
    this fixture checks that a configured model changes neither."""
    return _stack(wire_audio=True)


@pytest.fixture(scope="module")
def audio_only(audio_only_stack: ModelsServiceStack) -> Template:
    return Template.from_stack(audio_only_stack)


def _render(value: object) -> str:
    """Flatten a synthesized string value: literals as-is, ``Ref`` as ``${LogicalId}``."""
    if isinstance(value, str):
        return value
    if isinstance(value, dict) and "Ref" in value:
        return "${" + value["Ref"] + "}"
    if isinstance(value, dict) and "Fn::Join" in value:
        separator, parts = value["Fn::Join"]
        return separator.join(_render(part) for part in parts)
    raise AssertionError(f"unexpected token shape: {value!r}")


def _ssm_parameter(template: Template, path: str) -> str:
    """Logical id of the deploy-time SSM parameter that resolves ``path``."""
    matches = [
        logical_id
        for logical_id, parameter in template.to_json().get("Parameters", {}).items()
        if parameter.get("Default") == path
    ]
    assert len(matches) == 1, f"expected one stack parameter resolving {path}, found {matches}"
    return matches[0]


def _bucket_parameter(template: Template) -> str:
    return _ssm_parameter(template, SSMPaths.pipeline_data_bucket_name("mlake", "dev"))


def _function_env(template: Template, function_name: str) -> dict:
    for fn in template.find_resources("AWS::Lambda::Function").values():
        if fn["Properties"].get("FunctionName") == function_name:
            return fn["Properties"].get("Environment", {}).get("Variables", {})
    raise AssertionError(f"no Lambda named {function_name}")


def _role_statements(template: Template, role_fragment: str) -> list[dict]:
    """Statements on the policies attached to roles whose logical id contains the fragment."""
    statements: list[dict] = []
    for policy in template.find_resources("AWS::IAM::Policy").values():
        if role_fragment in json.dumps(policy["Properties"].get("Roles", [])):
            statements.extend(policy["Properties"]["PolicyDocument"]["Statement"])
    return statements


def _actions(statement: dict) -> set[str]:
    actions = statement.get("Action", [])
    return {actions} if isinstance(actions, str) else set(actions)


def _pipeline_cmk_statements(statements: list[dict], template: Template) -> list[dict]:
    key = {"Ref": _ssm_parameter(template, SSMPaths.core_kms_key_arn("mlake", "dev"))}
    return [
        s
        for s in statements
        if {"kms:Decrypt", "kms:GenerateDataKey"} <= _actions(s) and s.get("Resource") == key
    ]


WORKER = "mlake-dev-models-async-job-worker"
API = "mlake-dev-models-api"


class TestTheWorkerIsWiredWithoutAnyInternalAudioModel:
    def test_the_io_prefix_names_the_pipeline_bucket(self, unwired: Template) -> None:
        """The bucket name is read from DataPlaneStack's SSM parameter, not hard-coded."""
        value = _render(_function_env(unwired, WORKER)[EnvVars.AUDIOSHAKE_IO_PREFIX])
        expected = (
            f"s3://${{{_bucket_parameter(unwired)}}}/{ModelsServiceConstants.AUDIOSHAKE_IO_PREFIX}/"
        )
        assert value == expected

    def test_the_prefix_is_inside_what_pipeline_node_roles_can_read(self) -> None:
        """separation-collect and stem-register read results through the backend
        provisioner's ``audio-models/*`` grant on their per-pipeline roles. Nothing in
        infra grants it to them. If this prefix moves out of that tree, or that grant is
        narrowed per model, those nodes get AccessDenied on results the job already
        produced. The file is parsed with ``ast`` because the backend module cannot be
        imported here."""
        source = PROVISIONER.read_text(encoding="utf-8")
        granted = [
            node.value.value
            for node in ast.parse(source).body
            if isinstance(node, ast.Assign)
            and any(isinstance(t, ast.Name) and t.id == "AUDIO_MODELS_PREFIX" for t in node.targets)
            and isinstance(node.value, ast.Constant)
        ]
        assert len(granted) == 1, f"AUDIO_MODELS_PREFIX not found in {PROVISIONER}"
        assert f"{ModelsServiceConstants.AUDIOSHAKE_IO_PREFIX}/".startswith(granted[0])
        assert 'f"{AUDIO_MODELS_PREFIX}*"' in source, (
            "the node-role grant no longer covers the whole audio-models/ tree"
        )

    def test_the_object_grant_is_the_three_actions_on_that_prefix(self, unwired: Template) -> None:
        statements = [
            s
            for s in _role_statements(unwired, "AsyncJobWorker")
            if s.get("Sid") == "AudioShakeIoObjects"
        ]
        assert len(statements) == 1, statements
        statement = statements[0]
        assert statement["Effect"] == "Allow"
        assert _actions(statement) == AUDIOSHAKE_ACTIONS
        assert _render(statement["Resource"]) == (
            f"arn:aws:s3:::${{{_bucket_parameter(unwired)}}}/"
            f"{ModelsServiceConstants.AUDIOSHAKE_IO_PREFIX}/*"
        )

    def test_nothing_else_reaches_the_prefix(self, unwired: Template) -> None:
        """No list, delete or wildcard grant on the prefix, and no second statement."""
        reaching = [
            s
            for policy in unwired.find_resources("AWS::IAM::Policy").values()
            for s in policy["Properties"]["PolicyDocument"]["Statement"]
            if "audioshake" in json.dumps(s)
        ]
        assert [s.get("Sid") for s in reaching] == ["AudioShakeIoObjects"], reaching

    def test_the_worker_can_use_the_pipeline_cmk(self, unwired: Template) -> None:
        """SSE-KMS: writes need GenerateDataKey, and reads, multipart completion and
        AudioShake's presigned fetch need Decrypt. All of it only through S3."""
        statements = _pipeline_cmk_statements(_role_statements(unwired, "AsyncJobWorker"), unwired)
        assert len(statements) == 1, statements
        via = statements[0]["Condition"]["StringEquals"]["kms:ViaService"]
        assert via == "s3.us-east-1.amazonaws.com"


class TestTheApiLambdaGetsNone:
    """Every AudioShake capability is async-only and refused inline."""

    def test_no_io_prefix_on_the_api_lambda(self, unwired: Template) -> None:
        assert EnvVars.AUDIOSHAKE_IO_PREFIX not in _function_env(unwired, API)

    def test_no_audioshake_grant_on_the_api_role(self, audio_only: Template) -> None:
        api_statements = _role_statements(audio_only, "ModelsApi")
        assert api_statements, "found no API-role policy, so this test checked nothing"
        assert not [s for s in api_statements if "audioshake" in json.dumps(s)]


class TestWithAnInternalAudioModelConfigured:
    def test_the_io_prefix_is_still_set(self, audio_only: Template) -> None:
        value = _render(_function_env(audio_only, WORKER)[EnvVars.AUDIOSHAKE_IO_PREFIX])
        assert value.endswith(f"/{ModelsServiceConstants.AUDIOSHAKE_IO_PREFIX}/")

    def test_the_worker_holds_the_cmk_statement_once(self, audio_only: Template) -> None:
        """What IAM sees: one pipeline-CMK statement on the worker, though two paths
        (runtime-model I/O and AudioShake I/O) grant it."""
        statements = _pipeline_cmk_statements(
            _role_statements(audio_only, "AsyncJobWorker"), audio_only
        )
        assert len(statements) == 1, statements

    def test_the_second_grant_adds_no_statement_to_the_construct(
        self, audio_only_stack: ModelsServiceStack
    ) -> None:
        """The template check above cannot catch a duplicate, because CDK drops an
        identical statement when it renders the template. So this reads the worker's
        policy document before rendering, where ``_grant_pipeline_cmk`` being idempotent
        per function is what keeps the count at one."""
        worker = audio_only_stack.node.find_child("ModelsService").async_worker_fn.function
        document = worker.role.node.find_child("DefaultPolicy").document
        cmk = [
            s
            for s in document.to_json()["Statement"]
            if {"kms:Decrypt", "kms:GenerateDataKey"} <= _actions(s)
            and s.get("Condition", {}).get("StringEquals", {}).get("kms:ViaService")
            == "s3.us-east-1.amazonaws.com"
        ]
        assert len(cmk) == 1, cmk
