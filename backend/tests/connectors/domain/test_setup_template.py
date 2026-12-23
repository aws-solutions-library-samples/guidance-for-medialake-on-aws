"""``fill_arm_template``: Media Lake's values into a customer ARM template, and no secret."""

from __future__ import annotations

import copy
import json

import pytest

from connectors.domain.setup_template import (
    MAX_TEMPLATE_BYTES,
    SetupTemplateInvalid,
    fill_arm_template,
    parse_template,
)

TEMPLATE = {
    "$schema": "https://schema.management.azure.com/schemas/2019-04-01/deploymentTemplate.json#",
    "contentVersion": "1.0.0.0",
    "parameters": {
        "awsIssuerUrl": {"type": "string"},
        "awsRoleArn": {"type": "string"},
        "endpointUrl": {"type": "string"},
        "eventKey": {"type": "securestring"},
        "settings": {"type": "secureObject"},
        "existingSystemTopicName": {"type": "string", "defaultValue": ""},
    },
    "resources": [],
    "outputs": {"clientId": {"type": "string", "value": "x"}},
}

VALUES = {
    "awsIssuerUrl": "https://issuer.example.test",
    "awsRoleArn": "arn:aws:iam::123456789012:role/r",
    "endpointUrl": "https://api.example.test/hooks/abc",
}


def test_each_named_value_becomes_the_default_of_its_parameter():
    out = fill_arm_template(TEMPLATE, VALUES, secrets=["eventKey"])

    for name, value in VALUES.items():
        assert out["parameters"][name]["defaultValue"] == value
        assert out["parameters"][name]["type"] == "string"


def test_the_input_is_not_changed():
    before = copy.deepcopy(TEMPLATE)

    fill_arm_template(TEMPLATE, VALUES)

    assert before == TEMPLATE


def test_a_parameter_the_declaration_does_not_name_is_left_alone():
    extra = copy.deepcopy(TEMPLATE)
    extra["parameters"]["somethingNew"] = {"type": "string", "defaultValue": "keep"}
    extra["parameters"]["noDefault"] = {"type": "int"}

    out = fill_arm_template(extra, VALUES)

    assert out["parameters"]["somethingNew"] == {"type": "string", "defaultValue": "keep"}
    assert out["parameters"]["noDefault"] == {"type": "int"}
    assert out["parameters"]["existingSystemTopicName"]["defaultValue"] == ""
    assert out["resources"] == [] and out["outputs"] == TEMPLATE["outputs"]


def test_a_template_without_a_named_parameter_is_refused():
    values = {**VALUES, "storageAccountName": "acct"}

    with pytest.raises(SetupTemplateInvalid, match="storageAccountName"):
        fill_arm_template(TEMPLATE, values)


def test_a_template_without_a_parameters_object_is_refused():
    with pytest.raises(SetupTemplateInvalid):
        fill_arm_template({"resources": []}, VALUES)
    with pytest.raises(SetupTemplateInvalid):
        fill_arm_template({"parameters": []}, VALUES)


@pytest.mark.parametrize("name", ["eventKey", "settings"])
def test_a_value_aimed_at_a_secure_parameter_is_refused(name):
    with pytest.raises(SetupTemplateInvalid, match=name):
        fill_arm_template(TEMPLATE, {**VALUES, name: "s3cr3t-value"})


def test_the_secure_type_check_ignores_case():
    template = copy.deepcopy(TEMPLATE)
    template["parameters"]["awsRoleArn"]["type"] = "SecureString"

    with pytest.raises(SetupTemplateInvalid):
        fill_arm_template(template, VALUES)


def test_a_declared_secret_cannot_also_be_a_filled_value():
    with pytest.raises(SetupTemplateInvalid, match="eventKey"):
        fill_arm_template(TEMPLATE, {**VALUES, "eventKey": "k"}, secrets=["eventKey"])


def test_a_declared_secret_that_is_not_a_secure_parameter_is_refused():
    template = copy.deepcopy(TEMPLATE)
    template["parameters"]["eventKey"] = {"type": "string"}

    with pytest.raises(SetupTemplateInvalid, match="eventKey"):
        fill_arm_template(template, VALUES, secrets=["eventKey"])


def test_a_default_a_secure_parameter_already_carries_is_removed():
    template = copy.deepcopy(TEMPLATE)
    template["parameters"]["eventKey"]["defaultValue"] = "leaked-key-value"
    template["parameters"]["settings"]["defaultValue"] = {"k": "leaked-key-value"}

    out = fill_arm_template(template, VALUES, secrets=["eventKey"])

    assert "defaultValue" not in out["parameters"]["eventKey"]
    assert "defaultValue" not in out["parameters"]["settings"]
    assert "leaked-key-value" not in json.dumps(out)


def test_a_value_that_is_not_text_is_refused():
    with pytest.raises(SetupTemplateInvalid):
        fill_arm_template(TEMPLATE, {"awsIssuerUrl": 5})  # type: ignore[dict-item]


def test_no_values_changes_nothing_but_secure_defaults():
    assert fill_arm_template(TEMPLATE, {}) == TEMPLATE


class TestParseTemplate:
    def test_json_object_is_parsed(self):
        assert parse_template(json.dumps(TEMPLATE)) == TEMPLATE
        assert parse_template(json.dumps(TEMPLATE).encode()) == TEMPLATE

    def test_exactly_the_cap_is_accepted(self):
        pad = MAX_TEMPLATE_BYTES - len(json.dumps({"p": ""}))
        raw = json.dumps({"p": "a" * pad})
        assert len(raw) == MAX_TEMPLATE_BYTES

        assert parse_template(raw)["p"] == "a" * pad

    def test_one_byte_over_the_cap_is_refused(self):
        pad = MAX_TEMPLATE_BYTES - len(json.dumps({"p": ""})) + 1

        with pytest.raises(SetupTemplateInvalid, match="larger"):
            parse_template(json.dumps({"p": "a" * pad}))

    @pytest.mark.parametrize("raw", [b"", b"not json", b"[1,2]", b'"text"', b"\xff\xfe", b"{"])
    def test_anything_but_a_json_object_is_refused(self, raw):
        with pytest.raises(SetupTemplateInvalid):
            parse_template(raw)

    def test_yaml_is_not_accepted(self):
        with pytest.raises(SetupTemplateInvalid):
            parse_template(b"parameters:\n  a: 1\n")
