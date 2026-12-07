"""Mapping, policy rules and identifiers."""

from __future__ import annotations

import pytest

from shared_utilities.webhooks.verifiers import AuthPolicy, VerifierSpec
from webhooks.domain import ids
from webhooks.domain.mapping import MappingError, apply_mapping, compile_mapping
from webhooks.domain.models import (
    Endpoint,
    EndpointKind,
    EndpointMapping,
    EndpointSecret,
    EndpointStatus,
    EndpointTarget,
    PlatformWebhookLimits,
    TenantWebhookSettings,
)
from webhooks.domain.policy_rules import (
    PolicyNotPermitted,
    check_policy_permitted,
    validate_policy_for_save,
)

JSON = "application/json"


class TestMapping:
    def test_empty_mapping_accepts_any_body(self):
        assert (
            apply_mapping(EndpointMapping(), b"\x00binary", "application/octet-stream").params == {}
        )

    def test_missing_fields_are_omitted_not_null(self):
        out = apply_mapping(EndpointMapping(params={"a": "x.y", "b": "z"}), b'{"z": 1}', JSON)
        assert out.params == {"b": 1}

    def test_subject_must_be_ids(self):
        with pytest.raises(MappingError) as exc:
            apply_mapping(EndpointMapping(subject="url"), b'{"url":"https://evil/x"}', JSON)
        assert exc.value.code == "subject_invalid"

    def test_reserved_names_refused(self):
        for name in ("tenant_id", "taskToken", "source_location"):
            with pytest.raises(ValueError):
                EndpointMapping(params={name: "a"})

    def test_bad_expression_refused_at_save(self):
        with pytest.raises(MappingError) as exc:
            compile_mapping(EndpointMapping(params={"a": "[[["}))
        assert exc.value.code == "mapping_invalid"

    def test_non_json_body_with_mapping(self):
        with pytest.raises(MappingError) as exc:
            apply_mapping(
                EndpointMapping(params={"a": "a"}), b"a=1", "application/x-www-form-urlencoded"
            )
        assert exc.value.code == "body_not_json"

    def test_output_budget(self):
        body = ('{"big": "' + "x" * 70_000 + '"}').encode()
        with pytest.raises(MappingError) as exc:
            apply_mapping(EndpointMapping(params={"big": "big"}), body, JSON)
        assert exc.value.code == "mapping_too_large"


def _endpoint(*specs, secrets=()) -> Endpoint:
    return Endpoint(
        endpoint_id=ids.new_endpoint_id(),
        tenant_id="t",
        kind=EndpointKind.TRIGGER,
        status=EndpointStatus.ACTIVE,
        target=EndpointTarget(pipeline_id="p", trigger_instance_id="n"),
        auth=AuthPolicy(mode="all", verifiers=[VerifierSpec(**s) for s in specs]),
        secrets=list(secrets),
    )


BEARER = {"type": "bearer", "config": {"secretRef": "i"}}
IP = {"type": "ip_allowlist", "config": {"cidrs": ["10.0.0.0/8"]}}
URL = {"type": "url_secret", "config": {"acknowledged": True}}
SECRET = EndpointSecret(ref="i", secret_arn="arn:x")


class TestPolicyRules:
    def test_url_secret_needs_platform_and_tenant(self):
        ep = _endpoint(URL)
        for platform_ok, tenant_ok in ((False, True), (True, False)):
            with pytest.raises(PolicyNotPermitted):
                check_policy_permitted(
                    ep.auth,
                    PlatformWebhookLimits(allow_url_secret_auth=platform_ok),
                    TenantWebhookSettings(allow_url_secret_auth=tenant_ok),
                )
        check_policy_permitted(
            ep.auth,
            PlatformWebhookLimits(allow_url_secret_auth=True),
            TenantWebhookSettings(allow_url_secret_auth=True),
        )

    def test_tenant_subset_of_platform(self):
        ep = _endpoint(BEARER)
        with pytest.raises(PolicyNotPermitted) as exc:
            check_policy_permitted(
                ep.auth,
                PlatformWebhookLimits(),
                TenantWebhookSettings(allowed_verifiers=frozenset({"hmac"})),
            )
        assert exc.value.code == "verifier_not_allowed"

    def test_require_signature_all_mode(self):
        tenant = TenantWebhookSettings(require_signature=True)
        with pytest.raises(PolicyNotPermitted):
            check_policy_permitted(_endpoint(IP).auth, PlatformWebhookLimits(), tenant)
        check_policy_permitted(_endpoint(BEARER, IP).auth, PlatformWebhookLimits(), tenant)

    def test_require_signature_any_mode_needs_every_alternative(self):
        policy = AuthPolicy(mode="any", verifiers=[VerifierSpec(**BEARER), VerifierSpec(**IP)])
        with pytest.raises(PolicyNotPermitted):
            check_policy_permitted(
                policy, PlatformWebhookLimits(), TenantWebhookSettings(require_signature=True)
            )

    def test_save_requires_resolved_secret(self):
        with pytest.raises(PolicyNotPermitted) as exc:
            validate_policy_for_save(
                _endpoint(BEARER), PlatformWebhookLimits(), TenantWebhookSettings()
            )
        assert exc.value.code == "secret_unresolved"
        validate_policy_for_save(
            _endpoint(BEARER, secrets=[SECRET]), PlatformWebhookLimits(), TenantWebhookSettings()
        )


class TestIds:
    def test_endpoint_id_shape_and_entropy(self):
        generated = {ids.new_endpoint_id() for _ in range(1000)}
        assert len(generated) == 1000
        assert all(ids.is_endpoint_id(i) for i in generated)
        assert not ids.is_endpoint_id("whk_short")

    def test_dedupe_key_precedence(self):
        a = ids.dedupe_key(idempotency_key="k", sender_delivery_id="s", body_sha256="b")
        b = ids.dedupe_key(idempotency_key="k", sender_delivery_id="other", body_sha256="c")
        c = ids.dedupe_key(idempotency_key=None, sender_delivery_id="s", body_sha256="b")
        assert a == b
        assert a != c

    def test_execution_name_deterministic_and_scoped_to_endpoint(self):
        assert ids.execution_name("p", "whk_a", "k") == ids.execution_name("p", "whk_a", "k")
        assert ids.execution_name("p", "whk_a", "k") != ids.execution_name("p", "whk_b", "k")
        assert len(ids.execution_name("p" * 63, "whk_a", "k")) <= 80
