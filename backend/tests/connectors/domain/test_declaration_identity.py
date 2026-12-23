"""The ``identity.web_identity.audience`` block of a type definition (design A.9)."""

from __future__ import annotations

import copy

import pytest

from connectors.domain.declaration import DeclarationError, declaration_of

AUDIENCE = "api://AzureADTokenExchange"

_BASE = {
    "name": "example",
    "parameters": [{"name": "container", "type": "text", "label": "x", "required": True}],
    "capabilities": ["poll"],
    "landing_bucket": {"ingest": {"connector": "s3", "version": "1.1.0"}},
}


def _template(identity=..., **changes):
    template = copy.deepcopy(_BASE)
    if identity is not ...:
        template["identity"] = identity
    for key, value in changes.items():
        if value is None:
            template.pop(key, None)
        else:
            template[key] = value
    return template


def _refused(template, match):
    with pytest.raises(DeclarationError, match=match):
        declaration_of(template, strict=True)
    # A read path is lenient: the type is reported undeclared, never an exception.
    assert declaration_of(template).declared is False


class TestParsed:
    def test_the_block_is_read(self):
        d = declaration_of(_template({"web_identity": {"audience": AUDIENCE}}), strict=True)
        assert d.identity is not None
        assert d.identity.web_identity_audience == AUDIENCE

    def test_it_is_on_the_wire_as_camel_case(self):
        d = declaration_of(_template({"web_identity": {"audience": AUDIENCE}}), strict=True)
        assert d.as_wire()["identity"] == {"webIdentity": {"audience": AUDIENCE}}

    def test_a_type_without_it_has_none_and_no_wire_key(self):
        d = declaration_of(_template(), strict=True)
        assert d.identity is None
        assert "identity" not in d.as_wire()

    def test_the_longest_audience_is_256_characters(self):
        audience = "a" * 256
        d = declaration_of(_template({"web_identity": {"audience": audience}}), strict=True)
        assert d.identity.web_identity_audience == audience


class TestRefused:
    @pytest.mark.parametrize("audience", ["api://*", "*", "api://x*", "a*b"])
    def test_a_wildcard_audience(self, audience):
        _refused(_template({"web_identity": {"audience": audience}}), "exact")

    @pytest.mark.parametrize("audience", ["", "   ", None, 7, ["a"]])
    def test_an_empty_or_non_text_audience(self, audience):
        _refused(_template({"web_identity": {"audience": audience}}), "non-empty")

    def test_an_audience_over_256_characters(self):
        _refused(_template({"web_identity": {"audience": "a" * 257}}), "256")

    def test_a_type_without_a_landing_bucket(self):
        _refused(
            _template({"web_identity": {"audience": AUDIENCE}}, landing_bucket=None),
            "landing_bucket",
        )

    @pytest.mark.parametrize(
        "identity",
        [
            {},
            {"web_identity": {}},
            {"web_identity": {"audience": AUDIENCE, "extra": 1}},
            {"web_identity": {"audience": AUDIENCE}, "other": {}},
            {"web_identity": AUDIENCE},
            "api://x",
        ],
    )
    def test_any_other_shape(self, identity):
        _refused(_template(identity), "identity")

    def test_identity_without_parameters_is_refused_strictly(self):
        with pytest.raises(DeclarationError, match="identity"):
            declaration_of({"identity": {"web_identity": {"audience": AUDIENCE}}}, strict=True)


class TestTheRoleGetsTheStatementForExactlyThatAudience:
    def test_a_type_with_the_block_names_its_audience(self):
        d = declaration_of(_template({"web_identity": {"audience": AUDIENCE}}), strict=True)
        assert d.token_audience == AUDIENCE

    def test_a_type_without_it_names_none(self):
        assert declaration_of(_template(), strict=True).token_audience == ""


class TestARoleRefreshKeepsIt:
    """An upgrade refreshes the role from its record (``landing_role_grants``); the refresh
    must write the same ``sts:GetWebIdentityToken`` statement a new role was made with."""

    @staticmethod
    def _grants(monkeypatch, declaration):
        import sys
        from pathlib import Path
        from types import SimpleNamespace
        from unittest.mock import MagicMock

        src = Path(__file__).resolve().parents[3] / "src" / "connectors"
        for path in (str(src / "api"), str(src)):
            if path not in sys.path:
                sys.path.insert(0, path)
        stub = MagicMock()
        stub._parse_lambda_layers = lambda: []
        sys.modules.setdefault("handler", stub)
        import provisioning_flow as flow

        monkeypatch.setattr(
            flow,
            "provisioner",
            SimpleNamespace(
                _region="us-east-1",
                account_id="123456789012",
                _names=SimpleNamespace(poll_lambda=lambda connector_id: f"fn-{connector_id[:8]}"),
            ),
        )
        monkeypatch.setattr(
            flow,
            "poll_role_inputs",
            lambda item, decl: {
                "state_pk": "TENANT#t#CONNECTOR#11111111",
                "connectors_table": "ml2-dev-connectors",
                "execute_api_arns": ("arn:aws:execute-api:us-east-1:123456789012:a/prod/*/x",),
            },
        )
        item = {
            "connector_id": "11111111-aaaa-bbbb-cccc-000000000000",
            "tenant_id": "t",
            "landing_bucket_name": "ml2-dev-connector-11111111-x1234567",
            "sqs_queue_arn": "arn:aws:sqs:us-east-1:123456789012:q",
            "dlq_tier1_arn": "arn:aws:sqs:us-east-1:123456789012:dlq",
        }
        return flow.landing_role_grants(item, declaration)

    @staticmethod
    def _sts_statements(grants):
        import json

        from connectors.domain.role_policies import PolicyScope, landing_policy_document

        scope = PolicyScope(
            region="us-east-1",
            account="123456789012",
            deployment="ml2-dev",
            log_group_wildcard="/aws/lambda/ml2-dev-connector-11111111-*",
        )
        return [
            s
            for s in json.loads(landing_policy_document(scope, grants))["Statement"]
            if "sts:GetWebIdentityToken"
            in ([s["Action"]] if isinstance(s["Action"], str) else s["Action"])
        ]

    def test_a_type_with_the_block_keeps_the_statement(self, monkeypatch):
        d = declaration_of(_template({"web_identity": {"audience": AUDIENCE}}), strict=True)
        grants = self._grants(monkeypatch, d)
        assert grants.token_audience == AUDIENCE
        (statement,) = self._sts_statements(grants)
        assert statement["Condition"] == {
            "ForAllValues:StringEquals": {"sts:IdentityTokenAudience": [AUDIENCE]},
            "Null": {"sts:IdentityTokenAudience": "false"},
        }

    def test_a_type_without_the_block_has_no_statement(self, monkeypatch):
        grants = self._grants(monkeypatch, declaration_of(_template(), strict=True))
        assert grants.token_audience == ""
        assert self._sts_statements(grants) == []
