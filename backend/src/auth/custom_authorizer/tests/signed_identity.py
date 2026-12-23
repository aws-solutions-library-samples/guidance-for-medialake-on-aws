"""A verified service identity for suites that test something other than the binding.

Every service call now needs an identity proof (``X-ML-Identity-Proof``) whose role is
bound to the service id the call names. The suites that exercise the caller proof, the
tenant tags or the route checks still need such a caller to get that far. These stubs
give them one: STS (the verifier) answers with a fixed role, and the role is bound to the
service ids the suite names, with no tenant of its own (the tenant then comes from the
call or from the proof, as it did before). The binding itself is tested in
``test_iam_strategy.py`` and ``test_caller_binding.py``.
"""

from __future__ import annotations

from caller_binding import CallerBinding
from identity_proof import VerifiedCaller

ACCOUNT = "123456789012"
API_HOST = "abc123.execute-api.us-east-1.amazonaws.com"
#: The request context API Gateway gives the authorizer: the API's own account.
CONTEXT = {"accountId": ACCOUNT}
#: Added to a call's headers: the proof itself is opaque to the stub verifier.
IDENTITY_HEADERS = {"X-ML-Identity-Proof": "Action=GetCallerIdentity&...", "Host": API_HOST}


class StubIdentityVerifier:
    """Stands in for STS: the same caller for any proof."""

    def __init__(self, role: str) -> None:
        self.role = role

    def verify(self, proof: str, *, audience: str) -> VerifiedCaller:
        return VerifiedCaller(
            account_id=ACCOUNT,
            arn=f"arn:aws:sts::{ACCOUNT}:assumed-role/{self.role}/s",
            role_name=self.role,
            session_name="s",
        )


class StubBindings:
    """Binds the verified role to ``service_ids`` and nothing else."""

    def __init__(self, role: str, service_ids: tuple[str, ...]) -> None:
        self.binding = CallerBinding(role_name=role, service_ids=service_ids)

    def resolve(self, caller: VerifiedCaller) -> CallerBinding:
        return self.binding


def identified(strategy, role: str, service_ids: tuple[str, ...]):
    """Give ``strategy`` a verified caller whose role is bound to ``service_ids``."""
    strategy._verifier = StubIdentityVerifier(role)
    strategy._bindings = StubBindings(role, service_ids)
    return strategy
