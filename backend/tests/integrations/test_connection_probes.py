"""The probe registry and ``IntegrationService.test_connection``'s probe flow."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any
from unittest.mock import MagicMock

import pytest

from integrations.domain.models import AuditAction
from integrations.domain.probes import (
    DEFAULT_PASS_MESSAGE,
    CheckName,
    CheckStatus,
    DefaultProbe,
    ProbeCheck,
    ProbeExpectations,
    ProbeFacts,
    ProbeKey,
    ProbeOutcome,
    ProbeReason,
    ProbeRegistry,
)
from integrations.domain.services import IntegrationNotFoundError, IntegrationService


@dataclass
class UserCtx:
    tenant_id: str = "t-001"
    user_id: str = "user-001"
    is_service: bool = False
    principal_id: str | None = None


class FakeProbe:
    name = "fake"
    keys = (ProbeKey(provider="Acme", type="storage_connector"),)

    def __init__(self, *, raises: Exception | None = None) -> None:
        self.calls: list[tuple[Mapping[str, Any], ProbeExpectations]] = []
        self.raises = raises

    def run(self, credentials, expect, deadline):
        self.calls.append((credentials, expect))
        if self.raises:
            raise self.raises
        return ProbeOutcome(
            passed=True,
            reason=ProbeReason.OK,
            message="fake ok",
            checks=(ProbeCheck(name=CheckName.TOKEN_GRANTED, status=CheckStatus.PASSED),),
            facts=ProbeFacts(endpoint_host=self.endpoint_host(credentials)),
        )

    def endpoint_host(self, credentials):
        return credentials.get("host")


def _record(integration_id: str, *, provider: str = "acme", status: str = "active") -> dict:
    return {
        "tenant_id": "t-001",
        "integration_id": integration_id,
        "type": "storage_connector",
        "provider": provider,
        "status": status,
        "secret_arn": f"arn:secret:{integration_id}",
    }


def _service(records: dict[str, dict], secrets: dict[str, Any], probe: Any = None):
    repo = MagicMock()
    repo.get_by_id.side_effect = lambda tenant, iid: records.get(iid)
    gateway = MagicMock()

    def read(secret_arn):
        value = secrets[secret_arn]
        if isinstance(value, Exception):
            raise value
        return value

    gateway.get_secret_value.side_effect = read
    registry = ProbeRegistry()
    if probe is not None:
        registry.register(probe)
    service = IntegrationService(
        repository=repo,
        secrets_gateway=gateway,
        event_publisher=MagicMock(),
        id_generator=lambda: "audit-1",
        probes=registry,
    )
    return service, repo


# ------------------------------------------------------------------ registry


def test_registry_refuses_a_duplicate_key():
    registry = ProbeRegistry()
    registry.register(FakeProbe())
    with pytest.raises(ValueError, match="already served"):
        registry.register(FakeProbe())


def test_registry_matches_case_folded_keys_and_falls_back_to_the_default():
    probe = FakeProbe()
    registry = ProbeRegistry()
    registry.register(probe)
    assert registry.for_key(ProbeKey("ACME", "Storage_Connector")) is probe
    assert isinstance(registry.for_key(ProbeKey("acme", "custom")), DefaultProbe)
    assert isinstance(registry.for_key(ProbeKey("", "")), DefaultProbe)


def test_default_probe_passes_plain_and_refuses_any_expectation():
    probe = DefaultProbe()
    plain = probe.run({}, ProbeExpectations.NONE, 0)
    assert plain.passed and plain.message == DEFAULT_PASS_MESSAGE
    assert [c.name for c in plain.checks] == [CheckName.CREDENTIAL_READABLE]

    refused = probe.run({}, ProbeExpectations(purpose="write"), 0)
    assert not refused.passed
    assert refused.reason == ProbeReason.EXPECTATION_UNSUPPORTED


# ------------------------------------------------------------------- service


def test_default_probe_result_keeps_the_original_shape():
    service, repo = _service({"a": _record("a", provider="openai")}, {"arn:secret:a": {"k": "v"}})

    result = service.test_connection(UserCtx(), "a")

    assert result.status == "success"
    assert result.message == DEFAULT_PASS_MESSAGE
    assert result.probe == "default"
    assert result.reason == "OK"
    assert result.checks == [{"name": "credential_readable", "status": "passed"}]
    assert result.facts == {}
    audit = repo.create_audit_record.call_args.args[0]
    assert audit.action == AuditAction.CONNECTION_TESTED
    assert audit.performed_by == "user-001"
    assert audit.metadata["probe"] == "default"
    assert audit.metadata["reason"] == "OK"


def test_default_probe_with_an_expectation_fails():
    service, _ = _service({"a": _record("a", provider="openai")}, {"arn:secret:a": {}})

    result = service.test_connection(UserCtx(), "a", ProbeExpectations(purpose="write"))

    assert result.status == "failure"
    assert result.reason == "EXPECTATION_UNSUPPORTED"


def test_unreadable_secret_is_a_failure_naming_only_the_exception_type():
    service, _ = _service({"a": _record("a")}, {"arn:secret:a": RuntimeError("secret detail")})

    result = service.test_connection(UserCtx(), "a")

    assert result.status == "failure"
    assert result.reason == "CREDENTIAL_UNREADABLE"
    assert result.message == "Credential could not be read: RuntimeError"
    assert result.checks == [{"name": "credential_readable", "status": "failed"}]


@pytest.mark.parametrize("record", (None, _record("a", status="deleted")))
def test_missing_or_deleted_integration_is_not_found(record):
    service, _ = _service({"a": record} if record else {}, {})
    with pytest.raises(IntegrationNotFoundError):
        service.test_connection(UserCtx(), "a")


def test_registered_probe_runs_with_the_credential_and_expectation():
    probe = FakeProbe()
    service, _ = _service({"a": _record("a")}, {"arn:secret:a": {"host": "h"}}, probe)
    expect = ProbeExpectations(purpose="read")

    result = service.test_connection(UserCtx(), "a", expect)

    assert probe.calls == [({"host": "h"}, expect)]
    assert result.probe == "fake"
    assert result.facts == {"endpoint_host": "h"}


def test_probe_exception_is_probe_error_and_never_raises():
    probe = FakeProbe(raises=RuntimeError("bug"))
    service, _ = _service({"a": _record("a")}, {"arn:secret:a": {}}, probe)

    result = service.test_connection(UserCtx(), "a")

    assert result.status == "failure"
    assert result.reason == "PROBE_ERROR"


def test_same_endpoint_passes_and_is_reported_first():
    probe = FakeProbe()
    service, repo = _service(
        {"w": _record("w"), "r": _record("r")},
        {"arn:secret:w": {"host": "store"}, "arn:secret:r": {"host": "store"}},
        probe,
    )

    result = service.test_connection(UserCtx(), "w", ProbeExpectations(same_endpoint_as="r"))

    assert result.status == "success"
    assert result.checks[0] == {"name": "same_endpoint", "status": "passed"}
    assert repo.create_audit_record.call_args.args[0].metadata["same_endpoint_as"] == "r"


def test_same_endpoint_mismatch_fails_before_the_probe_runs():
    probe = FakeProbe()
    service, _ = _service(
        {"w": _record("w"), "r": _record("r")},
        {"arn:secret:w": {"host": "one"}, "arn:secret:r": {"host": "two"}},
        probe,
    )

    result = service.test_connection(UserCtx(), "w", ProbeExpectations(same_endpoint_as="r"))

    assert result.reason == "ENDPOINT_MISMATCH"
    assert result.checks == [{"name": "same_endpoint", "status": "failed"}]
    assert probe.calls == []
    assert "two" not in result.message


@pytest.mark.parametrize(
    ("records", "secrets"),
    (
        ({}, {}),
        ({"r": _record("r", status="deleted")}, {}),
        ({"r": _record("r", provider="openai")}, {}),
        ({"r": _record("r")}, {"arn:secret:r": RuntimeError("x")}),
    ),
    ids=("missing", "deleted", "other-probe", "unreadable"),
)
def test_same_endpoint_unresolved(records, secrets):
    probe = FakeProbe()
    service, _ = _service(
        {"w": _record("w"), **records}, {"arn:secret:w": {"host": "h"}, **secrets}, probe
    )

    result = service.test_connection(UserCtx(), "w", ProbeExpectations(same_endpoint_as="r"))

    assert result.reason == "SAME_ENDPOINT_UNRESOLVED"
    assert probe.calls == []


def test_service_caller_is_attributed_in_the_audit():
    service, repo = _service({"a": _record("a", provider="openai")}, {"arn:secret:a": {}})

    service.test_connection(
        UserCtx(user_id="", is_service=True, principal_id="connectors-service"), "a"
    )

    assert repo.create_audit_record.call_args.args[0].performed_by == ("service:connectors-service")
