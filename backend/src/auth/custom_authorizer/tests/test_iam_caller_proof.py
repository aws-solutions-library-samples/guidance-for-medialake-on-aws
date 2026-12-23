"""The IAM strategy binds a service call to the role its caller proof names.

, sections 3 and 5.
The proof verifier is a fake (its own suite is in the shared-utilities layer).
"""

from __future__ import annotations

import asyncio
import json
from unittest.mock import MagicMock, patch

import pytest
from shared_utilities.caller_proof import ProofRejectedError, ProofUnavailableError, ProvenCaller

from models import InvalidSignatureError
from strategies.gateway_client_strategy import DependencyError
from strategies.iam_strategy import IAMStrategy

from .signed_identity import CONTEXT, IDENTITY_HEADERS, identified

ACCOUNT = "123456789012"
_API = f"arn:aws:execute-api:us-east-1:{ACCOUNT}:api123/v1"
_C2 = f"{_API}/POST/agents/runs/r1/context"
_TEAMS = f"{_API}/POST/teams/keep-existing"
RUNTIME_ROLE = "m2-dev-AgentsService-WorkflowRuntimeRole-ABC"
AGENTS_API_ROLE = "m2-dev-DataPlaneStack-OpenSearchPlatformCategoryRol-XYZ"
#: What the verified role is bound to: this suite tests the caller proof, not the binding.
_SERVICES = ("agents-api", "agents-run-contract", "assets-api")


class FakeVerifier:
    def __init__(self, role=RUNTIME_ROLE, error=None):
        self.role, self.error, self.proofs = role, error, []

    def verify(self, proof):
        self.proofs.append(proof)
        if self.error:
            raise self.error
        return ProvenCaller(
            account=ACCOUNT,
            role_name=self.role,
            arn=f"arn:aws:sts::{ACCOUNT}:assumed-role/{self.role}/s",
        )

    def verify_with_source(self, proof):
        return self.verify(proof), "sts"


def _strategy(verifier, *, required="", run_role=RUNTIME_ROLE, metrics=None):
    env = {
        "AUTH_TABLE_NAME": "auth-table",
        "CALLER_PROOF_REQUIRED": required,
        "CALLER_PROOF_ROLE_PARAMS": json.dumps(
            {"agents-api": "/m2/dev/opensearch/roles/agents-role-arn"}
        ),
    }
    with patch.dict("os.environ", env, clear=False):
        with patch("strategies.iam_strategy.boto3.resource"):
            projection = {"PK": "TENANT#t1#RUN#r1", "tenant_id": "t1"}
            if run_role is not None:
                projection["runtime_role_name"] = run_role
            s = IAMStrategy(
                run_lookup=lambda _r: dict(projection),
                proof_verifier=lambda _arn: verifier,
                role_param=lambda _path: f"arn:aws:iam::{ACCOUNT}:role/{AGENTS_API_ROLE}",
                metric=(metrics.append if metrics is not None else (lambda *_a: None)),
            )
    # The identity proof and the caller proof come from one credential set: one role.
    identified(s, verifier.role, _SERVICES)
    s._validate_rate_limit = lambda *_a, **_k: None
    s._get_service_identity = lambda sid: MagicMock(
        service_id=sid,
        allowed_actions=["agents.runs:write", "teams:list"],
        rate_limit={"requestsPerMinute": 1000},
        require_signed_identity=False,
        requires_on_behalf_of=False,
    )
    return s


def _auth(s, service, arn, proof="proof-url", tenant=None):
    headers = {
        "Authorization": "AWS4-HMAC-SHA256 Credential=AKIA/x, SignedHeaders=host, Signature=x",
        "X-Source-Service": service,
        **IDENTITY_HEADERS,
    }
    if proof:
        headers["X-ML-Caller-Proof"] = proof
    if tenant:
        headers["X-Tenant-ID"] = tenant
    return asyncio.run(s.authenticate(headers, request_context=CONTEXT, method_arn=arn))


class TestRunContract:
    def test_the_pinned_runtime_role_is_accepted(self):
        v = FakeVerifier(RUNTIME_ROLE)
        p = _auth(_strategy(v), "agents-run-contract", _C2)
        assert p.tenant_id == "t1" and v.proofs == ["proof-url"]
        # This line splits main's role_arn: caller_arn is the STS ARN, role_arn the IAM role.
        assert p.metadata["caller_arn"].endswith(f"assumed-role/{RUNTIME_ROLE}/s")
        assert p.metadata["role_arn"] == f"arn:aws:iam::{ACCOUNT}:role/{RUNTIME_ROLE}"
        assert p.metadata["caller_proven"] is True

    def test_another_role_is_refused(self):
        with pytest.raises(InvalidSignatureError):
            _auth(_strategy(FakeVerifier("some-other-role")), "agents-run-contract", _C2)

    def test_a_run_with_no_pinned_role_is_refused_when_a_proof_is_sent(self):
        with pytest.raises(InvalidSignatureError):
            _auth(_strategy(FakeVerifier(), run_role=None), "agents-run-contract", _C2)


