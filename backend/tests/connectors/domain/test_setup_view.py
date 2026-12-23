"""The body of ``GET /connectors/{id}/setup``, built from the declaration alone."""

from __future__ import annotations

import base64
import json

import pytest

from connectors.domain.declaration import declaration_of
from connectors.domain.setup_view import SetupViewInvalid, pack, setup_view
from connectors.domain.storage_blocks import FROM_FACTS, Setup, SetupSecret, SetupValue

_TEXT = {"type": "text", "label": "x"}

_TEMPLATE = {
    "parameters": [
        {"name": "sourceBucket", **_TEXT},
        {"name": "projectId", **_TEXT},
        {"name": "clientId", **_TEXT},
        {"name": "audience", **_TEXT},
    ],
    "capabilities": ["poll", "notify", "setup"],
    "source_storage": {"provider": "gcs", "bucket": "sourceBucket", "account": "projectId"},
    "setup": {
        "kind": "git",
        "path": "customer/",
        "values": [
            {"name": "aws_account_id", "from": "aws_account_id"},
            {"name": "bucket_name", "from": "setting:sourceBucket"},
            {"name": "endpoint", "from": "endpoint_url"},
        ],
        "pack": "medialake_setup",
        "secrets": [{"name": "eventKey", "from": "webhook_key"}],
        "outputs": ["clientId", "audience"],
    },
}

DECLARATION = declaration_of(_TEMPLATE, strict=True)

FACTS = {
    "aws_account_id": "123456789012",
    "aws_region": "us-east-1",
    "role_name": "ml2-dev-connector-11111111-role",
    "role_arn": "arn:aws:iam::123456789012:role/ml2-dev-connector-11111111-role",
    "endpoint_url": "https://api.example.test/hooks/11111111",
    "connector_short_id": "11111111",
    "oidc_issuer_url": "https://oidc.example.test/",
    "template_repo": "https://github.com/example/repo",
    "template_ref": "v1.2.3",
    "template_dir": "extensions/connectors/example/1.0.0",
}

RECORD = {
    "connector_id": "11111111-aaaa",
    "config": {"sourceBucket": "their-bucket", "projectId": "proj-1"},
}


def _view(record=RECORD, declaration=DECLARATION, facts=FACTS):
    return setup_view(record, declaration, facts)


class TestView:
    def test_a_git_template_names_repo_path_and_ref(self):
        assert _view()["template"] == {
            "repo": "https://github.com/example/repo",
            "path": "extensions/connectors/example/1.0.0/customer/",
            "ref": "v1.2.3",
        }

    def test_the_path_is_the_declared_one_without_a_directory_fact(self):
        facts = {k: v for k, v in FACTS.items() if k != "template_dir"}
        assert _view(facts=facts)["template"]["path"] == "customer/"

    def test_a_file_template_is_a_download_when_the_package_published_it(self):
        template = {**_TEMPLATE, "setup": {**_TEMPLATE["setup"], "kind": "file"}}
        view = _view(
            declaration=declaration_of(template, strict=True),
            facts={**FACTS, "template_published": "true"},
        )
        assert view["template"] == {"download": True}
        assert view["kind"] == "file"

    def test_a_file_template_that_was_not_published_is_not_a_download(self):
        template = {**_TEMPLATE, "setup": {**_TEMPLATE["setup"], "kind": "file"}}
        declaration = declaration_of(template, strict=True)
        assert _view(declaration=declaration)["template"] == {"download": False}
        facts = {**FACTS, "template_published": "false"}
        assert _view(declaration=declaration, facts=facts)["template"] == {"download": False}

    def test_a_git_template_ignores_the_published_fact(self):
        view = _view(facts={**FACTS, "template_published": "true"})
        assert "download" not in view["template"]

    def test_the_provider_and_kind(self):
        view = _view()
        assert (view["provider"], view["kind"]) == ("gcs", "git")

    def test_values_come_from_facts_and_settings_in_declared_order(self):
        assert _view()["values"] == [
            {"name": "aws_account_id", "value": "123456789012"},
            {"name": "bucket_name", "value": "their-bucket"},
            {"name": "endpoint", "value": "https://api.example.test/hooks/11111111"},
        ]

    def test_a_setting_that_is_not_set_is_an_empty_value(self):
        view = _view(record={"config": {}})
        assert view["values"][1] == {"name": "bucket_name", "value": ""}

    def test_a_number_or_boolean_setting_is_text(self):
        template = {
            "parameters": [
                {"name": "n", "type": "number", "label": "n"},
                {"name": "b", "type": "boolean", "label": "b"},
            ],
            "capabilities": ["setup"],
            "setup": {
                "kind": "file",
                "path": "c",
                "values": [
                    {"name": "n", "from": "setting:n"},
                    {"name": "b", "from": "setting:b"},
                ],
            },
        }
        view = _view(
            record={"config": {"n": 5, "b": True}},
            declaration=declaration_of(template, strict=True),
        )
        assert [v["value"] for v in view["values"]] == ["5", "true"]

    def test_the_pack_is_one_base64_json_value_of_the_values(self):
        view = _view()
        assert view["pack"]["name"] == "medialake_setup"
        decoded = json.loads(base64.b64decode(view["pack"]["value"]))
        assert decoded == {
            "aws_account_id": "123456789012",
            "bucket_name": "their-bucket",
            "endpoint": "https://api.example.test/hooks/11111111",
        }
        assert list(decoded) == ["aws_account_id", "bucket_name", "endpoint"]

    def test_there_is_no_pack_when_none_is_declared(self):
        template = {**_TEMPLATE, "setup": {**_TEMPLATE["setup"]}}
        del template["setup"]["pack"]
        assert "pack" not in _view(declaration=declaration_of(template, strict=True))

    def test_pack_is_deterministic_and_unicode_safe(self):
        assert pack({"a": "1", "b": "é"}) == pack({"a": "1", "b": "é"})
        assert json.loads(base64.b64decode(pack({"b": "é"}))) == {"b": "é"}

    def test_secrets_are_names_only(self):
        assert _view()["secrets"] == ["eventKey"]

    def test_outputs_say_whether_they_are_set(self):
        record = {"config": {**RECORD["config"], "clientId": "abc", "audience": ""}}
        assert _view(record=record)["outputs"] == [
            {"name": "clientId", "set": True},
            {"name": "audience", "set": False},
        ]
        assert _view()["outputs"] == [
            {"name": "clientId", "set": False},
            {"name": "audience", "set": False},
        ]

    def test_an_output_value_is_never_shown(self):
        record = {"config": {**RECORD["config"], "clientId": "the-client-id-value"}}
        assert "the-client-id-value" not in json.dumps(_view(record=record))

    def test_the_view_is_json(self):
        json.dumps(_view())

    def test_the_input_is_not_changed(self):
        facts = dict(FACTS)
        record = {"config": dict(RECORD["config"])}
        _view(record=record, facts=facts)
        assert facts == FACTS and record == {"config": RECORD["config"]}


