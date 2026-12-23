"""IAM authentication strategy for service-to-service calls (signed identity).

Service authority is configured, not assumed — and since signed service identity
it is also VERIFIED. Every Media Lake API method uses
this custom REQUEST authorizer; API Gateway verifies no SigV4 signature on such a
method and reports no ``requestContext.identity.userArn``. So a service caller
proves who it is with ``X-ML-Identity-Proof`` (a presigned
``sts:GetCallerIdentity``, see ``identity_proof.py``), and this strategy:

1. redeems the proof at STS → the caller's role (``VerifiedCaller``), refusing a
   role of another account;
2. reads the role's tags → what it may act as (``caller_binding.py``): a service
   role names its service ids; a per-pipeline or per-connector role is its
   tenant's ``pipeline-node`` / ``connector-worker`` and nothing else;
3. picks the service id (``X-Source-Service`` selects AMONG the ids the role is
   bound to — it is never the identity) and loads its ``SERVICE#{id}`` record,
   whose ``allowedActions`` is the capability CEILING;
4. takes the tenant from the role for a tenant-scoped role (a mismatching
   ``X-Tenant-ID`` is refused) and from ``X-Tenant-ID`` for a platform service,
   which acts across tenants by design (reserved ids refused, never defaulted);
5. narrows the ceiling to an on-behalf-of actor, as before. (The AgentCore Gateway
   no longer calls as a service: ``GatewayClientStrategy`` owns that path.)

A header-only caller — no proof — is refused on every service route, in every
deployment: ``X-Source-Service`` is not an identity and nothing stored or configured
makes it one. A proof is always verified and bound, and an invalid proof is refused.

Only services seeded with ``allowOnBehalfOf`` may name a human actor, and a
tenant-scoped runtime role (pipeline node, trigger, connector Worker) never may.

An on-behalf-of call may also relay the actor's context: ``X-On-Behalf-Of-Teams`` (team
ids) and ``X-On-Behalf-Of-Admin`` (``true`` for a tenant admin). Trust model: the calling
service authenticated the user itself and is trusted to relay that user's context truthfully;
the headers are covered by the SigV4 signature (an unsigned one is refused), a malformed
value is refused, and context without an actor is refused. Teams reach ``principal.teams``
(the ``teams`` authorizer context field). The admin flag becomes ``collections:admin`` in the
effective permissions ONLY when the service's own ceiling holds it, so the claim never lets a
service do more than its ceiling.

The service registry lives in the ``auth`` table::

    PK = "SERVICE#{service_id}"   # e.g. SERVICE#reviews-service
    SK = "IDENTITY"
    {"serviceId", "allowedActions", "rateLimit", "requireSignedIdentity": true}

Unseeded services resolve to empty authority (``allowed_actions=[]``) and are
denied on capability-scoped routes — fail-closed, never ``["*"]``.

The ``agents-run-contract`` identity (both AgentCore runtimes posting a run's
context and events) sends no ``X-Tenant-ID``: its tenant is the run's. For
that identity only, the strategy accepts nothing but ``POST
agents/runs/{runId}/context`` and ``.../events``, looks the run up through the run index
(one GSI3 query) and takes the tenant from the run row, refusing an
``X-Tenant-ID`` that names another tenant. A lookup fault or miss raises
``DependencyError`` (503 with Retry-After), which the runtime's adapter
retries. The caller is the role its proof verifies, bound to
``agents-run-contract`` by its tags like every other service.

The caller proof (``X-ML-Caller-Proof``, ``shared_utilities.caller_proof``;
the design notes) is checked as well, by
its own verifier, for ``agents-run-contract``, ``agents-api`` and ``pipeline-node``:
when sent, the proven role must be the run's pinned runtime role, the agents API's
registered role, or a pipeline role whose tenant tag is the call's tenant. When the
identity proof was also sent, both proofs must name the same role. A
service ``CALLER_PROOF_REQUIRED`` names must send it.
"""

import contextlib
import json
import os
import re
import time

import boto3
from aws_lambda_powertools import Logger

from caller_binding import CallerBinding, CallerBindingResolver
from identity_proof import (
    IDENTITY_PROOF_HEADER,
    IdentityProofVerifier,
    VerifiedCaller,
    caller_from_arn,
)
from models import (
    AuthStrategy,
    InvalidSignatureError,
    Principal,
    PrincipalType,
    ServiceIdentity,
)
from permissions import permission_granted
from pipeline_actor import (
    EXECUTION_ID_HEADER,
    PipelineActor,
    default_execution_lookup,
    default_run_as_lookup,
    default_user_teams,
    is_collections_route,
    resolve_pipeline_actor,
)
from strategies.base import BaseAuthStrategy
from strategies.gateway_client_strategy import (
    DependencyError,
    _default_lookup,
    _default_member_role,
    _default_read,
)

logger = Logger(child=True)

# On-behalf-of context a relaying service forwards with its signed call. Kept in step with
# ``shared_utilities.service_signing`` (the layer-isolated authorizer cannot import it);
# ``tests/guardrails/test_on_behalf_of_context_parity.py`` fails when they drift.
ON_BEHALF_OF_TEAMS_HEADER = "X-On-Behalf-Of-Teams"
ON_BEHALF_OF_ADMIN_HEADER = "X-On-Behalf-Of-Admin"
MAX_ON_BEHALF_OF_TEAMS = 50
_TEAM_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")
#: The capability the relayed tenant-admin flag becomes. Honored only when the acting
#: service's ceiling holds it.
ON_BEHALF_OF_ADMIN_PERMISSION = "collections:admin"


def parse_on_behalf_of_teams(raw: str) -> list[str]:
    """Team ids of an ``X-On-Behalf-Of-Teams`` value; ``ValueError`` when malformed."""
    ids: list[str] = []
    for part in (raw or "").split(","):
        team = part.strip()
        if not team:
            continue
        if not _TEAM_ID.match(team):
            raise ValueError("team id outside the allowed alphabet")
        if team not in ids:
            ids.append(team)
    if len(ids) > MAX_ON_BEHALF_OF_TEAMS:
        raise ValueError("too many team ids")
    return ids