class TestAgentsApi:
    def test_the_agents_api_role_is_accepted(self):
        p = _auth(_strategy(FakeVerifier(AGENTS_API_ROLE)), "agents-api", _TEAMS, tenant="t1")
        assert p.principal_id == "agents-api" and p.metadata["caller_proven"] is True

    def test_the_runtime_role_cannot_act_as_agents_api(self):
        with pytest.raises(InvalidSignatureError):
            _auth(_strategy(FakeVerifier(RUNTIME_ROLE)), "agents-api", _TEAMS, tenant="t1")


class TestProofFaults:
    def test_a_rejected_proof_is_refused(self):
        with pytest.raises(InvalidSignatureError):
            _auth(
                _strategy(FakeVerifier(error=ProofRejectedError("x"))), "agents-run-contract", _C2
            )

    def test_an_sts_outage_is_a_dependency_fault(self):
        with pytest.raises(DependencyError):
            _auth(
                _strategy(FakeVerifier(error=ProofUnavailableError("x"))),
                "agents-run-contract",
                _C2,
            )


class TestRollout:
    def test_no_proof_is_still_accepted_and_counted(self):
        metrics = []
        v = FakeVerifier()
        p = _auth(_strategy(v, metrics=metrics), "agents-run-contract", _C2, proof="")
        assert p.tenant_id == "t1" and p.metadata["caller_proven"] is False
        assert v.proofs == [] and metrics == ["agents-run-contract"]

    @pytest.mark.parametrize(
        ("service", "arn", "tenant"),
        [
            ("agents-run-contract", _C2, None),
            ("agents-api", _TEAMS, "t1"),
        ],
    )
    def test_no_proof_is_refused_once_the_service_is_required(self, service, arn, tenant):
        s = _strategy(FakeVerifier(), required="agents-run-contract,agents-api")
        with pytest.raises(InvalidSignatureError):
            _auth(s, service, arn, proof="", tenant=tenant)

    def test_requiring_one_service_leaves_others_on_the_old_path(self):
        s = _strategy(FakeVerifier(), required="agents-run-contract")
        assert _auth(s, "agents-api", _TEAMS, proof="", tenant="t1").principal_id == "agents-api"

    def test_every_service_proof_is_verified(self):
        # Section 9: a proof from any service is run against STS; a fault is a 503.
        v = FakeVerifier(error=ProofUnavailableError("x"))
        with pytest.raises(DependencyError):
            _auth(_strategy(v), "assets-api", f"{_API}/POST/agents/tasks", tenant="t1")
        assert v.proofs == ["proof-url"]


def test_a_verified_proof_is_logged_with_the_service_and_role(caplog):
    import logging

    caplog.set_level(logging.INFO)
    with patch("strategies.iam_strategy.logger") as log:
        _auth(_strategy(FakeVerifier(RUNTIME_ROLE)), "agents-run-contract", _C2)
    calls = [c for c in log.info.call_args_list if c.args and c.args[0] == "Caller proof verified"]
    assert len(calls) == 1
    assert calls[0].kwargs["extra"] == {
        "service_id": "agents-run-contract",
        "role": RUNTIME_ROLE,
        "source": "sts",
    }


def test_the_default_verifier_shares_proofs_through_the_auth_table(monkeypatch):
    from strategies import iam_strategy
    from strategies.proof_cache import DynamoProofCache

    monkeypatch.setenv("AUTH_TABLE_NAME", "m2-dev-auth")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setattr(iam_strategy, "_VERIFIERS", {})
    verifier = iam_strategy._default_verifier(
        "arn:aws:execute-api:us-east-1:123456789012:abc123/v1/POST/x"
    )
    assert isinstance(verifier._shared, DynamoProofCache)


def test_without_an_auth_table_the_verifier_shares_nothing(monkeypatch):
    from strategies import iam_strategy

    monkeypatch.delenv("AUTH_TABLE_NAME", raising=False)
    monkeypatch.setattr(iam_strategy, "_VERIFIERS", {})
    verifier = iam_strategy._default_verifier(
        "arn:aws:execute-api:us-east-1:123456789012:abc123/v1/POST/x"
    )
    assert verifier._shared is None


def test_the_run_lookup_reuses_one_dynamodb_resource(monkeypatch):
    """A new resource per call meant a new client and TLS handshake per authorization."""
    from strategies import gateway_client_strategy as g

    made = []
    monkeypatch.setattr(g, "_DYNAMODB", None, raising=False)
    monkeypatch.setattr("boto3.resource", lambda *a, **kw: made.append(1) or object())
    first, second = g._dynamodb(), g._dynamodb()
    assert first is second and len(made) == 1
