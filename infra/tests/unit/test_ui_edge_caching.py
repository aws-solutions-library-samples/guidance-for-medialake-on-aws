"""``index.html`` and ``aws-exports.json`` may be kept at the CloudFront edge for 60 s.

Both were stored ``no-store``, so with the static cache policy's MinTTL 0 every page
boot paid an origin round trip for each (a CloudFront Miss on every request). Both now
say ``public, max-age=0, s-maxage=60, must-revalidate``: browsers still revalidate on
every use, the edge may answer for up to 60 s, and each deploy invalidates them. The
aws-exports generator writes after the build's own invalidation, so it invalidates its
own file.
"""

import json
import os
import types

import pytest
from aws_cdk import App, Environment, assertions

from constructs.edge.automated_ui_deployment import AutomatedUIDeployment
from stacks.user_interface_stack import UserInterfaceStack, UserInterfaceStackProps

EDGE_CACHE = "public, max-age=0, s-maxage=60, must-revalidate"

# ------------------------------------------------------------- the aws-exports generator


def _run(env: dict[str, str]) -> list[tuple[str, str, dict]]:
    """Run the inline aws-exports Lambda against fakes; every AWS call in order."""
    code = AutomatedUIDeployment._get_aws_exports_lambda_code(types.SimpleNamespace())
    calls: list[tuple[str, str, dict]] = []

    class Fake:
        def __init__(self, service):
            self.service = service

        def get_parameter(self, Name):  # noqa: N803 - boto3 casing
            calls.append((self.service, "get_parameter", {"Name": Name}))
            return {"Parameter": {"Value": f"value-of-{Name}"}}

        def put_object(self, **kwargs):
            calls.append((self.service, "put_object", kwargs))

        def create_invalidation(self, **kwargs):
            calls.append((self.service, "create_invalidation", kwargs))
            return {"Invalidation": {"Id": "I1"}}

    class FakeBoto3:
        @staticmethod
        def client(name):
            calls.append((name, "client", {}))
            return Fake(name)

    base_env = {
        "SSM_USER_POOL_ID": "/p/pool",
        "SSM_USER_POOL_CLIENT_ID": "/p/client",
        "SSM_IDENTITY_POOL_ID": "/p/identity",
        "REGION": "us-east-1",
        "BUCKET_NAME": "bucket",
    }
    optional = {
        "API_ENDPOINT",
        "FRIENDLY_NAME",
        "SSM_CLOUDFRONT_DOMAIN",
        "SSM_COGNITO_DOMAIN",
        "SSM_FEDERATED_IDPS",
        "UI_DEBOUNCE_MS",
        "POSTER_FRAME_SECONDS",
        "MAX_REVIEW_SUBJECTS",
        "DISTRIBUTION_ID",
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
        context = types.SimpleNamespace(aws_request_id="req-1")
        namespace["handler"]({"RequestType": "Create"}, context)
    finally:
        for key, value in old.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
    return calls


def _put(calls, key):
    (put,) = [kw for svc, op, kw in calls if op == "put_object" and kw["Key"] == key]
    return put


def test_aws_exports_may_be_kept_at_the_edge_and_is_revalidated_by_browsers():
    put = _put(_run({}), "aws-exports.json")
    assert put["CacheControl"] == EDGE_CACHE


def test_the_generator_invalidates_its_own_file_after_writing_it():
    calls = _run({"DISTRIBUTION_ID": "E2EXAMPLE"})
    ops = [(svc, op) for svc, op, _ in calls if op != "client"]
    put = ops.index(("s3", "put_object"))
    invalidate = ops.index(("cloudfront", "create_invalidation"))
    assert put < invalidate
    (kwargs,) = [kw for _, op, kw in calls if op == "create_invalidation"]
    assert kwargs["DistributionId"] == "E2EXAMPLE"
    assert kwargs["InvalidationBatch"]["Paths"] == {"Quantity": 1, "Items": ["/aws-exports.json"]}
    assert kwargs["InvalidationBatch"]["CallerReference"] == "aws-exports-req-1"


def test_without_a_distribution_no_cloudfront_client_is_made():
    calls = _run({})
    assert not any(svc == "cloudfront" for svc, _, _ in calls)


def test_a_delete_writes_nothing():
    code = AutomatedUIDeployment._get_aws_exports_lambda_code(types.SimpleNamespace())
    namespace: dict = {"__name__": "aws_exports_handler"}
    exec(compile(code, "<aws-exports-handler>", "exec"), namespace)  # noqa: S102
    namespace["boto3"] = None  # any AWS call would fail
    assert namespace["handler"]({"RequestType": "Delete"}, None) == {"Status": "SUCCESS"}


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
        "TestUIEdgeCache",
        props=UserInterfaceStackProps(
            environment="dev",
            resource_prefix="medialake",
            ui_source_path=str(ui),
        ),
        env=Environment(account="123456789012", region="us-east-1"),
    )
    return assertions.Template.from_stack(stack)


def _config_function(template):
    functions = template.find_resources("AWS::Lambda::Function")
    (logical_id,) = [
        lid
        for lid, res in functions.items()
        if "SSM_USER_POOL_ID" in res["Properties"].get("Environment", {}).get("Variables", {})
    ]
    return logical_id, functions[logical_id]


def _distribution_id(template):
    (logical_id,) = template.find_resources("AWS::CloudFront::Distribution")
    return logical_id


def test_the_generator_is_told_the_distribution(template):
    _, function = _config_function(template)
    variables = function["Properties"]["Environment"]["Variables"]
    assert variables["DISTRIBUTION_ID"] == {"Ref": _distribution_id(template)}


def test_the_generator_may_invalidate_only_its_own_distribution(template):
    logical_id, function = _config_function(template)
    role = function["Properties"]["Role"]["Fn::GetAtt"][0]
    policies = [
        res
        for res in template.find_resources("AWS::IAM::Policy").values()
        if {"Ref": role} in res["Properties"]["Roles"]
    ]
    statements = [s for p in policies for s in p["Properties"]["PolicyDocument"]["Statement"]]
    invalidations = [s for s in statements if "cloudfront:CreateInvalidation" in str(s["Action"])]
    assert len(invalidations) == 1, logical_id
    (statement,) = invalidations
    assert statement["Action"] == "cloudfront:CreateInvalidation"
    rendered = json.dumps(statement["Resource"])
    assert _distribution_id(template) in rendered
    assert "*" not in rendered


def _buildspec(template) -> str:
    (project,) = template.find_resources("AWS::CodeBuild::Project").values()
    return project["Properties"]["Source"]["BuildSpec"]


def test_the_build_lets_the_edge_keep_index_html_for_60_seconds(template):
    commands = json.loads(_buildspec(template))["phases"]["post_build"]["commands"]
    (upload,) = [c for c in commands if "dist/index.html" in c]
    assert "--cache-control 'public,max-age=0,s-maxage=60,must-revalidate'" in upload


def test_the_build_invalidates_the_root_and_index_html(template):
    commands = json.loads(_buildspec(template))["phases"]["post_build"]["commands"]
    (invalidation,) = [c for c in commands if "create-invalidation" in c]
    for path in ("'/'", "'/index.html'", "'/aws-exports.json'"):
        assert path in invalidation
