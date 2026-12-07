"""UploadsServiceStack — the managed-intake alias seeder's IAM, and its boundary.

The seeder writes only the uploads domain's alias table. The managed connector is
the connectors domain's own seed (ConnectorServiceStack).
"""

import os
from pathlib import Path

import pytest
from aws_cdk import App, Environment, assertions

from stacks.uploads_service_stack import UploadsServiceStack, UploadsServiceStackProps

_HANDLER = Path(__file__).parents[2] / "custom_resources" / "seed_managed_intake" / "handler.py"

_BOTO_TO_IAM = {
    "put_item": "dynamodb:PutItem",
    "get_item": "dynamodb:GetItem",
    "update_item": "dynamodb:UpdateItem",
    "delete_item": "dynamodb:DeleteItem",
    "query": "dynamodb:Query",
}


@pytest.fixture(autouse=True)
def _backend_symlink():
    """Resolve 'backend/src/...' entry paths from infra/ (as the other stack tests do)."""
    link_dir = os.path.join(os.getcwd(), "backend")
    src = os.path.join(link_dir, "src")
    created = False
    if not os.path.exists(link_dir):
        os.makedirs(link_dir, exist_ok=True)
        os.symlink(os.path.join("..", "..", "backend", "src"), src)
        created = True
    yield
    if created:
        os.unlink(src)
        os.rmdir(link_dir)


def _as_list(value):
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


@pytest.fixture(scope="module")
def template():
    app = App()
    stack = UploadsServiceStack(
        app,
        "TestUploads",
        props=UploadsServiceStackProps(
            environment="dev", resource_prefix="medialake", event_bus_name="medialake-dev-events"
        ),
        env=Environment(account="123456789012", region="us-east-1"),
    )
    return assertions.Template.from_stack(stack)


def _connectors_table_actions(template) -> set[str]:
    actions: set[str] = set()
    for policy in template.find_resources("AWS::IAM::Policy").values():
        for stmt in policy["Properties"]["PolicyDocument"]["Statement"]:
            resources = " ".join(str(r) for r in _as_list(stmt.get("Resource")))
            if "table/medialake-dev-connectors" in resources:
                actions.update(_as_list(stmt["Action"]))
    return actions


def _seed_role_statements(template) -> list[dict]:
    return [
        stmt
        for policy in template.find_resources("AWS::IAM::Policy").values()
        if "SeedManagedIntakeFn" in str(policy["Properties"].get("Roles"))
        for stmt in policy["Properties"]["PolicyDocument"]["Statement"]
    ]


def test_the_seeder_never_touches_the_connectors_domain(template):
    """The connectors domain seeds the managed connector; this seeder writes only the
    uploads domain's alias table and invokes nothing."""
    statements = _seed_role_statements(template)
    assert statements
    rendered = str(statements)
    assert "connectors" not in rendered
    assert "lambda:InvokeFunction" not in rendered
    assert "lambda_client" not in _HANDLER.read_text()


def test_the_uploads_api_can_use_the_intake_bucket_key(template):
    # Found live on a test deployment: alias presign 200, S3 PUT 403 — "uploads-api is not
    # authorized to perform: kms:GenerateDataKey". The intake bucket is SSE-KMS
    # under the core key and the presigned URL is signed by the API role.
    statements = [
        stmt
        for policy in template.find_resources("AWS::IAM::Policy").values()
        if "UploadsApi" in str(policy["Properties"].get("Roles"))
        for stmt in policy["Properties"]["PolicyDocument"]["Statement"]
    ]
    kms = [s for s in statements if "kms:GenerateDataKey" in _as_list(s["Action"])]
    assert kms, "uploads API role has no kms:GenerateDataKey statement"
    actions = set(_as_list(kms[0]["Action"]))
    assert {"kms:GenerateDataKey", "kms:Decrypt"} <= actions
    # Scoped to the core key resolved from SSM — never '*'.
    assert kms[0]["Resource"] != "*"
    assert "core/kms-key-arn" in str(template.to_json()["Parameters"])


def test_the_uploads_api_reads_connectors_only_through_their_api(template):
    """Connector-targeted uploads read GET /connectors and GET /connectors/{id} on the
    uploads service's identity; nothing in this stack may touch the connectors table."""
    statements = [
        stmt
        for policy in template.find_resources("AWS::IAM::Policy").values()
        for stmt in policy["Properties"]["PolicyDocument"]["Statement"]
    ]
    assert not [s for s in statements if "medialake-dev-connectors" in str(s.get("Resource"))]
    invoke = [s for s in statements if "execute-api:Invoke" in _as_list(s["Action"])]
    assert any("/v1/GET/connectors*" in str(s["Resource"]) for s in invoke)
    envs = [
        fn["Properties"].get("Environment", {}).get("Variables", {})
        for fn in template.find_resources("AWS::Lambda::Function").values()
    ]
    assert not any("CONNECTORS_TABLE_NAME" in env for env in envs)
