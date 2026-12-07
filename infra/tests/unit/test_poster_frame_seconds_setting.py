"""``poster_frame_seconds`` — the deployment setting for the still shown before a video plays.

The UI looks the frame up from each asset's scrub track at display time, so the second is
a property of the deployment (changeable later, no reprocessing). It travels the same
route as ``ui_debounce_ms``: deploy-config → ``DeploymentSection`` → ``UserInterfaceStack`` →
``AutomatedUIDeployment`` → ``aws-exports.json`` (``ui.posterFrameSeconds``), with a
``VITE_POSTER_FRAME_SECONDS`` build variable as the local-dev fallback.
"""

import json
import os
import types

import pytest
from aws_cdk import App, Environment, assertions
from pydantic import ValidationError

from config.defaults import DEPLOYMENT_DEFAULTS
from config.models.merged_models import DeploymentSection
from constructs.edge.automated_ui_deployment import AutomatedUIDeployment
from stacks.user_interface_stack import UserInterfaceStack, UserInterfaceStackProps

# --------------------------------------------------------------------------- the model


def _deployment(**overrides):
    return DeploymentSection(resource_prefix="ml", environment="dev", **overrides)


def test_defaults_to_three_seconds():
    assert DEPLOYMENT_DEFAULTS["poster_frame_seconds"] == 3
    assert _deployment().poster_frame_seconds == 3


@pytest.mark.parametrize("seconds", [0, 1, 3, 90, 3600])
def test_accepts_whole_seconds_in_range(seconds):
    assert _deployment(poster_frame_seconds=seconds).poster_frame_seconds == seconds


@pytest.mark.parametrize("seconds", [-1, 3601, 100000])
def test_rejects_a_value_outside_the_range(seconds):
    with pytest.raises(ValidationError):
        _deployment(poster_frame_seconds=seconds)


# ------------------------------------------------------------- the aws-exports generator


def _generate(env: dict[str, str]) -> dict:
    """Run the inline aws-exports Lambda against fakes and return the JSON it writes."""
    code = AutomatedUIDeployment._get_aws_exports_lambda_code(types.SimpleNamespace())
    written: dict = {}

    class FakeSsm:
        def get_parameter(self, Name):  # noqa: N803 - boto3 casing
            return {"Parameter": {"Value": f"value-of-{Name}"}}

    class FakeS3:
        def put_object(self, **kwargs):
            written.update(json.loads(kwargs["Body"]))

    class FakeBoto3:
        @staticmethod
        def client(name):
            return FakeSsm() if name == "ssm" else FakeS3()

    base_env = {
        "SSM_USER_POOL_ID": "/p/pool",
        "SSM_USER_POOL_CLIENT_ID": "/p/client",
        "SSM_IDENTITY_POOL_ID": "/p/identity",
        "REGION": "us-east-1",
        "BUCKET_NAME": "bucket",
    }
    # Optional inputs are cleared so an ambient value cannot change what is written.
    optional = {
        "API_ENDPOINT",
        "FRIENDLY_NAME",
        "SSM_CLOUDFRONT_DOMAIN",
        "SSM_COGNITO_DOMAIN",
        "SSM_FEDERATED_IDPS",
        "SSM_INTERFACE_AGENT_RUNTIME_ARN",
        "UI_DEBOUNCE_MS",
        "POSTER_FRAME_SECONDS",
        "MAX_REVIEW_SUBJECTS",
        "DISTRIBUTION_ID",
        "ENTITY_TRASH_RETENTION_DAYS",
    }
    old = {k: os.environ.get(k) for k in {*base_env, *env, *optional}}
    for key in optional:
        os.environ.pop(key, None)
    os.environ.update(base_env)
    os.environ.update(env)
    try:
        namespace: dict = {"__name__": "aws_exports_handler"}
        exec(compile(code, "<aws-exports-handler>", "exec"), namespace)  # noqa: S102
        namespace["boto3"] = FakeBoto3
        namespace["handler"]({"RequestType": "Create"}, None)
    finally:
        for key, value in old.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
    return written


@pytest.mark.parametrize("raw,expected", [("3", 3), ("0", 0), (" 12 ", 12), ("3600", 3600)])
def test_a_valid_value_is_written_under_ui(raw, expected):
    config = _generate({"POSTER_FRAME_SECONDS": raw})
    assert config["ui"]["posterFrameSeconds"] == expected


@pytest.mark.parametrize("raw", ["", "abc", "-1", "3601", "1.5", "NaN"])
def test_an_unusable_value_is_left_out_so_the_frontend_default_applies(raw):
    config = _generate({"POSTER_FRAME_SECONDS": raw})
    assert "posterFrameSeconds" not in config.get("ui", {})


def test_the_debounce_and_poster_settings_share_one_ui_block():
    config = _generate({"UI_DEBOUNCE_MS": "450", "POSTER_FRAME_SECONDS": "5"})
    assert config["ui"] == {"debounceMs": 450, "posterFrameSeconds": 5}


def test_a_bad_debounce_does_not_drop_the_poster_second():
    config = _generate({"UI_DEBOUNCE_MS": "999999", "POSTER_FRAME_SECONDS": "5"})
    assert config["ui"] == {"posterFrameSeconds": 5}


# ------------------------------------------------------------------- the synthesized stack


@pytest.fixture(scope="module")
def template(tmp_path_factory):
    ui = tmp_path_factory.mktemp("ui")
    (ui / "index.html").write_text("<html></html>")
    (ui / "package.json").write_text("{}")
    os.environ.setdefault("CDK_DEFAULT_ACCOUNT", "123456789012")
    os.environ.setdefault("CDK_DEFAULT_REGION", "us-east-1")
    app = App()
    stack = UserInterfaceStack(
        app,
        "TestUIPoster",
        props=UserInterfaceStackProps(
            environment="dev",
            resource_prefix="medialake",
            ui_source_path=str(ui),
            poster_frame_seconds=7,
        ),
        env=Environment(account="123456789012", region="us-east-1"),
    )
    return assertions.Template.from_stack(stack)


def test_the_value_reaches_the_aws_exports_lambda_and_the_build_environment(template):
    rendered = json.dumps(template.to_json())
    assert '"POSTER_FRAME_SECONDS": "7"' in rendered
    assert "VITE_POSTER_FRAME_SECONDS" in rendered
