"""Unit tests for the IAM (service-to-service) authentication strategy.

Since signed service identity, a service caller is identified by
a VERIFIED signed identity, never by a header:

- can_handle claims SigV4 and identity-proof requests, nothing else;
- authenticate refuses a header-only caller (no ``X-ML-Identity-Proof``), a proof
  from another account, and a request whose API account is unknown;
- the role's binding decides the service: ``X-Source-Service`` only selects
  AMONG the ids the role is bound to and naming any other is refused;
- a tenant-scoped role (pipeline / connector) acts in its own tenant only — a
  mismatching ``X-Tenant-ID`` is refused — and carries its pipeline id through
  to the authorizer context as ``callerPipelineId``;
- a platform service names its tenant, never defaulted, never reserved;
- _get_service_identity is fail-CLOSED (unknown → [], faults raise, never ["*"]);
- the on-behalf-of rules are unchanged; the gateway no longer names a user here;
- ``agents-run-contract`` takes its tenant from the run, through a verified proof.
"""

import asyncio
from unittest.mock import MagicMock, patch

import pytest

# Bare imports (not ``from ..models``): the authorizer modules use bare imports
# (``from models import ...``), so importing the same way keeps exception class
# identity consistent — otherwise pytest.raises would see a different class.
from caller_binding import CallerBinding, UnboundRoleError  # noqa: E402
from identity_proof import VerifiedCaller  # noqa: E402
from models import AuthStrategy, Decision, InvalidSignatureError, PrincipalType  # noqa: E402
from policy_generator import PolicyGenerator  # noqa: E402
from strategies.iam_strategy import IAMStrategy  # noqa: E402

ACCOUNT = "123456789012"
API_HOST = "abc123.execute-api.us-east-1.amazonaws.com"
CONTEXT = {"accountId": ACCOUNT}


def _caller(role: str = "ml2-dev-ReviewsServiceStack-ApiFnRole-XYZ", account: str = ACCOUNT):
    return VerifiedCaller(
        account_id=account,
        arn=f"arn:aws:sts::{account}:assumed-role/{role}/ml2-dev-reviews-api",
        role_name=role,
        session_name="ml2-dev-reviews-api",
    )


class _Verifier:
    """Stands in for STS: a fixed caller for any proof, recording the audience."""

    def __init__(self, caller: VerifiedCaller | None = None, error: Exception | None = None):
        self.caller = caller or _caller()
        self.error = error
        self.audiences: list[str] = []

    def verify(self, proof: str, *, audience: str) -> VerifiedCaller:
        self.audiences.append(audience)
        if self.error is not None:
            raise self.error
        return self.caller


class _Bindings:
    def __init__(self, binding: CallerBinding, satellite: CallerBinding | None = None):
        self.binding = binding
        self.satellite = satellite
        self.satellite_calls: list[tuple[str, str]] = []

    def resolve(self, caller: VerifiedCaller) -> CallerBinding:
        return self.binding

    def resolve_satellite(self, caller: VerifiedCaller, *, tenant_id: str) -> CallerBinding:
        self.satellite_calls.append((caller.account_id, tenant_id))
        if self.satellite is None:
            raise UnboundRoleError(f"account {caller.account_id} is not an active satellite")
        return self.satellite


def _service_binding(*ids: str) -> CallerBinding:
    return CallerBinding(role_name="ml2-dev-ReviewsServiceStack-ApiFnRole-XYZ", service_ids=ids)


def _pipeline_binding(tenant: str = "tenant-7", pipeline: str = "pipe-1") -> CallerBinding:
    return CallerBinding(
        role_name="ml2-dev-pipe-role-news-abc123",
        service_ids=("pipeline-node",),
        tenant_id=tenant,
        pipeline_id=pipeline,
    )


def _strategy(
    binding: CallerBinding,
    verifier: _Verifier | None = None,
    *,
    bindings: _Bindings | None = None,
    run_lookup=None,
) -> IAMStrategy:
    with patch.dict("os.environ", {"AUTH_TABLE_NAME": "auth-table"}, clear=False):
        with patch("strategies.iam_strategy.boto3.resource"):
            return IAMStrategy(
                verifier=verifier or _Verifier(),
                bindings=bindings or _Bindings(binding),
                run_lookup=run_lookup,
            )


def _identity(
    service_id: str = "reviews-service",
    actions=("entities.constraints:create",),
    *,
    allow_on_behalf_of: bool = False,
):
    return MagicMock(
        service_id=service_id,
        allowed_actions=list(actions),
        rate_limit={"requestsPerMinute": 1000},
        requires_on_behalf_of=False,
        allow_on_behalf_of=allow_on_behalf_of,
    )