#: The AgentCore runtimes' identity; its tenant comes from the run.
RUN_CONTRACT_SERVICE = "agents-run-contract"
#: The agents API Lambda (teams lookups).
AGENTS_API_SERVICE = "agents-api"
#: Services whose proven role is compared (the first step of the caller proof).
#: Pipeline nodes: their tenant is the proven role's tag (design section 8).
PIPELINE_NODE_SERVICE = "pipeline-node"
#: TAMS live-source nodes: the other identity a pipeline node role binds to
#: (``caller_binding.LIVE_SOURCE_NODE_SERVICE_ID``), with the same tenant rule.
LIVE_SOURCE_NODE_SERVICE = "live-source-node"
#: Both node identities a pipeline role may prove.
NODE_SERVICES = frozenset({PIPELINE_NODE_SERVICE, LIVE_SOURCE_NODE_SERVICE})
#: The pipeline role tag the deploy sets before any node runs.
ROLE_TENANT_TAG = "IntegrationTenantId"
#: Services with their own binding (sections 3 and 8). Every other service's proof
#: must name a role the deploy tagged as a platform caller (section 9).
PROOF_BOUND_SERVICES = frozenset({RUN_CONTRACT_SERVICE, AGENTS_API_SERVICE, *NODE_SERVICES})
#: The IAM tag the deploy sets on every platform Lambda's execution role.
SERVICE_CALLER_TAG = "MediaLakeServiceCaller"
#: A tenant's shared pipeline trigger role (``{prefix}-{env}-pipe-role-{h}-tenant-trigger``).
TRIGGER_ROLE_SUFFIX = "-tenant-trigger"
_PROOF_HEADER = "X-ML-Caller-Proof"


def _account_of(method_arn: str) -> str:
    parts = (method_arn or "").split(":")
    return parts[4] if len(parts) > 5 else ""


def _api_id_of(method_arn: str) -> str:
    parts = (method_arn or "").split(":")
    return parts[5].split("/", 1)[0] if len(parts) > 5 else ""


_VERIFIERS: dict[str, object] = {}


def _shared_proof_cache():
    """The auth table shares verified proofs across containers."""
    name = os.environ.get("AUTH_TABLE_NAME")
    if not name:
        return None
    import boto3

    from .proof_cache import DynamoProofCache

    return DynamoProofCache(boto3.resource("dynamodb").Table(name))


#: role name -> (read at, tags). A role's tags change only on a deploy.
_ROLE_TAGS: dict[str, tuple[float, dict[str, str]]] = {}
_ROLE_TAG_TTL_SECONDS = 300.0
_IAM = None


def _iam_client():
    global _IAM
    if _IAM is None:
        from botocore.config import Config

        _IAM = boto3.client(
            "iam",
            config=Config(
                connect_timeout=2, read_timeout=2, retries={"max_attempts": 2, "mode": "standard"}
            ),
        )
    return _IAM


#: A fault may serve tags this container read up to an hour ago.
_ROLE_TAG_STALE_SECONDS = 3600.0
_SHARED_ROLE_TAGS: object | None = None


def _error_code(err: Exception) -> str:
    response = getattr(err, "response", None)
    if isinstance(response, dict):
        return str((response.get("Error") or {}).get("Code") or type(err).__name__)
    return type(err).__name__


def _shared_role_tags():
    """The auth table's role-tag cache, or None without AUTH_TABLE_NAME."""
    global _SHARED_ROLE_TAGS
    name = os.environ.get("AUTH_TABLE_NAME")
    if not name:
        return None
    if _SHARED_ROLE_TAGS is None:
        from .proof_cache import DynamoRoleTagCache

        _SHARED_ROLE_TAGS = DynamoRoleTagCache(boto3.resource("dynamodb").Table(name))
    return _SHARED_ROLE_TAGS


def _default_role_tags(role_name: str) -> dict[str, str]:
    """The role's tags, from this container (300 s), the auth table, then IAM.

    On an IAM fault, tags this container read within the last hour are served
    (logged); with nothing known the fault is raised.
    """
    now = time.monotonic()
    hit = _ROLE_TAGS.get(role_name)
    if hit is not None and now - hit[0] < _ROLE_TAG_TTL_SECONDS:
        return hit[1]
    shared = _shared_role_tags()
    if shared is not None:
        try:
            tags = shared.get(role_name)
        except Exception:  # noqa: BLE001 — a cache fault is a miss
            tags = None
        if tags is not None:
            _ROLE_TAGS[role_name] = (now, tags)
            return tags
    try:
        raw = _iam_client().list_role_tags(RoleName=role_name).get("Tags") or []
    except Exception as err:
        if hit is not None and now - hit[0] < _ROLE_TAG_STALE_SECONDS:
            logger.warning(
                "Serving cached role tags after an IAM fault",
                extra={"role": role_name, "error": type(err).__name__},
            )
            return hit[1]
        raise
    out = {str(t.get("Key")): str(t.get("Value")) for t in raw if t.get("Key")}
    _ROLE_TAGS[role_name] = (now, out)
    if shared is not None:
        with contextlib.suppress(Exception):
            shared.put(role_name, out)
    return out


def _default_role_tenant(role_name: str) -> str | None:
    """The role's ``IntegrationTenantId`` tag."""
    return _default_role_tags(role_name).get(ROLE_TENANT_TAG)


def _default_verifier(method_arn: str):
    """One verifier per API (its audience), reused across invocations."""
    from shared_utilities.caller_proof import CallerProofVerifier

    api_id = _api_id_of(method_arn)
    verifier = _VERIFIERS.get(api_id)
    if verifier is None:
        verifier = CallerProofVerifier(
            region=os.environ.get("AWS_REGION", "us-east-1"),
            rest_api_id=api_id,
            account_id=_account_of(method_arn),
            shared=_shared_proof_cache(),
        )
        _VERIFIERS[api_id] = verifier
    return verifier


_ROLE_PARAMS: dict[str, str] = {}


def _default_role_param(name: str) -> str:
    """An SSM parameter value, read once per container."""
    value = _ROLE_PARAMS.get(name)
    if value is None:
        value = boto3.client("ssm").get_parameter(Name=name)["Parameter"]["Value"]
        _ROLE_PARAMS[name] = value
    return value


