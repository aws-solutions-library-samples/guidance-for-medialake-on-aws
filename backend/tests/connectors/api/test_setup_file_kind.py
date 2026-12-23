"""The setup of a type whose customer deploys a file (``setup.kind: file``), with the six
values, one secret and one output the Azure type declares (design A.9).

Two declarations run the same checks:

* ``fake-landing`` with ``kind: file`` and the same six values, secret and output (always);
* the real ``azure-blob`` type definition, when
  ``extensions/connectors/azure-blob/1.0.0/template.yaml`` exists in the tree (it is written
  by another part of the build), and skipped with a reason when it does not.

The routes name no connector type; the real definition is only data here.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

from connectors.domain.declaration import declaration_of
from connectors.domain.setup_template import fill_arm_template, parse_template
from tests._support import fake_landing
from tests.connectors.api.test_setup_routes import (  # noqa: F401 (the harness fixture)
    ARTIFACT_BUCKET,
    CONNECTOR,
    TEMPLATE_KEY,
    TENANT,
    _body,
    _setup,
    _template,
    harness,
)

REPO_ROOT = Path(__file__).resolve().parents[4]
REAL_TEMPLATE = REPO_ROOT / "extensions/connectors/azure-blob/1.0.0/template.yaml"
REAL_CUSTOMER_FILE = REPO_ROOT / "extensions/connectors/azure-blob/1.0.0/customer/template.json"

ISSUER = "https://a1d2b0fd-1177-4468-9351-2fexample723.tokens.sts.global.api.aws"
ROLE_ARN = "arn:aws:iam::123456789012:role/ml-connector-role"
ENDPOINT = "https://api.example.test/hooks/abc"
SHORT_ID = "11111111"
EVENT_KEY = "the-event-key-that-must-never-be-served"

#: Design A.9: the six values Media Lake fills in, by name, in the file.
SIX_VALUES = {
    "awsIssuerUrl": ISSUER,
    "awsRoleArn": ROLE_ARN,
    "endpointUrl": ENDPOINT,
    "storageAccountName": "acmestore",
    "containerName": "media",
    "connectorShortId": SHORT_ID,
}

ARM_TEMPLATE = {
    "$schema": "https://schema.management.azure.com/schemas/2019-04-01/deploymentTemplate.json#",
    "contentVersion": "1.0.0.0",
    "parameters": {
        **{name: {"type": "string"} for name in SIX_VALUES},
        "eventKey": {"type": "securestring"},
        "existingSystemTopicName": {"type": "string", "defaultValue": ""},
    },
    "resources": [],
    "outputs": {"clientId": {"type": "string", "value": "x"}},
}

_FAKE_AZURE_SETUP = {
    "kind": "file",
    "path": "customer/",
    "values": [
        {"name": "awsIssuerUrl", "from": "oidc_issuer_url"},
        {"name": "awsRoleArn", "from": "role_arn"},
        {"name": "endpointUrl", "from": "endpoint_url"},
        {"name": "storageAccountName", "from": "setting:storageAccount"},
        {"name": "containerName", "from": "setting:container"},
        {"name": "connectorShortId", "from": "connector_short_id"},
    ],
    "secrets": [{"name": "eventKey", "from": "webhook_key"}],
    "outputs": ["clientId"],
}


def _fake_declaration():
    """``fake-landing`` shaped like the Azure type's setup."""
    text = {"type": "text", "label": "x"}
    template = fake_landing.template(
        parameters=[
            *[p for p in fake_landing.TEMPLATE["parameters"] if p["name"] != "audience"],
            {"name": "storageAccount", "required": True, **text},
            {"name": "container", "required": True, **text},
        ],
        setup=_FAKE_AZURE_SETUP,
        source_storage={
            "provider": "azure-blob",
            "bucket": "container",
            "account": "storageAccount",
        },
    )
    return declaration_of(template, strict=True)


def _real_declaration():
    return declaration_of(yaml.safe_load(REAL_TEMPLATE.read_text(encoding="utf-8")))


