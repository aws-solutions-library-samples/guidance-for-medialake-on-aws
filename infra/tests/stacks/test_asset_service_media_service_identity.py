"""The media Lambda's live-source wiring (live-source-tams-playback design).

The media Lambda serves a live-source asset as TAMS. It checks the viewer with the
viewer's own token, then finds the store credential with two signed calls as the
``media-service`` identity (``GET /v1/connectors/{id}``, ``POST
/v1/integrations/{id}/resolve``) and reads the secret. These tests pin what that needs
and nothing more:

* its role, and only its role, is bound to ``media-service`` — the per-role
  ``medialake:service-ids`` tag must win over the stack-wide AssetServiceStack ids
  that ``infra/app.py`` tags every role of the stack with;
* ``execute-api:Invoke`` on exactly those two routes;
* ``secretsmanager:GetSecretValue`` on the deployment's integration secret path only;
* the API base URL (with the ``/v1`` stage).
"""

from __future__ import annotations

import pytest
from aws_cdk import App, Environment, Tags
from aws_cdk.assertions import Template

from constants import ServiceIdentity
from stacks.asset_service_stack import AssetServiceStack, AssetServiceStackProps
from stacks.core_stack import CoreStack, CoreStackProps

STACK_IDS = ServiceIdentity.tag_value(ServiceIdentity.ids_for_stack("AssetServiceStack"))


@pytest.fixture(scope="module")
def template() -> Template:
    app = App()
    env = Environment(account="123456789012", region="us-east-1")
    CoreStack(
        app,
        "Core-dev",
        props=CoreStackProps(environment="dev", resource_prefix="mlake"),
        env=env,
    )
    stack = AssetServiceStack(
        app,
        "Asset-dev",
        props=AssetServiceStackProps(
            environment="dev",
            resource_prefix="mlake",
            event_bus_name="mlake-dev-events",
        ),
        env=env,
    )
    # What infra/app.py's per-stack loop does to every role of this stack.
    Tags.of(stack).add(
        ServiceIdentity.SERVICE_IDS_TAG, STACK_IDS, include_resource_types=["AWS::IAM::Role"]
    )
    return Template.from_stack(stack)


def _media_function(template: Template) -> dict:
    functions = template.find_resources("AWS::Lambda::Function")
    matches = [
        resource
        for resource in functions.values()
        if "MEDIA_SIGNING_KEY_SECRET_NAME"
        in (resource["Properties"].get("Environment", {}).get("Variables") or {})
    ]
    assert len(matches) == 1, "exactly one function (the media Lambda) signs media sessions"
    return matches[0]


def _role_logical_id(function: dict) -> str:
    role = function["Properties"]["Role"]
    return role["Fn::GetAtt"][0]


def _service_ids(role: dict) -> str | None:
    for tag in role["Properties"].get("Tags", []):
        if tag["Key"] == ServiceIdentity.SERVICE_IDS_TAG:
            return tag["Value"]
    return None


def test_the_media_role_acts_as_media_service_only(template):
    """No assets identity. Beside ``media-service`` it carries the release flags reader,
    as every role of the stack does: that one reads the flag list and nothing else."""
    function = _media_function(template)
    role = template.find_resources("AWS::IAM::Role")[_role_logical_id(function)]
    assert _service_ids(role) == "media-service release-flags-reader"
    stack_only = set(STACK_IDS.split()) - {ServiceIdentity.RELEASE_FLAGS_READER}
    assert stack_only.isdisjoint(_service_ids(role).split())


def test_no_other_role_of_the_stack_acts_as_media_service(template):
    media_role = _role_logical_id(_media_function(template))
    for logical_id, role in template.find_resources("AWS::IAM::Role").items():
        if logical_id == media_role:
            continue
        ids = (_service_ids(role) or "").split()
        assert "media-service" not in ids, logical_id


def test_the_assets_roles_keep_the_stack_identities(template):
    """The per-role binding narrows one role; it does not strip the rest of the stack."""
    roles = template.find_resources("AWS::IAM::Role")
    assert any(_service_ids(role) == STACK_IDS for role in roles.values())


def test_the_media_lambda_reaches_the_api(template):
    variables = _media_function(template)["Properties"]["Environment"]["Variables"]
    assert "SOURCE_LIVE_SEGMENTS" not in variables  # the HLS window is gone
    # The full invoke URL (incl. /v1) resolved from SSM, like the Assets API's.
    base_url = variables["PLATFORM_API_BASE_URL"]
    assert isinstance(base_url, dict) and "Ref" in base_url


def _statements_for(template: Template, role_logical_id: str) -> list[dict]:
    statements: list[dict] = []
    for policy in template.find_resources("AWS::IAM::Policy").values():
        roles = policy["Properties"].get("Roles", [])
        if {"Ref": role_logical_id} in roles:
            statements += policy["Properties"]["PolicyDocument"]["Statement"]
    return statements


def _resources(statement: dict) -> list:
    resource = statement["Resource"]
    return resource if isinstance(resource, list) else [resource]


def test_the_media_lambda_may_invoke_only_the_credential_routes(template):
    statements = _statements_for(template, _role_logical_id(_media_function(template)))
    invoke = [s for s in statements if s["Action"] == "execute-api:Invoke"]
    assert len(invoke) == 1, invoke
    assert _resources(invoke[0]) == [
        "arn:aws:execute-api:us-east-1:123456789012:*/*/GET/v1/connectors/*",
        "arn:aws:execute-api:us-east-1:123456789012:*/*/POST/v1/integrations/*/resolve",
    ]


def test_the_media_lambda_reads_only_integration_secrets_and_its_signing_key(template):
    statements = _statements_for(template, _role_logical_id(_media_function(template)))
    reads = [
        resource
        for s in statements
        if s["Action"] == "secretsmanager:GetSecretValue"
        for resource in _resources(s)
    ]
    integration = "arn:aws:secretsmanager:us-east-1:123456789012:secret:mlake-dev/*/integration/*"
    assert integration in reads
    # The other read is the media signing key, scoped by its name.
    others = [r for r in reads if r != integration]
    assert len(others) == 1 and "integration" not in str(others[0]), others
    assert not any(s["Action"] == "kms:Decrypt" for s in statements)  # no CMK configured


def test_a_configured_integrations_key_is_decryptable_through_secrets_manager_only():
    app = App()
    env = Environment(account="123456789012", region="us-east-1")
    CoreStack(
        app, "Core-dev", props=CoreStackProps(environment="dev", resource_prefix="mlake"), env=env
    )
    key = "arn:aws:kms:us-east-1:123456789012:key/1111aaaa-2222-3333-4444-555566667777"
    stack = AssetServiceStack(
        app,
        "Asset-dev",
        props=AssetServiceStackProps(
            environment="dev",
            resource_prefix="mlake",
            event_bus_name="mlake-dev-events",
            integrations_cmk_arn=key,
        ),
        env=env,
    )
    template = Template.from_stack(stack)
    statements = _statements_for(template, _role_logical_id(_media_function(template)))
    (decrypt,) = [s for s in statements if s["Action"] == "kms:Decrypt"]
    assert decrypt["Resource"] == key
    assert decrypt["Condition"] == {
        "StringEquals": {"kms:ViaService": "secretsmanager.us-east-1.amazonaws.com"}
    }