def _headers(**extra):
    base = {
        "authorization": "AWS4-HMAC-SHA256 Credential=AKIA.../...",
        "x-ml-identity-proof": "Action=GetCallerIdentity&...",
        "host": API_HOST,
    }
    base.update(extra)
    return base


def _run(strategy, headers, identity=None, request_context=CONTEXT):
    with patch.object(strategy, "_get_service_identity", return_value=identity or _identity()):
        return asyncio.run(strategy.authenticate(headers, request_context=request_context))


@pytest.fixture
def iam_strategy():
    """IAM strategy whose verified role is bound to one platform service."""
    return _strategy(_service_binding("reviews-service"))


# ---------------------------------------------------------------------------
# can_handle
# ---------------------------------------------------------------------------


class TestCanHandle:
    def test_matches_sigv4(self, iam_strategy):
        headers = {"authorization": "AWS4-HMAC-SHA256 Credential=AKIA.../..."}
        assert iam_strategy.can_handle(headers) is True

    def test_matches_sigv4_case_insensitive_header(self, iam_strategy):
        headers = {"Authorization": "AWS4-HMAC-SHA256 Credential=AKIA.../..."}
        assert iam_strategy.can_handle(headers) is True

    def test_an_identity_proof_alone_is_still_a_service_call(self, iam_strategy):
        """Never let a proof-bearing request fall through to another strategy."""
        assert iam_strategy.can_handle({"x-ml-identity-proof": "Action=..."}) is True

    def test_rejects_bearer(self, iam_strategy):
        headers = {"authorization": "Bearer some.jwt.token"}
        assert iam_strategy.can_handle(headers) is False

    def test_rejects_api_key(self, iam_strategy):
        headers = {"Authorization": "ApiKey ml_live_abc123"}
        assert iam_strategy.can_handle(headers) is False

    def test_rejects_missing_auth(self, iam_strategy):
        assert iam_strategy.can_handle({}) is False


class TestNormalizeServiceId:
    def test_bare_pascal_case(self, iam_strategy):
        assert iam_strategy._normalize_service_id("GroupsService") == "groups-service"

    def test_already_kebab(self, iam_strategy):
        assert iam_strategy._normalize_service_id("groups-service") == "groups-service"


# ---------------------------------------------------------------------------
# authenticate — signed identity
# ---------------------------------------------------------------------------


class TestSignedIdentity:
    def test_a_header_only_caller_is_refused(self, iam_strategy):
        """The vulnerability this closes: X-Source-Service + X-Tenant-ID used to be
        the whole identity. Without a proof, nothing is resolved."""
        headers = {
            "authorization": "AWS4-HMAC-SHA256 Credential=AKIA.../...",
            "x-source-service": "reviews-service",
            "x-tenant-id": "tenant-abc",
            "host": API_HOST,
        }
        with pytest.raises(InvalidSignatureError, match="signed identity"):
            _run(iam_strategy, headers)

    def test_the_proof_is_verified_for_the_host_the_api_was_reached_on(self):
        verifier = _Verifier()
        strategy = _strategy(_service_binding("reviews-service"), verifier)
        _run(strategy, _headers(**{"x-tenant-id": "t-1", "host": f"{API_HOST}:443"}))
        assert verifier.audiences == [API_HOST]

    def test_a_rejected_proof_is_refused(self):
        strategy = _strategy(
            _service_binding("reviews-service"),
            _Verifier(error=InvalidSignatureError("identity proof was rejected")),
        )
        with pytest.raises(InvalidSignatureError, match="rejected"):
            _run(strategy, _headers(**{"x-tenant-id": "t-1"}))

    def test_a_caller_from_another_account_is_refused(self):
        """A same-named role in another account must never be bound to this
        account's role tags: it is resolved only as a satellite Worker, and refused
        when the claimed tenant has no such satellite."""
        bindings = _Bindings(_service_binding("reviews-service"))
        strategy = _strategy(
            _service_binding("reviews-service"),
            _Verifier(_caller(account="999999999999")),
            bindings=bindings,
        )
        with pytest.raises(InvalidSignatureError, match="satellite"):
            _run(strategy, _headers(**{"x-tenant-id": "t-1"}))
        assert bindings.satellite_calls == [("999999999999", "t-1")]

    def test_a_satellite_worker_acts_in_its_tenant_only(self):
        satellite = CallerBinding(
            role_name="ml2-dev-connector-abc12345-role",
            service_ids=("connector-worker",),
            tenant_id="t-1",
        )
        bindings = _Bindings(_service_binding("reviews-service"), satellite=satellite)
        strategy = _strategy(
            satellite, _Verifier(_caller(account="999999999999")), bindings=bindings
        )
        principal = _run(
            strategy,
            _headers(**{"x-tenant-id": "t-1", "x-source-service": "connector-worker"}),
            identity=_identity("connector-worker", ["assets:create"]),
        )
        assert principal.principal_id == "connector-worker"
        assert principal.tenant_id == "t-1"

    def test_an_unknown_api_account_fails_closed(self, iam_strategy):
        with patch.dict("os.environ", {"AWS_ACCOUNT_ID": ""}, clear=False):
            with pytest.raises(InvalidSignatureError, match="account"):
                _run(iam_strategy, _headers(**{"x-tenant-id": "t-1"}), request_context={})

    def test_an_aws_iam_user_arn_is_accepted_as_verified(self):
        """On an AWS_IAM method API Gateway verified the signature itself."""
        verifier = _Verifier()
        strategy = _strategy(_service_binding("teams-service"), verifier)
        principal = _run(
            strategy,
            {"authorization": "AWS4-HMAC-SHA256 ...", "x-tenant-id": "t-1"},
            identity=_identity("teams-service", ["teams:read"]),
            request_context={
                "accountId": ACCOUNT,
                "identity": {
                    "userArn": f"arn:aws:sts::{ACCOUNT}:assumed-role/ml2-dev-TeamsRole/fn"
                },
            },
        )
        assert principal.principal_id == "teams-service"
        assert verifier.audiences == []  # no STS round trip

    def test_a_non_role_identity_is_refused(self):
        strategy = _strategy(_service_binding("teams-service"))
        with pytest.raises(InvalidSignatureError, match="assumed-role"):
            _run(
                strategy,
                {"authorization": "AWS4-HMAC-SHA256 ...", "x-tenant-id": "t-1"},
                request_context={
                    "accountId": ACCOUNT,
                    "identity": {"userArn": f"arn:aws:iam::{ACCOUNT}:user/operator"},
                },
            )


