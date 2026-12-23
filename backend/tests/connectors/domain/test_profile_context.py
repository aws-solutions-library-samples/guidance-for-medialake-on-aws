"""The ``webhook.context`` block: declared templates, refused unknown facts, rendering."""

from __future__ import annotations

import copy

import pytest

from connectors.domain.declaration import (
    DeclarationError,
    declaration_of,
    webhook_needs_own_key,
)
from connectors.domain.profile_context import ContextError, render_profile_context
from tests._support import fake_landing

#: The shared ``fake-landing`` type, with the two extra settings these tests render from.
_TEMPLATE = fake_landing.template()
_TEMPLATE["parameters"] = [
    *_TEMPLATE["parameters"],
    {"name": "bucket", "type": "text", "label": "x"},
    {"name": "retries", "type": "number", "label": "n"},
]

_FACTS = {
    "endpoint_url": "https://hooks.example/connectors/abc",
    "connector_short_id": "1a2b3c4d",
    "aws_account_id": "123456789012",
    "role_name": "ml-dev-connector-1a2b3c4d",
    "settings": {"projectId": "demo-project"},
}


def _template(**context):
    template = copy.deepcopy(_TEMPLATE)
    template["webhook"]["context"] = context
    return template


def test_a_declared_context_is_rendered_from_the_facts_and_settings():
    declaration = declaration_of(_TEMPLATE, strict=True)
    assert render_profile_context(declaration, _FACTS) == {
        "audience": "https://hooks.example/connectors/abc",
        "sender": "push-1a2b3c4d@demo-project.example",
    }


def test_every_known_fact_can_be_named():
    template = _template(
        audience="{endpoint_url}|{connector_short_id}|{aws_account_id}|{role_name}"
    )
    rendered = render_profile_context(declaration_of(template, strict=True), _FACTS)
    assert rendered == {
        "audience": "https://hooks.example/connectors/abc|1a2b3c4d|123456789012|"
        "ml-dev-connector-1a2b3c4d"
    }


def test_a_type_without_a_context_renders_nothing():
    template = copy.deepcopy(_TEMPLATE)
    del template["webhook"]["context"]
    assert render_profile_context(declaration_of(template, strict=True), _FACTS) == {}
    assert render_profile_context(declaration_of({"parameters": []}), _FACTS) == {}


@pytest.mark.parametrize(
    "context",
    [
        {"audience": "{endpoint}"},  # not a known fact
        {"audience": "{aws_region}"},  # a real fact elsewhere, not in this closed list
        {"sender": "{setting:missing}@x"},  # a setting the type does not declare
        {"sender": "{setting:}"},
        {"audience": "{Endpoint_url}"},
        {"audience": "{endpoint_url"},  # unmatched brace
        {"audience": "endpoint_url}"},
        {"audience": ""},
        {"audience": 5},
        {"audience": "x" * 513},
        {"unknown_field": "{endpoint_url}"},
        {},
    ],
)
def test_an_unknown_placeholder_or_field_is_refused_when_the_type_is_read(context):
    with pytest.raises(DeclarationError):
        declaration_of(_template(**context), strict=True)


def test_a_refused_context_reads_as_undeclared_when_not_strict():
    assert not declaration_of(_template(audience="{nope}"), strict=False).declared


def test_the_context_must_be_a_map():
    template = copy.deepcopy(_TEMPLATE)
    template["webhook"]["context"] = ["{endpoint_url}"]
    with pytest.raises(DeclarationError, match="map"):
        declaration_of(template, strict=True)


@pytest.mark.parametrize("missing", ["endpoint_url", "connector_short_id"])
def test_a_missing_fact_is_refused_at_render_time(missing):
    declaration = declaration_of(_TEMPLATE, strict=True)
    facts = {k: v for k, v in _FACTS.items() if k != missing}
    with pytest.raises(ContextError, match=missing):
        render_profile_context(declaration, facts)


@pytest.mark.parametrize("value", [None, "", 3.5, ["x"], {"a": 1}])
def test_a_setting_that_is_not_a_plain_value_is_refused_at_render_time(value):
    declaration = declaration_of(_TEMPLATE, strict=True)
    with pytest.raises(ContextError, match="projectId"):
        render_profile_context(declaration, {**_FACTS, "settings": {"projectId": value}})


def test_a_setting_value_with_a_control_character_is_refused():
    declaration = declaration_of(_TEMPLATE, strict=True)
    with pytest.raises(ContextError, match="control"):
        render_profile_context(declaration, {**_FACTS, "settings": {"projectId": "a\nb"}})


def test_a_rendered_value_that_is_too_long_is_refused():
    declaration = declaration_of(_TEMPLATE, strict=True)
    with pytest.raises(ContextError, match="longer"):
        render_profile_context(declaration, {**_FACTS, "settings": {"projectId": "p" * 600}})


def test_text_in_a_fact_is_never_read_as_a_placeholder():
    declaration = declaration_of(_TEMPLATE, strict=True)
    facts = {**_FACTS, "settings": {"projectId": "{endpoint_url}"}}
    assert render_profile_context(declaration, facts)["sender"].endswith("@{endpoint_url}.example")


# ----------------------------------------------------------------- the key rule


def _key_template(*, setup_secrets=None, keys_from=None, notify=True):
    template = copy.deepcopy(_TEMPLATE)
    template.pop("setup")  # each case adds its own, with the ``setup`` capability
    template["capabilities"] = ["poll", *(["notify"] if notify else [])]
    if not notify:
        del template["webhook"]
    if keys_from:
        template["parameters"].append(
            {"name": "integ", "type": "integration_reference", "label": "i"}
        )
        template["webhook"]["signing_keys_from"] = "integ"
    if setup_secrets is not None:
        template["capabilities"].append("setup")
        template["setup"] = {
            "kind": "git",
            "path": "customer/",
            "values": [{"name": "aws_account_id", "from": "aws_account_id"}],
            "secrets": setup_secrets,
        }
    return template


@pytest.mark.parametrize(
    ("template", "expected"),
    [
        (_key_template(), True),
        (_key_template(setup_secrets=[{"name": "eventKey", "from": "webhook_key"}]), True),
        (_key_template(setup_secrets=[]), False),
        (_key_template(keys_from=True), False),
        (_key_template(notify=False), False),
    ],
)
def test_the_platform_makes_a_key_only_where_the_type_uses_one(template, expected):
    assert webhook_needs_own_key(declaration_of(template, strict=True)) is expected