@pytest.fixture(
    params=[
        pytest.param(_fake_declaration, id="fake-landing-file-kind"),
        pytest.param(
            _real_declaration,
            id="real-azure-blob-type",
            marks=pytest.mark.skipif(
                not REAL_TEMPLATE.exists(),
                reason=(
                    "extensions/connectors/azure-blob/1.0.0/template.yaml is not in this tree "
                    "yet (another part of the build writes it); the fake-landing variant "
                    "proves the same rules"
                ),
            ),
        ),
    ]
)
def azure_shaped(request, harness, monkeypatch):  # noqa: F811 (the imported fixture)
    harness.declaration = request.param()
    record = harness.repo.records[(TENANT, CONNECTOR)]
    record["config"] = {"storageAccount": "acmestore", "container": "media", "tenantId": "t"}
    record["webhook_key"] = EVENT_KEY
    monkeypatch.setenv("OUTBOUND_OIDC_ISSUER_URL", ISSUER)
    harness.s3.publish(ARM_TEMPLATE)
    return harness


def test_the_view_is_a_file_with_the_six_values_one_secret_name_and_the_client_id_output(
    azure_shaped,
):
    response = _setup(azure_shaped)

    assert response.status_code == 200
    data = _body(response)["data"]
    assert data["kind"] == "file"
    assert data["template"] == {"download": True}
    assert {v["name"]: v["value"] for v in data["values"]} == SIX_VALUES
    assert data["secrets"] == ["eventKey"]
    assert data["outputs"] == [{"name": "clientId", "set": False}]
    assert EVENT_KEY not in response.body


def test_the_view_says_the_deployment_has_not_turned_federation_on_when_there_is_no_issuer(
    azure_shaped, monkeypatch
):
    monkeypatch.delenv("OUTBOUND_OIDC_ISSUER_URL")

    response = _setup(azure_shaped)

    assert response.status_code == 409
    assert _body(response)["error"]["code"] == "SETUP_UNAVAILABLE"


def test_the_download_fills_the_six_values_and_leaves_the_key_out(azure_shaped):
    response = _template(azure_shaped)

    assert response.status_code == 200
    document = json.loads(response.body)
    parameters = document["parameters"]
    assert {name: parameters[name]["defaultValue"] for name in SIX_VALUES} == SIX_VALUES
    assert "defaultValue" not in parameters["eventKey"]
    assert parameters["existingSystemTopicName"]["defaultValue"] == ""
    assert EVENT_KEY not in response.body
    assert response.headers["Content-Disposition"].startswith(
        'attachment; filename="medialake-fake-landing-'
    )
    assert response.headers["Cache-Control"] == "no-store"


def test_the_download_reads_the_object_beside_the_connectors_package(azure_shaped):
    _template(azure_shaped)

    assert ("GetObject", ARTIFACT_BUCKET, TEMPLATE_KEY) in azure_shaped.s3.calls


def test_the_real_customer_file_takes_every_value_the_real_type_declares():
    """The type definition and the file the customer deploys name the same things.

    The two are written apart (``template.yaml`` and ``customer/template.json``): a value the
    type declares with no parameter of that name in the file, a secret that is not a hidden
    parameter, or an output the file does not give would only show at a customer's deploy.
    """
    declaration = _real_declaration()
    setup = declaration.setup
    published = parse_template(REAL_CUSTOMER_FILE.read_bytes())
    values = {value.name: f"value-of-{value.name}" for value in setup.values}
    secrets = [secret.name for secret in setup.secrets]

    filled = fill_arm_template(published, values, secrets=secrets)

    parameters = filled["parameters"]
    assert {name: parameters[name]["defaultValue"] for name in values} == values
    for name in secrets:
        assert parameters[name]["type"].lower().startswith("secure")
        assert "defaultValue" not in parameters[name]
    assert set(setup.outputs) <= set(published["outputs"])
    # Every parameter the file has is filled by Media Lake, typed as a secret, or optional.
    unfilled = [
        name
        for name, parameter in parameters.items()
        if name not in values and name not in secrets and "defaultValue" not in parameter
    ]
    assert unfilled == []