class TestServiceSelection:
    def test_a_single_bound_service_needs_no_header(self, iam_strategy):
        principal = _run(iam_strategy, _headers(**{"x-tenant-id": "tenant-abc"}))
        assert principal.principal_type == PrincipalType.SERVICE
        assert principal.principal_id == "reviews-service"
        assert principal.tenant_id == "tenant-abc"
        assert principal.auth_strategy == AuthStrategy.IAM
        assert principal.permissions == ["entities.constraints:create"]

    def test_x_source_service_selects_among_the_bound_ids(self):
        strategy = _strategy(_service_binding("assets-service", "asset-service"))
        principal = _run(
            strategy,
            _headers(**{"x-tenant-id": "t-1", "x-source-service": "AssetsService"}),
            identity=_identity("assets-service", ["assets:read"]),
        )
        assert principal.principal_id == "assets-service"

    def test_naming_a_service_the_role_is_not_bound_to_is_refused(self, iam_strategy):
        """Impersonation: a reviews role claiming the pipelines service's authority."""
        with pytest.raises(InvalidSignatureError, match="not bound"):
            _run(
                iam_strategy,
                _headers(**{"x-tenant-id": "t-1", "x-source-service": "pipelines-api"}),
            )

    def test_several_bound_ids_and_no_header_is_ambiguous(self):
        strategy = _strategy(_service_binding("assets-service", "asset-service"))
        with pytest.raises(InvalidSignatureError, match="several"):
            _run(strategy, _headers(**{"x-tenant-id": "t-1"}))