def _default_metric(service_id: str) -> None:
    """EMF: one UnprovenServiceCall for a service call that sent no proof."""
    print(  # noqa: T201 — the EMF line is read from stdout by CloudWatch
        json.dumps(
            {
                "_aws": {
                    "Timestamp": int(time.time() * 1000),
                    "CloudWatchMetrics": [
                        {
                            "Namespace": "MediaLake/Authorizer",
                            "Dimensions": [["ServiceId"]],
                            "Metrics": [{"Name": "UnprovenServiceCall", "Unit": "Count"}],
                        }
                    ],
                },
                "ServiceId": service_id,
                "UnprovenServiceCall": 1,
            }
        )
    )


_RUN_CONTRACT_PATH = re.compile(r"^agents/runs/([^/]+)/(context|events)$")


def _method_and_path(method_arn: str) -> tuple[str, str]:
    """``(METHOD, path)`` from ``arn:...:api-id/stage/METHOD/path`` (as the handler)."""
    parts = (method_arn or "").split(":")
    if len(parts) < 6:
        return "", ""
    path_parts = parts[5].split("/", 3)
    if len(path_parts) < 3:
        return "", ""
    return path_parts[2], path_parts[3] if len(path_parts) > 3 else ""


class IAMStrategy(BaseAuthStrategy):
    """Service principals, identified by a verified signed identity."""

    def __init__(
        self,
        run_lookup=None,
        proof_verifier=None,
        role_param=None,
        metric=None,
        role_tenant=None,
        role_tags=None,
        *,
        verifier: IdentityProofVerifier | None = None,
        bindings: CallerBindingResolver | None = None,
        execution_lookup=None,
        run_as_lookup=None,
        member_role=None,
        user_teams=None,
        access_read=None,
    ):
        """Initialize IAM strategy. Makes no network call.

        Two proofs are checked, each by its own verifier: the signed identity
        (``X-ML-Identity-Proof``; ``verifier`` and ``bindings``) that binds
        every service caller by its role's tags, and the caller proof
        (``X-ML-Caller-Proof``, see ``_prove_caller``) that additionally pins the
        role of ``agents-run-contract``, ``agents-api`` and ``pipeline-node``.

        ``run_lookup`` resolves a run id to its projection; ``proof_verifier``
        answers the caller-proof verifier for a method ARN; ``role_param`` reads
        an SSM parameter; ``metric`` counts a service call with no proof;
        ``role_tenant`` reads a pipeline role's tenant tag; ``role_tags`` reads a
        role's tags. Tests inject them.
        """
        super().__init__(AuthStrategy.IAM)
        self._run_lookup = run_lookup or _default_lookup
        # A pipeline node's actor on a collections route (``pipeline_actor``): the run's
        # record, the pipeline's own run-as, and the acting person's or team's live
        # membership, teams and permissions. None of them is cached.
        self._execution_lookup = execution_lookup or default_execution_lookup
        self._run_as_lookup = run_as_lookup or default_run_as_lookup
        self._member_role = member_role or _default_member_role
        self._user_teams = user_teams or default_user_teams
        self._access_read = access_read or _default_read
        self._proof_verifier = proof_verifier or _default_verifier
        self._role_param = role_param or _default_role_param
        self._metric = metric or _default_metric
        self._role_tags = role_tags or _default_role_tags
        self._role_tenant = role_tenant or (lambda name: self._role_tags(name).get(ROLE_TENANT_TAG))
        #: ``{prefix}-{env}-pipe-role-``: the only roles a pipeline node runs as.
        self._pipeline_role_prefix = os.environ.get("PIPELINE_NODE_ROLE_PREFIX", "")
        #: ``{prefix}-{env}-``: every role this deployment makes, and the only ones
        #: whose tags the authorizer may read (section 9).
        self._service_role_prefix = os.environ.get("SERVICE_CALLER_ROLE_PREFIX", "")
        #: Services that must send a caller proof (design section 5).
        self._proof_required = {
            s.strip() for s in os.environ.get("CALLER_PROOF_REQUIRED", "").split(",") if s.strip()
        }
        #: service id -> SSM parameter holding the role ARN it must prove.
        try:
            self._role_params = json.loads(os.environ.get("CALLER_PROOF_ROLE_PARAMS") or "{}")
        except ValueError:
            self._role_params = {}
        self.dynamodb = boto3.resource("dynamodb")
        self.auth_table_name = os.environ.get("AUTH_TABLE_NAME", "")
        self._verifier = verifier or IdentityProofVerifier()
        self._bindings = bindings

        if not self.auth_table_name:
            logger.warning("AUTH_TABLE_NAME not set in environment variables")

    def can_handle(self, headers: dict[str, str]) -> bool:
        """A service call: SigV4 ``Authorization`` or an identity proof.

        Args:
            headers: Request headers

        Returns:
            True if the request is a service call this strategy must decide.
        """
        auth_header = self._get_header(headers, "Authorization") or ""
        if auth_header.startswith("AWS4-HMAC-SHA256"):
            return True
        # A proof without an Authorization header is still a service call — and
        # must be decided here, never fall through to another strategy.
        return bool(self._get_header(headers, IDENTITY_PROOF_HEADER))

    async def authenticate(self, headers: dict[str, str], **kwargs: dict) -> Principal:
        """Authenticate a service caller from its verified identity.

        Args:
            headers: Request headers
            **kwargs: Additional context (``request_context``)

        Returns:
            Principal with the service identity, tenant and effective permissions.

        Raises:
            InvalidSignatureError: No proof, an invalid proof, a role bound to
                nothing here, a service id the role may not act as, or a tenant
                the caller may not act in.
        """
        request_context = kwargs.get("request_context") or {}
        caller = self._verified_caller(headers, request_context)
        binding = self._bind(caller, headers, request_context)
        service_id = self._select_service_id(headers, binding)

        logger.info(
            "Signed service identity verified",
            extra={
                "caller_arn": caller.arn,
                "role_name": caller.role_name,
                "service_id": service_id,
                "tenant_scoped": binding.tenant_scoped,
                "caller_pipeline_id": binding.pipeline_id,
            },
        )

        method_arn = str(kwargs.get("method_arn") or "")
        # The caller proof (X-ML-Caller-Proof) pins the role of the services it
        # binds, on top of the signed identity's tag binding.
        proven = self._prove_caller(headers, service_id, method_arn)
        if proven is not None and (proven.account, proven.role_name) != (
            caller.account_id,
            caller.role_name,
        ):
            # One container mints both proofs from one credential set, so two
            # different roles mean two callers' proofs combined on one call.
            logger.error(
                "Identity proof and caller proof name different roles",
                extra={"identity_role": caller.role_name, "proven_role": proven.role_name},
            )
            raise InvalidSignatureError("Caller proof does not name the signing role")

        service_identity = self._get_service_identity(service_id)
        tenant_id = self._resolve_tenant(
            headers, binding, service_id, method_arn=method_arn, proven=proven
        )
        if proven is not None and service_id in NODE_SERVICES and binding.tenant_scoped:
            proven_tenant = self._resolve_pipeline_tenant(headers, proven)
            if proven_tenant != tenant_id:
                logger.error(
                    "Pipeline-node proofs name different tenants",
                    extra={"role": proven.role_name},
                )
                raise InvalidSignatureError("Caller proof does not name the caller's tenant")
        elif proven is not None and service_id == AGENTS_API_SERVICE:
            self._bind_role(service_id, proven, self._expected_role(service_id))

        # --- On-behalf-of actor, intersected with the ceiling -----------------
        self._refuse_unpermitted_actor(headers, service_identity, binding)
        on_behalf_of = self._resolve_on_behalf_of(headers, service_identity)
        # Whether the actor's own scopes should narrow the service ceiling. True
        # for the explicit on-behalf-of contract, which always carries them;
        # decided per-call for the gateway-propagated actor below.
        intersect_with_actor = on_behalf_of is not None
        # The acting user's team ids, as the calling service relayed them (signed).
        actor_teams: list[str] = list((on_behalf_of or {}).get("teams") or [])
        # True only for the gateway-propagated human, whose tenant membership
        # (teams, and the role the authorizer reads) rides with the call.
        gateway_actor = False

        # The AgentCore Gateway no longer calls as a SigV4 service with identity
        # headers: it carries its own OAuth token and GatewayClientStrategy takes
        # the actor from the run. No header names a user here.

        # A pipeline node on a collections route acts as the person who started its run,
        # as its run-as, or as itself. Resolved from the run's record and the pipeline's
        # own row, never from a header naming a person (those were refused just above).
        pipeline_actor = self._pipeline_actor(headers, binding, service_id, tenant_id, method_arn)
        if pipeline_actor is not None and not pipeline_actor.is_service:
            actor_teams = list(pipeline_actor.teams)
            if pipeline_actor.user_id:
                on_behalf_of = {
                    "user_id": pipeline_actor.user_id,
                    "permissions": list(pipeline_actor.permissions),
                    "teams": list(pipeline_actor.teams),
                    # Never relayed: a pipeline is not a tenant admin of Collections, even
                    # when the person it acts as is one.
                    "admin": False,
                }

        effective_permissions = service_identity.allowed_actions
        if pipeline_actor is not None and not pipeline_actor.is_service:
            # The ceiling narrowed to what the actor (a person or a run-as team) holds.
            actor_permissions = set(pipeline_actor.permissions)
            effective_permissions = [
                a
                for a in service_identity.allowed_actions
                if permission_granted(actor_permissions, a)
            ]
        elif on_behalf_of is not None and intersect_with_actor:
            # The service's allowed_actions is a CEILING, never a grant: the
            # effective set is the intersection with the actor's own
            # permissions, so an automated call can never exceed what that user
            # could have done by hand. The intersection uses the platform's ONE
            # permission matcher — literal string equality denied every admin,
            # because an actor holding ``*:*`` carries no literal
            # ``pipelines:create`` string yet is granted it (found live: an
            # admin's import failed FORBIDDEN on its first destination call).
            actor_permissions = set(on_behalf_of.get("permissions") or [])
            effective_permissions = [
                a
                for a in service_identity.allowed_actions
                if permission_granted(actor_permissions, a)
            ]
            # The relayed tenant-admin flag becomes ``collections:admin`` for this call, and
            # only when the service's own ceiling grants it: a service never asserts more
            # than it may hold, so the claim cannot widen what the service can do.
            if on_behalf_of.get("admin") and permission_granted(
                service_identity.allowed_actions, ON_BEHALF_OF_ADMIN_PERMISSION
            ):
                if ON_BEHALF_OF_ADMIN_PERMISSION not in effective_permissions:
                    effective_permissions = [*effective_permissions, ON_BEHALF_OF_ADMIN_PERMISSION]
        elif on_behalf_of is None and service_identity.requires_on_behalf_of is True:
            # A service whose capabilities are only meaningful on a user's
            # behalf may not act as itself.
            raise InvalidSignatureError(
                f"Service '{service_id}' requires an on-behalf-of actor for this call"
            )

        # Meter this service. 500000/min: one service id covers ALL calls from that
        # service, and the pipelines deploy worker fans out across many node
        # Lambdas that all identify as one service, so a large deploy is a single
        # caller making a great many calls. This is a deliberately permissive
        # backstop against a runaway loop, not a capacity control.
        #
        # The limiter shards high-volume windows across partition keys and divides
        # the total into exact per-shard quotas, so 500000 is a real ceiling rather
        # than a number the counter cannot reach. Each request probes only a few
        # shards, so metering cost does not scale with this figure.
        self._validate_rate_limit(service_id, {"requestsPerMinute": 500000})

        logger.info(
            "IAM authentication successful",
            extra={
                "service_id": service_id,
                "tenant_id": tenant_id,
                "service_ceiling": service_identity.allowed_actions,
                "effective_permissions": effective_permissions,
                "on_behalf_of": (on_behalf_of or {}).get("user_id"),
            },
        )

        return Principal(
            principalType=PrincipalType.SERVICE,
            principalId=service_id,
            tenantId=tenant_id,
            # The gateway-propagated actor's team ids (the interceptor's
            # X-User-Groups header carries the user's custom:teams), which AVP
            # uses as principal parents and the shared middleware as ctx.teams.
            teams=actor_teams,
            permissions=effective_permissions,
            authStrategy=AuthStrategy.IAM,
            metadata={
                "role_arn": caller.role_arn,
                "caller_arn": caller.arn,
                "account_id": caller.account_id,
                "rate_limit": service_identity.rate_limit,
                # The pipeline / connector a tenant-scoped role belongs to, from
                # its tags. PolicyGenerator forwards the pipeline as
                # ``callerPipelineId``.
                "caller_pipeline_id": binding.pipeline_id or "",
                "caller_connector_id": binding.connector_id or "",
                # The connector's type (its role's ``ConnectorType`` tag), forwarded
                # as ``callerConnectorType``; the assets service stamps it on the
                # cores the Worker registers.
                "caller_connector_type": binding.connector_type or "",
                # Attribution for the destination domain's own authorization and
                # for audit: who this call is being made on behalf of, and the
                # ceiling it was intersected against.
                "on_behalf_of": on_behalf_of,
                "service_ceiling": service_identity.allowed_actions,
                "gateway_actor": gateway_actor,
                # Whether a caller proof named the signing role.
                "caller_proven": proven is not None,
                # Who a pipeline node's collections call acts as (``pipeline_actor``);
                # None on every other call.
                "pipeline_actor": (
                    {
                        "kind": pipeline_actor.kind,
                        "user_id": pipeline_actor.user_id,
                        "team_id": pipeline_actor.team_id,
                        "source": pipeline_actor.source,
                    }
                    if pipeline_actor is not None
                    else None
                ),
            },
        )

    def _pipeline_actor(
        self,
        headers: dict[str, str],
        binding: CallerBinding,
        service_id: str,
        tenant_id: str,
        method_arn: str,
    ) -> PipelineActor | None:
        """The actor of a pipeline node's collections call, or None for any other call.

        The pipeline comes from the caller's own role tags, which the signed identity
        proof verified before this runs: no caller reaches here without one.
        """
        if (
            service_id != PIPELINE_NODE_SERVICE
            or not binding.tenant_scoped
            or not binding.pipeline_id
        ):
            return None
        _, path = _method_and_path(method_arn)
        if not is_collections_route(path):
            return None
        actor = resolve_pipeline_actor(
            tenant_id=tenant_id,
            pipeline_id=binding.pipeline_id,
            execution_id=(self._get_header(headers, EXECUTION_ID_HEADER) or "").strip(),
            execution_lookup=self._execution_lookup,
            run_as_lookup=self._run_as_lookup,
            member_role=self._member_role,
            user_teams=self._user_teams,
            read=self._access_read,
        )
        logger.info(
            "Pipeline actor resolved",
            extra={
                "caller_pipeline_id": binding.pipeline_id,
                "actor_kind": actor.kind,
                "actor_source": actor.source,
            },
        )
        return actor

    # ------------------------------------------------------------------
    # Caller proof
    # ------------------------------------------------------------------

    def _prove_caller(self, headers: dict[str, str], service_id: str, method_arn: str):
        """The proven caller, or None when no proof was sent and none is required."""
        from shared_utilities.caller_proof import ProofRejectedError, ProofUnavailableError

        proof = (self._get_header(headers, _PROOF_HEADER) or "").strip()
        if not proof:
            if self._requires(service_id):
                logger.error("Service call sent no caller proof", extra={"service_id": service_id})
                raise InvalidSignatureError(f"Service '{service_id}' must send a caller proof")
            self._metric(service_id)
            return None
        try:
            caller, source = self._proof_verifier(method_arn).verify_with_source(proof)
        except ProofUnavailableError as e:
            raise DependencyError("caller proof could not be verified") from e
        except ProofRejectedError as e:
            logger.error("Caller proof refused", extra={"service_id": service_id, "reason": str(e)})
            raise InvalidSignatureError("Caller proof refused") from e
        if service_id not in PROOF_BOUND_SERVICES and not self._is_platform_caller(
            caller, service_id
        ):
            # A real proof for a role the deploy did not tag. Once the service
            # requires proofs that is a refusal; until then the call is counted as
            # unproven, which is no weaker than sending no proof at all.
            logger.error(
                "Proven role is not a platform caller",
                extra={"service_id": service_id, "role": caller.role_name},
            )
            if self._requires(service_id):
                raise InvalidSignatureError(f"Caller proof does not name a role of '{service_id}'")
            self._metric(service_id)
            return None
        logger.info(
            "Caller proof verified",
            extra={"service_id": service_id, "role": caller.role_name, "source": source},
        )
        return caller

    def _requires(self, service_id: str) -> bool:
        """Whether ``service_id`` must send a caller proof (``CALLER_PROOF_REQUIRED``).

        A comma-separated list of service ids; ``*`` names every service and
        ``!id`` exempts one (``*,!connector-worker``).
        """
        if f"!{service_id}" in self._proof_required:
            return False
        return "*" in self._proof_required or service_id in self._proof_required

    def _is_platform_caller(self, caller, service_id: str) -> bool:
        """The proven role may act as ``service_id`` (section 9).

        A role of this deployment whose ``MediaLakeServiceCaller`` tag is ``true``
        (any platform service) or names ``service_id`` among space-separated ids.
        Pipeline roles are refused, except a tenant trigger role
        (``...-tenant-trigger``), which runs platform code and may act only as the
        services its tag names, for its own tenant (see ``_bind_trigger_tenant``).
        """
        name = caller.role_name
        if not self._service_role_prefix or not name.startswith(self._service_role_prefix):
            # Not a role of this deployment: no tag to read, and not a platform caller.
            return False
        trigger = self._is_trigger_role(name)
        if (
            self._pipeline_role_prefix
            and name.startswith(self._pipeline_role_prefix)
            and not trigger
        ):
            return False
        try:
            tags = self._role_tags(name) or {}
        except Exception as e:  # noqa: BLE001 — a lookup fault is a dependency fault
            raise DependencyError(f"role tag lookup failed ({_error_code(e)})") from e
        value = str(tags.get(SERVICE_CALLER_TAG) or "")
        if value == "true" and not trigger:
            return True
        return service_id in value.split()

    def _is_trigger_role(self, role_name: str) -> bool:
        return (
            bool(self._pipeline_role_prefix)
            and role_name.startswith(self._pipeline_role_prefix)
            and role_name.endswith(TRIGGER_ROLE_SUFFIX)
        )

    def _bind_trigger_tenant(self, proven, tenant_id: str) -> None:
        """A role whose tag names services (not ``true``) acts only for its tenant.

        Those are the roles the provisioners create per tenant at run time (the
        tenant trigger role, connector roles); their ``TenantId`` tag must match the
        call's tenant, and a role without one is refused.
        """
        if proven is None or not self._service_role_prefix:
            return
        if not proven.role_name.startswith(self._service_role_prefix):
            return
        try:
            tags = self._role_tags(proven.role_name) or {}
        except Exception as e:  # noqa: BLE001 — a lookup fault is a dependency fault
            raise DependencyError(f"role tag lookup failed ({_error_code(e)})") from e
        value = str(tags.get(SERVICE_CALLER_TAG) or "")
        if not value or value == "true":
            return
        role_tenant = str(tags.get("TenantId") or "")
        if not role_tenant or role_tenant != tenant_id:
            logger.error(
                "Tenant-scoped role called for another tenant",
                extra={"role": proven.role_name, "tenant_id": tenant_id},
            )
            raise InvalidSignatureError("X-Tenant-ID does not match the role's tenant")

    def _expected_role(self, service_id: str) -> str:
        param = self._role_params.get(service_id)
        if not param:
            raise InvalidSignatureError(f"No role is registered for '{service_id}'")
        try:
            arn = self._role_param(param)
        except Exception as e:  # noqa: BLE001 — a lookup fault is a dependency fault
            raise DependencyError("role lookup failed") from e
        return str(arn).rsplit("/", 1)[-1]

    @staticmethod
    def _bind_role(service_id: str, proven, expected_role: str) -> None:
        """Refuse unless the proven role is the one the service runs as."""
        if not expected_role or proven.role_name != expected_role:
            logger.error(
                "Proven role does not match the service",
                extra={
                    "service_id": service_id,
                    "expected_role": expected_role,
                    "proven_role": proven.role_name,
                },
            )
            raise InvalidSignatureError(f"Caller proof does not name the role of '{service_id}'")

    # ------------------------------------------------------------------
    # Signed identity
    # ------------------------------------------------------------------

    # Reserved tenant ids that may never be reached from a request, in any
    # casing. ``SYSTEM`` owns the shipped template library and ``PLATFORM`` owns
    # deployment-authored platform-scope content; both are service-write-only.
    RESERVED_TENANT_IDS = frozenset({"system", "platform"})

    def _verified_caller(self, headers: dict[str, str], request_context: dict) -> VerifiedCaller:
        """The caller's role, as STS (or API Gateway, on an AWS_IAM method) reported it.

        A call with no proof is refused: ``X-Source-Service`` is not an identity.
        """
        identity = request_context.get("identity") or {}
        user_arn = identity.get("userArn")
        if user_arn:
            # An AWS_IAM method: API Gateway itself verified the signature.
            return caller_from_arn(str(user_arn))
        proof = self._get_header(headers, IDENTITY_PROOF_HEADER)
        if not proof:
            raise InvalidSignatureError(
                "Service calls must carry a signed identity "
                f"({IDENTITY_PROOF_HEADER}); X-Source-Service is not an identity"
            )
        audience = (self._get_header(headers, "Host") or "").split(":", 1)[0]
        return self._verifier.verify(proof, audience=audience)

    def _bind(
        self, caller: VerifiedCaller, headers: dict[str, str], request_context: dict
    ) -> CallerBinding:
        """What the verified role may act as: by its tags here, by a satellite record elsewhere."""
        account_id = str(request_context.get("accountId") or os.environ.get("AWS_ACCOUNT_ID") or "")
        if not account_id:
            # Without it a same-named role in ANOTHER account would be resolved
            # against this account's role tags. Fail closed.
            raise InvalidSignatureError("the API account is unknown; cannot bind the caller")
        if caller.account_id == account_id:
            return self._binding_resolver().resolve(caller)
        # Another account: only a connector Worker a tenant runs in a satellite
        # account it onboarded. Everything else is refused there.
        logger.info(
            "Signed caller from another account — resolving as a satellite Worker",
            extra={"caller_arn": caller.arn, "api_account": account_id},
        )
        return self._binding_resolver().resolve_satellite(
            caller, tenant_id=self._get_header(headers, "X-Tenant-ID") or ""
        )

    def _binding_resolver(self) -> CallerBindingResolver:
        if self._bindings is None:
            table = self.dynamodb.Table(self.auth_table_name) if self.auth_table_name else None
            self._bindings = CallerBindingResolver(auth_table=table)
        return self._bindings

    def _select_service_id(self, headers: dict[str, str], binding: CallerBinding) -> str:
        """The service id this call acts as — one the signed role is bound to."""
        requested_raw = (self._get_header(headers, "X-Source-Service") or "").strip()
        requested = self._normalize_service_id(requested_raw) if requested_raw else ""
        if requested:
            if requested not in binding.service_ids:
                logger.error(
                    "Signed role may not act as the requested service",
                    extra={
                        "role_name": binding.role_name,
                        "requested_service": requested,
                        "bound_services": list(binding.service_ids),
                    },
                )
                raise InvalidSignatureError(
                    f"Caller role is not bound to service identity '{requested}'"
                )
            return requested
        if len(binding.service_ids) == 1:
            return binding.service_ids[0]
        if binding.default_service_id and binding.default_service_id in binding.service_ids:
            return binding.default_service_id
        raise InvalidSignatureError(
            "Caller role holds several service identities; X-Source-Service must name one"
        )

    def _resolve_tenant(
        self,
        headers: dict[str, str],
        binding: CallerBinding,
        service_id: str,
        *,
        method_arn: str = "",
        proven=None,
    ) -> str:
        """A tenant-scoped role's own tenant, the run's tenant for the run-contract
        identity, a caller-proven pipeline role's tenant tag, or the tenant a
        platform service names."""
        if binding.tenant_scoped:
            tenant_id = str(binding.tenant_id)
            claimed = (self._get_header(headers, "X-Tenant-ID") or "").strip()
            if claimed and claimed != tenant_id:
                logger.error(
                    "Tenant-scoped caller named another tenant",
                    extra={"service_id": service_id, "role_name": binding.role_name},
                )
                raise InvalidSignatureError("X-Tenant-ID does not match the caller's tenant")
            if tenant_id.lower() in self.RESERVED_TENANT_IDS:
                raise InvalidSignatureError(f"Tenant id '{tenant_id}' is reserved")
            return tenant_id
        if service_id == RUN_CONTRACT_SERVICE:
            return self._resolve_run_tenant(method_arn, headers, proven=proven)
        if service_id in NODE_SERVICES and proven is not None:
            return self._resolve_pipeline_tenant(headers, proven)
        tenant_id = self._resolve_service_tenant(headers, service_id)
        # A caller-proven per-tenant role (the tenant trigger role, a connector
        # role) acts only for the tenant its tags name.
        self._bind_trigger_tenant(proven, tenant_id)
        return tenant_id

    def _resolve_service_tenant(self, headers: dict[str, str], service_id: str) -> str:
        """Resolve a platform service call's tenant, failing closed on absence.

        A platform service acts across tenants by design, so the tenant is a
        parameter of the call — required, never defaulted, never a reserved id.
        """
        tenant_id = (self._get_header(headers, "X-Tenant-ID") or "").strip()
        if not tenant_id:
            logger.error(
                "Service call omitted X-Tenant-ID — failing closed",
                extra={"service_id": service_id},
            )
            raise InvalidSignatureError("Service calls must supply an explicit X-Tenant-ID")

        if tenant_id.lower() in self.RESERVED_TENANT_IDS:
            logger.error(
                "Service call named a reserved tenant id",
                extra={"service_id": service_id, "tenant_id": tenant_id},
            )
            raise InvalidSignatureError(f"Tenant id '{tenant_id}' is reserved")

        return tenant_id

    # ------------------------------------------------------------------
    # Actors
    # ------------------------------------------------------------------

    @staticmethod
    def _may_name_actor(service_identity: ServiceIdentity, binding: CallerBinding) -> bool:
        """Only a flagged platform service may act for a human; a runtime role never."""
        return service_identity.allow_on_behalf_of is True and not binding.tenant_scoped

    def _refuse_unpermitted_actor(
        self,
        headers: dict[str, str],
        service_identity: ServiceIdentity,
        binding: CallerBinding,
    ) -> None:
        """Refuse ``X-On-Behalf-Of-User`` from a caller that may not name an actor.

        Refused, not ignored: a service asserting a person it is not trusted to act
        for is a misconfiguration or an attack, and silently dropping the header
        would let the call proceed under the service's own authority instead.
        """
        if not (self._get_header(headers, "X-On-Behalf-Of-User") or "").strip():
            return
        if self._may_name_actor(service_identity, binding):
            return
        logger.error(
            "On-behalf-of actor from a caller that may not name one",
            extra={
                "service_id": service_identity.service_id,
                "tenant_scoped": binding.tenant_scoped,
            },
        )
        raise InvalidSignatureError(
            f"Service '{service_identity.service_id}' may not act on behalf of a user"
        )

    def _resolve_pipeline_tenant(self, headers: dict[str, str], proven) -> str:
        """A proven pipeline node's tenant: its pipeline role's tag (design section 8).

        The role must be a pipeline role. A role without the tag, a reserved
        tenant, or an ``X-Tenant-ID`` naming another tenant is refused; an IAM
        fault is a dependency fault, never a permit.
        """
        role = proven.role_name
        if not self._pipeline_role_prefix or not role.startswith(self._pipeline_role_prefix):
            logger.error("Pipeline-node proof names no pipeline role", extra={"role": role})
            raise InvalidSignatureError("Caller proof does not name a pipeline role")
        try:
            tenant_id = (self._role_tenant(role) or "").strip()
        except Exception as e:  # noqa: BLE001 — a lookup fault is a dependency fault
            raise DependencyError("pipeline role lookup failed") from e
        if not tenant_id:
            logger.error("Pipeline role carries no tenant tag", extra={"role": role})
            raise InvalidSignatureError("Pipeline role carries no tenant")
        if tenant_id.lower() in self.RESERVED_TENANT_IDS:
            raise InvalidSignatureError(f"Tenant id '{tenant_id}' is reserved")
        declared = (self._get_header(headers, "X-Tenant-ID") or "").strip()
        if declared and declared != tenant_id:
            logger.error(
                "Pipeline-node call named another tenant than its role's",
                extra={"role": role, "declared": declared},
            )
            raise InvalidSignatureError("X-Tenant-ID does not match the pipeline's tenant")
        return tenant_id

    def _resolve_run_tenant(self, method_arn: str, headers: dict[str, str], *, proven=None) -> str:
        """The tenant of the run an ``agents-run-contract`` call writes to.

        Refuses the identity on any route but ``POST agents/runs/{id}/context``
        and ``.../events``. A lookup fault or miss is a dependency failure
        (``DependencyError``, 503), never a permit.
        """
        method, path = _method_and_path(method_arn)
        match = _RUN_CONTRACT_PATH.match(path) if method == "POST" else None
        if not match:
            logger.error(
                "Run-contract identity used outside the run context/events routes",
                extra={"method": method, "path": path},
            )
            raise InvalidSignatureError(
                f"Service '{RUN_CONTRACT_SERVICE}' may only post a run's context or events"
            )
        run_id = match.group(1)
        try:
            projection = self._run_lookup(run_id)
        except Exception as e:  # noqa: BLE001 — any lookup fault is a dependency fault
            raise DependencyError("run lookup failed") from e
        if projection is None:
            raise DependencyError("run not found")
        tenant_id = str(projection.get("tenant_id") or "").strip()
        if not tenant_id or not str(projection.get("PK") or "").startswith(f"TENANT#{tenant_id}#"):
            raise InvalidSignatureError("Run carries no tenant")
        if tenant_id.lower() in self.RESERVED_TENANT_IDS:
            raise InvalidSignatureError(f"Tenant id '{tenant_id}' is reserved")
        declared = (self._get_header(headers, "X-Tenant-ID") or "").strip()
        if declared and declared != tenant_id:
            logger.error(
                "Run-contract call named another tenant than the run's",
                extra={"run_id": run_id},
            )
            raise InvalidSignatureError("X-Tenant-ID does not match the run's tenant")
        if proven is not None:
            # The signer must be the runtime role of the run's pinned deployment.
            self._bind_role(
                RUN_CONTRACT_SERVICE, proven, str(projection.get("runtime_role_name") or "")
            )
        return tenant_id

    def _resolve_on_behalf_of(
        self, headers: dict[str, str], service_identity: ServiceIdentity
    ) -> dict | None:
        """Resolve an on-behalf-of actor, or ``None``.

        The caller is a verified platform service, which is trusted to assert the
        actor it acts for — the ceiling intersection in ``authenticate`` is what
        keeps that safe. The actor headers must still be inside the request's
        SigV4 ``SignedHeaders``, so a client library that forgot to sign them
        fails loudly instead of acting as the bare service.
        """
        actor_id = (self._get_header(headers, "X-On-Behalf-Of-User") or "").strip()
        raw_teams = (self._get_header(headers, ON_BEHALF_OF_TEAMS_HEADER) or "").strip()
        raw_admin = (self._get_header(headers, ON_BEHALF_OF_ADMIN_HEADER) or "").strip()
        if not actor_id:
            if raw_teams or raw_admin:
                # Context of an actor nobody named: refused, never silently dropped.
                raise InvalidSignatureError("On-behalf-of context without an on-behalf-of actor")
            return None

        signed = self._signed_header_names(headers)
        required = {"x-on-behalf-of-user", "x-tenant-id"}
        missing = required - signed
        if missing:
            logger.error(
                "On-behalf-of actor supplied outside the request signature",
                extra={
                    "service_id": service_identity.service_id,
                    "unsigned_headers": sorted(missing),
                },
            )
            raise InvalidSignatureError(
                "On-behalf-of actor headers must be covered by the request signature"
            )

        raw_perms = (self._get_header(headers, "X-On-Behalf-Of-Permissions") or "").strip()
        permissions = [p.strip() for p in raw_perms.split(",") if p.strip()] if raw_perms else []
        if raw_perms and "x-on-behalf-of-permissions" not in signed:
            raise InvalidSignatureError(
                "On-behalf-of permission claims must be covered by the request signature"
            )

        teams: list[str] = []
        if raw_teams:
            if ON_BEHALF_OF_TEAMS_HEADER.lower() not in signed:
                raise InvalidSignatureError(
                    "On-behalf-of team claims must be covered by the request signature"
                )
            try:
                teams = parse_on_behalf_of_teams(raw_teams)
            except ValueError as e:
                raise InvalidSignatureError("On-behalf-of team claims are malformed") from e
        admin = False
        if raw_admin:
            if ON_BEHALF_OF_ADMIN_HEADER.lower() not in signed:
                raise InvalidSignatureError(
                    "On-behalf-of admin claim must be covered by the request signature"
                )
            if raw_admin.lower() != "true":
                raise InvalidSignatureError("On-behalf-of admin claim is malformed")
            admin = True

        return {"user_id": actor_id, "permissions": permissions, "teams": teams, "admin": admin}

    def _signed_header_names(self, headers: dict[str, str]) -> set[str]:
        """Lower-cased header names covered by the SigV4 signature."""
        auth_header = self._get_header(headers, "Authorization") or ""
        match = re.search(r"SignedHeaders=([^,\s]+)", auth_header)
        if not match:
            return set()
        return {h.strip().lower() for h in match.group(1).split(";") if h.strip()}

    def _normalize_service_id(self, source_service: str) -> str:
        """Normalise an ``X-Source-Service`` value to a kebab-case service id.

        Accepts ``GroupsService`` / ``groups-service`` and returns the stable id
        (``groups-service``) the ``SERVICE#{id}`` record and the role's
        ``medialake:service-ids`` tag use.
        """
        value = source_service.strip()
        kebab = re.sub(r"([A-Z])", r"-\1", value).lower().lstrip("-")
        kebab = re.sub(r"[^a-z0-9-]", "-", kebab)
        kebab = re.sub(r"-+", "-", kebab).strip("-")
        return kebab

    def _get_service_identity(self, service_id: str) -> ServiceIdentity:
        """Get service identity configuration from DynamoDB — fail-closed.

        Fail-closed posture:

        - **Missing table config** → **raise** (infrastructure fault, deny).
        - **DynamoDB error** → **raise** (infrastructure fault, deny).
        - **Unknown / unconfigured service** (no item) → recognised principal
          with **empty** ``allowed_actions`` (``[]``). Denied on any
          capability-scoped route. Never ``["*"]``.
        """
        if not self.auth_table_name:
            logger.error(
                "AUTH_TABLE_NAME not configured — failing closed",
                extra={"service_id": service_id},
            )
            raise InvalidSignatureError("Service identity store is not configured")

        try:
            table = self.dynamodb.Table(self.auth_table_name)
            response = table.get_item(Key={"PK": f"SERVICE#{service_id}", "SK": "IDENTITY"})
        except Exception as e:
            logger.error(
                "Failed to fetch service identity — failing closed",
                extra={"service_id": service_id, "error": str(e)},
            )
            raise InvalidSignatureError("Unable to resolve service identity") from e

        if "Item" not in response:
            logger.warning(
                "Service identity not found — granting no capabilities (fail-closed)",
                extra={"service_id": service_id},
            )
            return ServiceIdentity(
                serviceId=service_id,
                allowedActions=[],
                rateLimit={"requestsPerMinute": 1000, "burstLimit": 100},
            )

        return ServiceIdentity(**response["Item"])