class TestRefusals:
    def test_a_type_without_setup(self):
        plain = declaration_of({"parameters": [], "capabilities": []}, strict=True)
        with pytest.raises(SetupViewInvalid, match="no setup"):
            _view(declaration=plain)

    @pytest.mark.parametrize("missing", ["aws_account_id", "endpoint_url"])
    def test_a_fact_the_declaration_needs_is_missing(self, missing):
        facts = {k: v for k, v in FACTS.items() if k != missing}
        with pytest.raises(SetupViewInvalid, match=missing):
            _view(facts=facts)

    @pytest.mark.parametrize("missing", ["template_repo", "template_ref"])
    def test_a_git_template_needs_its_repo_and_ref(self, missing):
        facts = {k: v for k, v in FACTS.items() if k != missing}
        with pytest.raises(SetupViewInvalid, match=missing):
            _view(facts=facts)

    def test_a_fact_the_declaration_does_not_use_is_not_needed(self):
        facts = {k: v for k, v in FACTS.items() if k not in ("role_arn", "oidc_issuer_url")}
        assert _view(facts=facts)["values"]

    def test_a_from_it_does_not_know_is_refused(self):
        bad = Setup(kind="file", path="c", values=(SetupValue("x", "tenant_id"),))
        declaration = type("D", (), {"setup": bad, "source_storage": None})()
        with pytest.raises(SetupViewInvalid, match="unknown value source 'tenant_id'"):
            _view(declaration=declaration)

    def test_an_empty_setting_name_is_refused(self):
        bad = Setup(kind="file", path="c", values=(SetupValue("x", "setting:"),))
        declaration = type("D", (), {"setup": bad, "source_storage": None})()
        with pytest.raises(SetupViewInvalid, match="unknown value source"):
            _view(declaration=declaration)

    def test_an_unknown_kind_is_refused(self):
        bad = Setup(kind="zip", path="c")
        declaration = type("D", (), {"setup": bad, "source_storage": None})()
        with pytest.raises(SetupViewInvalid, match="unknown setup kind"):
            _view(declaration=declaration)

    def test_a_structured_setting_is_refused(self):
        with pytest.raises(SetupViewInvalid, match="plain value"):
            _view(record={"config": {"sourceBucket": {"a": 1}}})

    def test_a_secret_in_the_facts_is_refused_and_never_shown(self):
        with pytest.raises(SetupViewInvalid, match="secret"):
            _view(facts={**FACTS, "webhook_key": "s3cr3t-key-value"})

    def test_a_secret_declaration_does_not_pull_a_value(self):
        # The secret's value is nowhere in the inputs, so it cannot be in the view.
        declaration = type(
            "D",
            (),
            {
                "setup": Setup(
                    kind="file", path="c", secrets=(SetupSecret("eventKey", "webhook_key"),)
                ),
                "source_storage": None,
            },
        )()
        view = _view(declaration=declaration)
        assert view["secrets"] == ["eventKey"] and view["provider"] is None


def test_every_fact_in_the_closed_list_can_be_a_value():
    values = [{"name": f"v{i}", "from": name} for i, name in enumerate(FROM_FACTS)]
    template = {
        "parameters": [],
        "capabilities": ["setup"],
        "setup": {"kind": "file", "path": "c", "values": values},
    }
    view = _view(declaration=declaration_of(template, strict=True))
    assert [v["value"] for v in view["values"]] == [FACTS[name] for name in FROM_FACTS]