class TestTenant:
    def test_a_platform_service_must_name_its_tenant(self, iam_strategy):
        """Never defaulted (the old ``or "system"`` fallback is gone)."""
        with pytest.raises(InvalidSignatureError, match="X-Tenant-ID"):
            _run(iam_strategy, _headers())

    @pytest.mark.parametrize("reserved", ["system", "SYSTEM", "platform"])
    def test_a_platform_service_cannot_name_a_reserved_tenant(self, iam_strategy, reserved):
        with pytest.raises(InvalidSignatureError, match="reserved"):
            _run(iam_strategy, _headers(**{"x-tenant-id": reserved}))

    def test_a_pipeline_role_acts_in_its_own_tenant(self):
        strategy = _strategy(_pipeline_binding(tenant="tenant-7", pipeline="pipe-1"))
        principal = _run(
            strategy,
            _headers(**{"x-source-service": "pipeline-node"}),
            identity=_identity("pipeline-node", ["assets:read"]),
        )
        assert principal.principal_id == "pipeline-node"
        assert principal.tenant_id == "tenant-7"
        assert principal.metadata["caller_pipeline_id"] == "pipe-1"

    def test_a_pipeline_role_naming_another_tenant_is_refused(self):
        """The cross-tenant hole: a node's X-Tenant-ID came from the state-machine
        input and was trusted as-is."""
        strategy = _strategy(_pipeline_binding(tenant="tenant-7"))
        with pytest.raises(InvalidSignatureError, match="does not match"):
            _run(
                strategy,
                _headers(**{"x-tenant-id": "tenant-OTHER"}),
                identity=_identity("pipeline-node", ["assets:read"]),
            )

    def test_a_pipeline_role_can_never_act_as_a_platform_service(self):
        strategy = _strategy(_pipeline_binding())
        with pytest.raises(InvalidSignatureError, match="not bound"):
            _run(strategy, _headers(**{"x-source-service": "pipelines-api"}))

    def test_the_caller_pipeline_reaches_the_authorizer_context(self):
        strategy = _strategy(_pipeline_binding(pipeline="pipe-9"))
        principal = _run(strategy, _headers(), identity=_identity("pipeline-node", ["assets:read"]))
        policy = PolicyGenerator.generate(
            principal, "arn:aws:execute-api:us-east-1:1:api/v1/POST/pipelines", Decision.ALLOW
        )
        assert policy.context["callerPipelineId"] == "pipe-9"
        assert policy.context["tenantId"] == "tenant-7"

    def test_a_platform_service_carries_no_caller_pipeline(self, iam_strategy):
        principal = _run(iam_strategy, _headers(**{"x-tenant-id": "t-1"}))
        policy = PolicyGenerator.generate(
            principal, "arn:aws:execute-api:us-east-1:1:api/v1/POST/pipelines", Decision.ALLOW
        )
        assert policy.context["callerPipelineId"] == ""

    def test_the_caller_connector_reaches_the_authorizer_context(self):
        """A connector Worker's ``ConnectorId`` tag is forwarded as ``callerConnectorId``."""
        binding = CallerBinding(
            role_name="ml2-dev-connector-c-42-role",
            service_ids=("connector-worker",),
            tenant_id="tenant-7",
            connector_id="c-42",
        )
        principal = _run(
            _strategy(binding),
            _headers(**{"x-source-service": "connector-worker"}),
            identity=_identity("connector-worker", ["assets.media-timeline:write"]),
        )
        assert principal.metadata["caller_connector_id"] == "c-42"
        policy = PolicyGenerator.generate(
            principal,
            "arn:aws:execute-api:us-east-1:1:api/v1/PUT/assets/a-1/media-timeline",
            Decision.ALLOW,
        )
        assert policy.context["callerConnectorId"] == "c-42"
        assert policy.context["callerPipelineId"] == ""
        assert policy.context["tenantId"] == "tenant-7"

    def test_the_caller_connector_type_reaches_the_authorizer_context(self):
        """The role's ``ConnectorType`` tag is forwarded as ``callerConnectorType``."""
        binding = CallerBinding(
            role_name="ml2-dev-connector-c-42-role",
            service_ids=("connector-worker",),
            tenant_id="tenant-7",
            connector_id="c-42",
            connector_type="tams",
        )
        principal = _run(
            _strategy(binding),
            _headers(),
            identity=_identity("connector-worker", ["assets:create"]),
        )
        assert principal.metadata["caller_connector_type"] == "tams"
        policy = PolicyGenerator.generate(
            principal, "arn:aws:execute-api:us-east-1:1:api/v1/POST/assets", Decision.ALLOW
        )
        assert policy.context["callerConnectorType"] == "tams"
        assert policy.context["callerConnectorId"] == "c-42"

    @staticmethod
    def _live_source_binding() -> CallerBinding:
        return CallerBinding(
            role_name="ml2-dev-pipe-role-tams-abc",
            service_ids=("pipeline-node", "live-source-node"),
            tenant_id="tenant-7",
            pipeline_id="pipe-9",
            default_service_id="pipeline-node",
        )

    def test_a_live_source_role_naming_no_service_acts_as_pipeline_node(self):
        principal = _run(
            _strategy(self._live_source_binding()),
            _headers(),
            identity=_identity("pipeline-node", ["assets:read"]),
        )
        assert principal.principal_id == "pipeline-node"
        assert principal.tenant_id == "tenant-7"

    def test_a_live_source_role_may_act_as_live_source_node_in_its_tenant_only(self):
        principal = _run(
            _strategy(self._live_source_binding()),
            _headers(**{"x-source-service": "live-source-node"}),
            identity=_identity("live-source-node", ["assets.live-sources:write"]),
        )
        assert principal.principal_id == "live-source-node"
        assert principal.tenant_id == "tenant-7"
        assert principal.metadata["caller_pipeline_id"] == "pipe-9"
        with pytest.raises(InvalidSignatureError):
            _run(
                _strategy(self._live_source_binding()),
                _headers(**{"x-source-service": "live-source-node", "x-tenant-id": "tenant-8"}),
                identity=_identity("live-source-node", ["assets.live-sources:write"]),
            )

    def test_an_ordinary_pipeline_role_cannot_act_as_live_source_node(self):
        with pytest.raises(InvalidSignatureError):
            _run(
                _strategy(_pipeline_binding()),
                _headers(**{"x-source-service": "live-source-node"}),
                identity=_identity("live-source-node", ["assets.live-sources:write"]),
            )

    def test_a_connector_role_without_a_connector_tag_carries_none(self):
        binding = CallerBinding(
            role_name="ml2-dev-connector-c-42-role",
            service_ids=("connector-worker",),
            tenant_id="tenant-7",
        )
        principal = _run(
            _strategy(binding), _headers(), identity=_identity("connector-worker", ["assets:read"])
        )
        policy = PolicyGenerator.generate(
            principal, "arn:aws:execute-api:us-east-1:1:api/v1/GET/assets/a-1", Decision.ALLOW
        )
        assert policy.context["callerConnectorId"] == ""

    @pytest.mark.parametrize("pipeline", [False, True])
    def test_platform_and_pipeline_callers_carry_no_caller_connector(self, iam_strategy, pipeline):
        if pipeline:
            principal = _run(
                _strategy(_pipeline_binding()),
                _headers(),
                identity=_identity("pipeline-node", ["assets:read"]),
            )
        else:
            principal = _run(iam_strategy, _headers(**{"x-tenant-id": "t-1"}))
        policy = PolicyGenerator.generate(
            principal, "arn:aws:execute-api:us-east-1:1:api/v1/GET/assets/a-1", Decision.ALLOW
        )
        assert policy.context["callerConnectorId"] == ""

    def test_a_platform_service_names_its_tenant_with_x_tenant_id(self):
        """``media-service`` (a role bound by its service-ids tag) acts in the viewer's tenant."""
        strategy = _strategy(_service_binding("media-service"))
        principal = _run(
            strategy,
            _headers(**{"x-tenant-id": "tenant-9", "x-source-service": "media-service"}),
            identity=_identity("media-service", ["connectors.sources:read-range"]),
        )
        assert principal.principal_id == "media-service"
        assert principal.tenant_id == "tenant-9"
        assert principal.permissions == ["connectors.sources:read-range"]


# ---------------------------------------------------------------------------
# _get_service_identity — fail-closed posture (AC #3 core regression lock)
# ---------------------------------------------------------------------------


class TestGetServiceIdentityFailClosed:
    def test_configured_service_resolves_allowed_actions(self, iam_strategy):
        mock_table = MagicMock()
        mock_table.get_item.return_value = {
            "Item": {
                "serviceId": "groups-service",
                "allowedActions": ["users:read", "teams:read"],
                "rateLimit": {"requestsPerMinute": 1000},
                "requireSignedIdentity": True,
            }
        }
        iam_strategy.dynamodb.Table.return_value = mock_table

        identity = iam_strategy._get_service_identity("groups-service")
        assert identity.allowed_actions == ["users:read", "teams:read"]
        assert identity.require_signed_identity is True

    def test_unknown_service_gets_empty_not_wildcard(self, iam_strategy):
        """Unknown service (no item) → [] (recognised, no capabilities). NOT ['*']."""
        mock_table = MagicMock()
        mock_table.get_item.return_value = {}  # no "Item"
        iam_strategy.dynamodb.Table.return_value = mock_table

        identity = iam_strategy._get_service_identity("unknown-service")
        assert identity.allowed_actions == []
        assert identity.allowed_actions != ["*"]

    def test_missing_table_raises(self):
        """AUTH_TABLE_NAME unset in a deployed env is an infra fault → raise."""
        with patch.dict("os.environ", {}, clear=True):
            with patch("strategies.iam_strategy.boto3.resource"):
                strategy = IAMStrategy(
                    verifier=_Verifier(), bindings=_Bindings(_service_binding("x"))
                )
        with pytest.raises(InvalidSignatureError):
            strategy._get_service_identity("groups-service")

    def test_dynamodb_fault_raises(self, iam_strategy):
        """A DynamoDB error is an infra fault → raise (fail-closed), never ['*']."""
        mock_table = MagicMock()
        mock_table.get_item.side_effect = Exception("DynamoDB unavailable")
        iam_strategy.dynamodb.Table.return_value = mock_table

        with pytest.raises(InvalidSignatureError):
            iam_strategy._get_service_identity("groups-service")


# ---------------------------------------------------------------------------
# Gateway-propagated actor: retired
# ---------------------------------------------------------------------------


class TestGatewayActorRetired:
    """The gateway no longer calls as a SigV4 service with identity
    headers (it carries its own OAuth token, GatewayClientStrategy). An
    ``X-User-ID`` header on a service call names nobody."""

    def test_identity_headers_name_no_user(self):
        strategy = _strategy(_service_binding("agents-api"))
        principal = _run(
            strategy,
            _headers(
                **{
                    "x-source-service": "agents-api",
                    "x-tenant-id": "tenant-abc",
                    "x-user-id": "u-forged",
                    "x-user-groups": "team-a",
                    "x-user-permissions": "pipelines:read",
                }
            ),
            identity=_identity("agents-api", ["pipelines:read"], allow_on_behalf_of=True),
        )
        assert not principal.metadata.get("on_behalf_of")
        assert principal.teams == []


# ---------------------------------------------------------------------------
# agents-run-contract: the tenant comes from the run
# ---------------------------------------------------------------------------

from strategies.gateway_client_strategy import DependencyError  # noqa: E402

_C2_ARN = "arn:aws:execute-api:us-east-1:123456789012:api123/v1/POST/agents/runs/r1/events"


def _run_contract(lookup):
    """A strategy whose verified role is the AgentCore runtimes' (bound by its tags to
    ``agents-run-contract``, and to ``agents-api`` for the last case below)."""
    strategy = _strategy(
        _service_binding("agents-run-contract", "agents-api"),
        run_lookup=lookup,
    )
    strategy._validate_rate_limit = lambda *_a, **_k: None
    return strategy


def _authenticate(strategy, *, service="agents-run-contract", arn=_C2_ARN, tenant=None, proof=True):
    headers = {
        "authorization": "AWS4-HMAC-SHA256 Credential=AKIA.../...",
        "x-source-service": service,
        "host": API_HOST,
    }
    if proof:
        headers["x-ml-identity-proof"] = "Action=GetCallerIdentity&..."
    if tenant is not None:
        headers["x-tenant-id"] = tenant
    identity = MagicMock(
        service_id=service,
        allowed_actions=["agents.runs:write"],
        rate_limit={"requestsPerMinute": 1000},
        requires_on_behalf_of=False,
        allow_on_behalf_of=False,
    )
    with patch.object(strategy, "_get_service_identity", return_value=identity):
        return asyncio.run(strategy.authenticate(headers, request_context=CONTEXT, method_arn=arn))


_RUN = {"PK": "TENANT#t1#RUN#r1", "tenant_id": "t1"}


class TestRunContractTenant:
    def test_the_run_tenant_is_used_without_x_tenant_id(self):
        principal = _authenticate(_run_contract(lambda run_id: dict(_RUN)))
        assert principal.principal_type == PrincipalType.SERVICE
        assert principal.principal_id == "agents-run-contract"
        assert principal.tenant_id == "t1"

    def test_the_context_route_is_accepted_and_the_run_is_looked_up_by_id(self):
        seen = []
        strategy = _run_contract(lambda run_id: seen.append(run_id) or dict(_RUN))
        arn = _C2_ARN.replace("/r1/events", "/r9/context")
        assert _authenticate(strategy, arn=arn).tenant_id == "t1"
        assert seen == ["r9"]

    def test_a_matching_x_tenant_id_is_accepted(self):
        assert _authenticate(_run_contract(lambda _r: dict(_RUN)), tenant="t1").tenant_id == "t1"

    def test_a_mismatching_x_tenant_id_is_refused(self):
        with pytest.raises(InvalidSignatureError):
            _authenticate(_run_contract(lambda _r: dict(_RUN)), tenant="t2")

    @pytest.mark.parametrize(
        "arn",
        [
            "arn:aws:execute-api:us-east-1:123456789012:api123/v1/GET/agents/runs/r1",
            "arn:aws:execute-api:us-east-1:123456789012:api123/v1/GET/agents/runs/r1/events",
            "arn:aws:execute-api:us-east-1:123456789012:api123/v1/POST/agents/tasks",
            "arn:aws:execute-api:us-east-1:123456789012:api123/v1/POST/agents/runs",
            "arn:aws:execute-api:us-east-1:123456789012:api123/v1/POST/agents/runs/r1/input",
            "",
        ],
    )
    def test_any_other_route_is_refused(self, arn):
        with pytest.raises(InvalidSignatureError):
            _authenticate(_run_contract(lambda _r: dict(_RUN)), arn=arn)

    def test_a_lookup_miss_is_a_dependency_failure(self):
        with pytest.raises(DependencyError):
            _authenticate(_run_contract(lambda _r: None))

    def test_a_lookup_fault_is_a_dependency_failure(self):
        def boom(_run_id):
            raise RuntimeError("throttled")

        with pytest.raises(DependencyError):
            _authenticate(_run_contract(boom))

    def test_a_projection_whose_key_lacks_the_tenant_is_refused(self):
        with pytest.raises(InvalidSignatureError):
            _authenticate(_run_contract(lambda _r: {"PK": "TENANT#t2#RUN#r1", "tenant_id": "t1"}))
        with pytest.raises(InvalidSignatureError):
            _authenticate(_run_contract(lambda _r: {"PK": "TENANT#t1#RUN#r1"}))

    def test_a_reserved_run_tenant_is_refused(self):
        with pytest.raises(InvalidSignatureError):
            _authenticate(
                _run_contract(lambda _r: {"PK": "TENANT#system#RUN#r1", "tenant_id": "system"})
            )

    def test_other_services_still_require_x_tenant_id(self):
        strategy = _run_contract(lambda _r: dict(_RUN))
        with pytest.raises(InvalidSignatureError):
            _authenticate(strategy, service="agents-api")
        assert _authenticate(strategy, service="agents-api", tenant="t3").tenant_id == "t3"

    def test_a_role_not_bound_to_the_run_contract_cannot_claim_it(self):
        strategy = _strategy(_service_binding("reviews-service"), run_lookup=lambda _r: dict(_RUN))
        with pytest.raises(InvalidSignatureError, match="not bound"):
            _authenticate(strategy)

    def test_a_proof_less_run_contract_call_is_refused(self):
        with pytest.raises(InvalidSignatureError, match="signed identity"):
            _authenticate(_run_contract(lambda _r: dict(_RUN)), proof=False)


class TestBothProofsNameOneRole:
    """X-ML-Identity-Proof and X-ML-Caller-Proof come from one credential set."""

    @staticmethod
    def _both(caller_proof_role: str):
        from shared_utilities.caller_proof import ProvenCaller

        class _CallerProofs:
            def verify_with_source(self, _proof):
                arn = f"arn:aws:sts::{ACCOUNT}:assumed-role/{caller_proof_role}/s"
                return ProvenCaller(account=ACCOUNT, role_name=caller_proof_role, arn=arn), "sts"

        run = dict(_RUN, runtime_role_name=caller_proof_role)
        strategy = _run_contract(lambda _r: dict(run))
        strategy._proof_verifier = lambda _arn: _CallerProofs()
        headers = {
            "authorization": "AWS4-HMAC-SHA256 Credential=AKIA.../...",
            "x-source-service": "agents-run-contract",
            "host": API_HOST,
            "x-ml-identity-proof": "Action=GetCallerIdentity&...",
            "x-ml-caller-proof": "proof-url",
        }
        identity = _identity("agents-run-contract", ["agents.runs:write"])
        with patch.object(strategy, "_get_service_identity", return_value=identity):
            return asyncio.run(
                strategy.authenticate(headers, request_context=CONTEXT, method_arn=_C2_ARN)
            )

    def test_one_role_is_accepted(self):
        principal = self._both(_caller().role_name)
        assert principal.tenant_id == "t1" and principal.metadata["caller_proven"] is True

    def test_another_roles_caller_proof_is_refused(self):
        with pytest.raises(InvalidSignatureError, match="signing role"):
            self._both("m2-dev-AgentsService-WorkflowRuntimeRole-ABC")


# ---------------------------------------------------------------------------
# A service call is always held to a verified identity
# ---------------------------------------------------------------------------


class TestIdentityIsAlwaysEnforced:
    """Nothing the deployment stores or configures lets a header name a service."""

    _HEADER_ONLY = {
        "authorization": "AWS4-HMAC-SHA256 Credential=AKIA.../...",
        "x-source-service": "reviews-service",
        "x-tenant-id": "tenant-abc",
        "host": API_HOST,
    }

    def test_a_header_only_caller_is_refused(self):
        strategy = _strategy(_service_binding("reviews-service"))
        with pytest.raises(InvalidSignatureError, match="signed identity"):
            _run(strategy, dict(self._HEADER_ONLY))

    def test_a_header_only_caller_is_refused_whatever_the_auth_table_holds(self):
        """A stored ``migrating`` (or any other) record no longer opens a path."""
        table = MagicMock()
        table.get_item.return_value = {"Item": {"mode": "migrating"}}
        with patch.dict("os.environ", {"AUTH_TABLE_NAME": "auth-table"}, clear=False):
            with patch("strategies.iam_strategy.boto3.resource") as resource:
                resource.return_value.Table.return_value = table
                strategy = IAMStrategy(
                    verifier=_Verifier(), bindings=_Bindings(_service_binding("reviews-service"))
                )
        with pytest.raises(InvalidSignatureError, match="signed identity"):
            _run(strategy, dict(self._HEADER_ONLY))
        table.get_item.assert_not_called()

    def test_a_header_only_caller_without_a_service_name_is_refused(self):
        strategy = _strategy(_service_binding("reviews-service"))
        headers = {k: v for k, v in self._HEADER_ONLY.items() if k != "x-source-service"}
        with pytest.raises(InvalidSignatureError, match="signed identity"):
            _run(strategy, headers)

    def test_a_proof_from_an_unbound_role_is_refused(self):
        bindings = MagicMock()
        bindings.resolve.side_effect = UnboundRoleError("role carries no service identity")
        strategy = _strategy(_service_binding("reviews-service"), bindings=bindings)
        with pytest.raises(InvalidSignatureError, match="no service identity"):
            _run(strategy, _headers(**{"x-source-service": "reviews-service"}))

    def test_a_proof_from_a_role_bound_to_another_service_is_refused(self):
        strategy = _strategy(_service_binding("reviews-service"))
        with pytest.raises(InvalidSignatureError, match="not bound to service identity"):
            _run(
                strategy,
                _headers(**{"x-source-service": "templates-service", "x-tenant-id": "t-1"}),
            )

    def test_a_header_replayed_for_another_service_id_is_refused(self):
        """A role bound to two services acts as neither a third nor a case variant."""
        strategy = _strategy(_service_binding("reviews-service", "search-service"))
        for named in ("agents-run-contract", "pipeline-node", "connector-worker"):
            with pytest.raises(InvalidSignatureError, match="not bound to service identity"):
                _run(strategy, _headers(**{"x-source-service": named, "x-tenant-id": "t-1"}))

    def test_a_pipeline_role_cannot_replay_a_platform_service_id(self):
        strategy = _strategy(_pipeline_binding(tenant="tenant-7"))
        with pytest.raises(InvalidSignatureError, match="not bound to service identity"):
            _run(
                strategy,
                _headers(**{"x-source-service": "reviews-service", "x-tenant-id": "tenant-7"}),
            )

    def test_an_invalid_proof_is_never_retried_on_the_header_path(self):
        strategy = _strategy(
            _service_binding("reviews-service"),
            _Verifier(error=InvalidSignatureError("identity proof was rejected")),
        )
        with pytest.raises(InvalidSignatureError, match="rejected"):
            _run(strategy, _headers(**{"x-tenant-id": "t-1"}))

    def test_a_proof_bound_caller_is_held_to_its_binding(self):
        strategy = _strategy(_pipeline_binding(tenant="tenant-7"))
        with pytest.raises(InvalidSignatureError, match="tenant"):
            _run(strategy, _headers(**{"x-tenant-id": "tenant-other"}))

    def test_the_strategy_has_no_legacy_path(self):
        assert not hasattr(IAMStrategy, "_legacy_caller")
        assert not hasattr(IAMStrategy, "_emit_legacy_metric")
        assert "mode" not in IAMStrategy.__init__.__code__.co_varnames


# ---------------------------------------------------------------------------
# Who may name a human actor
# ---------------------------------------------------------------------------


class TestOnBehalfOfIsRestricted:
    """Only services seeded ``allowOnBehalfOf`` may act for a user; a runtime role never."""

    _OBO = {
        "authorization": (
            "AWS4-HMAC-SHA256 Credential=AKIA.../..., "
            "SignedHeaders=host;x-tenant-id;x-on-behalf-of-user, Signature=deadbeef"
        ),
        "x-on-behalf-of-user": "u-1",
        "x-tenant-id": "tenant-7",
    }

    def test_a_flagged_platform_service_may_act_for_a_user(self):
        strategy = _strategy(_service_binding("templates-service"))
        principal = _run(
            strategy,
            _headers(**self._OBO),
            identity=_identity("templates-service", ["pipelines:create"], allow_on_behalf_of=True),
        )
        assert principal.metadata["on_behalf_of"]["user_id"] == "u-1"

    def test_an_unflagged_service_naming_a_user_is_refused(self):
        strategy = _strategy(_service_binding("reviews-service"))
        with pytest.raises(InvalidSignatureError, match="on behalf of a user"):
            _run(strategy, _headers(**self._OBO))

    def test_a_pipeline_role_naming_a_user_is_refused_whatever_its_record_says(self):
        strategy = _strategy(_pipeline_binding(tenant="tenant-7"))
        with pytest.raises(InvalidSignatureError, match="on behalf of a user"):
            _run(
                strategy,
                _headers(**self._OBO),
                identity=_identity("pipeline-node", ["assets:read"], allow_on_behalf_of=True),
            )
