"""CDK assertion tests for SearchServiceStack.

Pins the flag-driven search infrastructure contract:

- The NEW search-config DynamoDB table (Errata C): PK/SK only, NO GSIs,
  on-demand, DESTROY policy in non-prod.
- The SEARCHCONFIG projection worker (search domain owns the query path):
  its env vars (search-config table it writes + schema table it reads), the
  SQS queue + DLQ, and the observability alarms (DLQ depth + worker
  errors).
- The EventBridge rule routing the SEARCHCONFIG event set (four
  detail-types; NOT SchemaCreated / NamespaceConfigUpdated).
- The read API Lambda carries the search-config table env var so the query
  builder can consult the projection.


"""

import json

import pytest
from aws_cdk import App, Environment
from aws_cdk.assertions import Template

from constants import SearchService
from stacks.search_service_stack import SearchServiceStack, SearchServiceStackProps
from tests._consumer_routes import consumer_template

_ACCOUNT = "123456789012"
_REGION = "us-east-1"
_PREFIX = "ml2"
_ENV = "dev"


def _create_stack(
    environment: str = _ENV,
    resource_prefix: str = _PREFIX,
    *,
    intent_router_enabled: bool = False,
    capture_channel_ranks: bool = False,
    intent_router_budget_ms: int = 8000,
    region: str = _REGION,
) -> Template:
    app = App()
    env = Environment(account=_ACCOUNT, region=region)
    stack = SearchServiceStack(
        app,
        f"Search-{environment}",
        props=SearchServiceStackProps(
            environment=environment,
            resource_prefix=resource_prefix,
            event_bus_name=f"{resource_prefix}-{environment}-events",
            intent_router_enabled=intent_router_enabled,
            capture_channel_ranks=capture_channel_ranks,
            intent_router_budget_ms=intent_router_budget_ms,
        ),
        env=env,
    )
    return consumer_template(Template.from_stack(stack))


@pytest.fixture(scope="module")
def template() -> Template:
    return _create_stack()


# ---------------------------------------------------------------------------
# Search-config table (Errata C)
# ---------------------------------------------------------------------------


def _table_by_construct(template: Template, fragment: str) -> dict:
    """One table's synthesized resource, found by its construct id.

    Found by ID rather than by taking the only table: the stack owns TWO now, and a test
    that asserted "the one table" would silently start asserting about whichever one CDK
    happened to emit first.
    """
    tables = template.find_resources("AWS::DynamoDB::GlobalTable")
    matching = [r for rid, r in tables.items() if fragment in rid]
    assert len(matching) == 1, f"expected exactly one {fragment} table, found {len(matching)}"
    return matching[0]


class TestSearchConfigTable:
    def _table_props(self, template: Template) -> dict:
        return _table_by_construct(template, "SearchConfigTable")["Properties"]

    def test_the_stack_owns_four_tables(self, template: Template) -> None:
        """The profile read model, the result-set cache, the saved matches and their match state. SEPARATE on purpose: the cache
        carries a TTL attribute, and a TTL on the table holding profiles means a bug that
        ever wrote `expires_at` onto a SEARCHPROFILE# row would DELETE a tenant's profile."""
        template.resource_count_is("AWS::DynamoDB::GlobalTable", 4)
        template.resource_count_is("AWS::DynamoDB::Table", 0)

    def test_table_has_pk_sk_only(self, template: Template) -> None:
        props = self._table_props(template)
        key_schema = {k["KeyType"]: k["AttributeName"] for k in props.get("KeySchema", [])}
        assert key_schema.get("HASH") == "PK"
        assert key_schema.get("RANGE") == "SK"

    def test_table_has_no_gsis(self, template: Template) -> None:
        """Errata C: PK/SK only — no GSIs on the search-config table."""
        props = self._table_props(template)
        assert not props.get("GlobalSecondaryIndexes"), (
            "search-config table must have NO GSIs (Errata C)"
        )

    def test_table_is_on_demand(self, template: Template) -> None:
        props = self._table_props(template)
        # TableV2 on-demand renders as PAY_PER_REQUEST billing (no provisioned).
        billing = props.get("BillingMode")
        assert billing in (None, "PAY_PER_REQUEST") or "BillingMode" not in props

    def test_table_destroy_policy_in_nonprod(self, template: Template) -> None:
        assert _table_by_construct(template, "SearchConfigTable").get("DeletionPolicy") == "Delete"

    def test_the_profile_table_has_no_ttl(self, template: Template) -> None:
        """The whole reason the cache is a second table. A TTL here could delete a
        profile."""
        assert not self._table_props(template).get("TimeToLiveSpecification")


class TestTheResultSetCacheTable:
    """A cache whose isolation is structural and whose rows expire."""

    def _props(self, template: Template) -> dict:
        return _table_by_construct(template, "SearchResultSetTable")["Properties"]

    def test_it_exists(self, template: Template) -> None:
        assert self._props(template)

    def test_the_tenant_is_the_partition_key(self, template: Template) -> None:
        """Isolation is structural: a get_item scoped to one partition cannot return another
        tenant's ordering whatever the hashed key does."""
        key_schema = {k["KeyType"]: k["AttributeName"] for k in self._props(template)["KeySchema"]}
        assert key_schema.get("HASH") == "PK"
        assert key_schema.get("RANGE") == "SK"

    def test_ttl_is_enabled_on_expires_at(self, template: Template) -> None:
        """Without it the cache never expires and a reindex can serve a stale ordering
        indefinitely — the TTL is a correctness bound, not a cost measure.

        `TableV2` renders TTL at the TOP level of the resource, not inside `Replicas`,
        which is worth pinning: asserting it inside the replica specs passes vacuously
        against a table that has no TTL at all.
        """
        ttl = self._props(template).get("TimeToLiveSpecification")
        assert ttl, "the result-set cache must have a TTL"
        assert ttl["Enabled"] is True
        assert ttl["AttributeName"] == "expires_at"

    def test_it_has_no_gsis(self, template: Template) -> None:
        """Every read is a point get by (tenant, key). A GSI would be an index nothing
        queries."""
        assert not self._props(template).get("GlobalSecondaryIndexes")

    def test_it_is_destroyed_with_the_stack(self, template: Template) -> None:
        """Every row is reconstructible by re-running the pipeline, which produces the
        identical ordering because fusion's ordering is total and reproducible."""
        resource = _table_by_construct(template, "SearchResultSetTable")
        assert resource.get("DeletionPolicy") == "Delete"


# ---------------------------------------------------------------------------
# The SEARCHCONFIG projection plane is retired (plan C.6)
# ---------------------------------------------------------------------------


class TestTheSearchConfigProjectionPlaneIsGone:
    """The per-tenant ``SEARCHCONFIG#`` document decided, at QUERY time, which
    fields a tenant could match, facet and sort on. It has been replaced by search
    profiles: exposure is settled when a binding is ACTIVATED, which fails loudly at
    publish time instead of silently narrowing a tenant's searchable set later.

    So the worker, its queue, its alarms, its EventBridge rule and its cross-domain
    schema-table grant should all be absent from the synthesized template. Asserting
    absence matters because a Lambda left behind still consumes its trigger — it
    would keep writing rows nothing reads, on every schema event.
    """

    def test_the_projection_worker_lambda_is_not_synthesized(self, template: Template) -> None:
        fns = template.find_resources("AWS::Lambda::Function")
        assert [lid for lid in fns if "SearchConfigProjectorFn" in lid] == []

    def test_its_queue_and_dlq_are_gone(self, template: Template) -> None:
        queues = template.find_resources("AWS::SQS::Queue")
        assert [qid for qid in queues if "SearchConfigQueue" in qid] == []
        assert [qid for qid in queues if "SearchConfigDlq" in qid] == []

    def test_its_alarms_are_gone(self, template: Template) -> None:
        alarms = template.find_resources("AWS::CloudWatch::Alarm")
        assert [a for a in alarms if "SearchConfigDlqDepthAlarm" in a] == []
        assert [a for a in alarms if "SearchConfigWorkerErrorsAlarm" in a] == []

    def test_no_rule_subscribes_to_the_ad11_schema_event_set(self, template: Template) -> None:
        """The four schema detail-types the projector consumed. A surviving rule
        would deliver to a queue with no consumer and dead-letter every event."""
        retired = {
            "SchemaDefinitionUpdated",
            "SchemaVersionPublished",
            "SchemaDeprecated",
            "SchemaArchived",
        }
        for rule in template.find_resources("AWS::Events::Rule").values():
            pattern = rule["Properties"].get("EventPattern") or {}
            assert not retired & set(pattern.get("detail-type") or []), pattern

    def test_the_cross_domain_schema_table_grant_is_gone(self, template: Template) -> None:
        """Only the projector read the schema table. Search should no longer hold
        any grant on another domain's table."""
        statements: list[dict] = []
        for res in template.find_resources("AWS::IAM::Policy").values():
            statements.extend(res["Properties"]["PolicyDocument"]["Statement"])
        assert [s for s in statements if s.get("Sid") == "SchemaTableReadForSearchConfig"] == []


class TestTheSearchOwnedTableSurvivesForProfiles:
    """The table is NOT destroyed with the projection plane: ``profile_store`` reads
    the same table under ``SEARCHPROFILE#`` / ``BINDINGPROJECTION#`` keys, so
    removing it would take the profile read model with it."""

    def test_the_table_still_exists(self, template: Template) -> None:
        # TableV2 renders as AWS::DynamoDB::GlobalTable, not ::Table. Found by construct
        # id rather than by count: the stack owns a second table (the result-set cache)
        # now, and a count would pass while naming the wrong one.
        assert _table_by_construct(template, "SearchConfigTable")

    def test_the_profile_projector_still_writes_it(self, template: Template) -> None:
        fns = template.find_resources("AWS::Lambda::Function")
        matching = {lid: r for lid, r in fns.items() if "SearchProfileProjectorFn" in lid}
        assert len(matching) == 1, f"expected one profile projector, found {list(matching)}"
        env = next(iter(matching.values()))["Properties"]["Environment"]["Variables"]
        assert "SEARCH_CONFIG_TABLE_NAME" in env


# ---------------------------------------------------------------------------
# Read API Lambda — reads the profile model from the search-owned table
# ---------------------------------------------------------------------------


class TestReadApiWiring:
    def test_api_lambda_has_search_config_table_env_var(self, template: Template) -> None:
        fns = template.find_resources("AWS::Lambda::Function")
        api_fns = {lid: r for lid, r in fns.items() if "SearchApiFn" in lid}
        assert api_fns
        env = next(iter(api_fns.values()))["Properties"]["Environment"]["Variables"]
        assert "SEARCH_CONFIG_TABLE_NAME" in env


class TestTheSearchApiRunsOnAFullVcpu:
    """The fan-out needs CPU, not a longer timeout.

    One request now dispatches every declared channel in a single `msearch`, embeds the
    query once PER VECTOR CHANNEL ON ITS OWN THREAD, then merges, fuses, caps and
    materializes an ordering of up to `fusion.depth` rows before cutting a page out of it.
    Lambda allocates CPU IN PROPORTION TO MEMORY, so on the default API profile that work
    runs on a fraction of a vCPU and the fan-out is nearly serial however wide it is — a
    limit no timeout increase can move, because the wall clock is spent on a fraction of a
    core rather than on waiting.
    """

    def _api_fn(self, template: Template) -> dict:
        fns = template.find_resources("AWS::Lambda::Function")
        api_fns = [r for lid, r in fns.items() if "SearchApiFn" in lid]
        assert len(api_fns) == 1, f"expected exactly one search API function, got {len(api_fns)}"
        return api_fns[0]["Properties"]

    def test_the_api_function_is_sized_at_lambdas_ceiling(self, template: Template) -> None:
        """10240 MB is Lambda's maximum, asserted as the NUMBER rather than through the
        profile object — the profile is what the stack asked for, this is what
        CloudFormation will actually create.

        Raised from 1769 (the ≈1 vCPU boundary) when the route gained CONCURRENT vector
        lanes. One vCPU was the right size while the route was one round trip plus rank
        arithmetic; it is the wrong size once several lanes each deserialize their own hit
        payload, because one core serializes exactly the work the threading exists to
        overlap.
        """
        assert self._api_fn(template)["MemorySize"] == 10240

    def test_it_is_not_left_on_the_light_api_default(self, template: Template) -> None:
        """The regression this pins. Dropping the `profile=` argument is a one-line edit
        that changes no behaviour visible in any test except latency under fan-out."""
        assert self._api_fn(template)["MemorySize"] != 512

    def test_the_timeout_is_the_profiles_and_only_just_outlives_the_gateway(
        self, template: Template
    ) -> None:
        """API_PARALLEL buys vCPU, not time — and 35 s is not "inside" API Gateway's envelope.

        The gateway gives up at 30 s, so the extra five seconds buy nothing a caller will
        ever see; what they buy is an invocation that finishes and logs instead of being cut
        off mid-request, which is the difference between a diagnosable timeout and a silent
        one. A materially longer timeout would be worse than useless: it would keep work
        running, and billing, for a client that has already been answered with a 504.
        """
        assert self._api_fn(template)["Timeout"] == 35


class TestTheRerankSeamIsWiredAndLeastPrivilege:
    """Rerank ships DISABLED on every seeded profile, so this is wiring for a stage
    an operator turns on by editing a profile — the whole point of putting the setting there.

    Which means the wiring has to be correct BEFORE anyone uses it: a missing env var or a
    missing grant would surface only when a tenant flips the switch, as "the model is
    unavailable" with nothing pointing at the deployment.
    """

    def _api_fn(self, template: Template) -> dict:
        fns = template.find_resources("AWS::Lambda::Function")
        api_fns = [r for lid, r in fns.items() if "SearchApiFn" in lid]
        assert len(api_fns) == 1
        return api_fns[0]["Properties"]

    def test_the_api_function_carries_the_shared_api_base_url(self, template: Template) -> None:
        """The gateway reads it through `shared_utilities.service_urls`. Unset is a supported
        posture — the stage reports unavailable and the fused ordering is returned — but unset
        by ACCIDENT is a stage nobody can turn on."""
        env = self._api_fn(template)["Environment"]["Variables"]
        assert "PLATFORM_API_BASE_URL" in env

    def test_it_is_granted_invoke_on_the_rerank_route(self, template: Template) -> None:
        policies = template.find_resources("AWS::IAM::Policy")
        granted = [
            resource
            for policy in policies.values()
            for statement in policy["Properties"]["PolicyDocument"]["Statement"]
            if "execute-api:Invoke" in str(statement.get("Action"))
            for resource in _as_list(statement.get("Resource"))
        ]
        assert any(
            isinstance(r, str) and r.endswith("*/*/POST/v1/models/rerank") for r in granted
        ), f"no execute-api grant for POST /v1/models/rerank: {granted}"

    def test_it_is_granted_invoke_on_get_collection_only(self, template: Template) -> None:
        """The `collectionId` filter's readability check reads one collection and nothing else."""
        policies = template.find_resources("AWS::IAM::Policy")
        granted = [
            resource
            for policy in policies.values()
            for statement in policy["Properties"]["PolicyDocument"]["Statement"]
            if "execute-api:Invoke" in str(statement.get("Action"))
            for resource in _as_list(statement.get("Resource"))
            if isinstance(resource, str) and "collections" in resource
        ]
        assert granted == [next(r for r in granted if r.endswith("*/*/GET/v1/collections/*"))], (
            granted
        )

    def test_the_grant_is_not_a_wildcard_over_every_models_route(self, template: Template) -> None:
        """`*/v1/models/*` would carry the model registry, the prompt catalog and the
        invocation history. A search request sends a query with candidate documents and reads
        back scores; it has no business in any of the rest."""
        policies = template.find_resources("AWS::IAM::Policy")
        granted = [
            resource
            for policy in policies.values()
            for statement in policy["Properties"]["PolicyDocument"]["Statement"]
            if "execute-api:Invoke" in str(statement.get("Action"))
            for resource in _as_list(statement.get("Resource"))
            if isinstance(resource, str)
        ]
        assert not [r for r in granted if r.endswith("/v1/models/*")], granted


def _as_list(value) -> list:
    """A CloudFormation `Resource` is a string or a list of them."""
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


# ---------------------------------------------------------------------------
# Intent-router reachability
# ---------------------------------------------------------------------------


class TestTheIntentRouterFlagReachesTheApi:
    """The flag is the whole difference between a feature and dead code.

    Every phase behind ``SEARCH_INTENT_ROUTER_ENABLED`` — the gateway, the answer
    cache, the modality mapping, the rank-space fusion — is unreachable unless this
    one environment variable arrives as the literal string ``"true"``. The gateway
    treats anything else as off and never logs a reason, so a broken hand-off here
    would be invisible in production rather than loud.
    """

    @staticmethod
    def _api_env(template: Template) -> dict:
        functions = template.find_resources("AWS::Lambda::Function")
        matches = [
            props
            for props in functions.values()
            if (props.get("Properties", {}).get("FunctionName") or "").endswith("search-api")
        ]
        assert len(matches) == 1, (
            f"expected exactly one search-api function, found "
            f"{[p.get('Properties', {}).get('FunctionName') for p in functions.values()]}"
        )
        return matches[0]["Properties"]["Environment"]["Variables"]

    def test_the_flag_is_the_literal_string_true_when_consulted(self) -> None:
        env = self._api_env(_create_stack(intent_router_enabled=True))
        assert env["SEARCH_INTENT_ROUTER_ENABLED"] == "true"

    def test_the_flag_is_false_by_default(self) -> None:
        """Default off, and off means the string ``"false"``, not an absent variable.

        Present-and-false is the stronger shape: it distinguishes "configured off"
        from "the wiring never ran", which are the two states a deploy could be in
        and which an absent variable renders identical.
        """
        env = self._api_env(_create_stack())
        assert env["SEARCH_INTENT_ROUTER_ENABLED"] == "false"

    def test_the_bound_router_and_its_table_are_passed_regardless_of_the_flag(self) -> None:
        """Both are deterministic, so the flag alone can be flipped later.

        The gateway reads the router's Deployment from the runtime table by name and
        invokes only this alias; no SSM parameter is involved any more.
        """
        for enabled in (True, False):
            env = self._api_env(_create_stack(intent_router_enabled=enabled))
            assert env["SEARCH_INTENT_ROUTER_FUNCTION"] == (
                f"arn:aws:lambda:{_REGION}:{_ACCOUNT}:function:"
                f"{_PREFIX}-{_ENV}-model-search-intent-router:live"
            )
            assert env["MODELS_RUNTIME_TABLE_NAME"] == f"{_PREFIX}-{_ENV}-models-runtime"
            assert "SEARCH_INTENT_ROUTER_SSM_PATH" not in env
            assert "SEARCH_INTENT_ROUTER_MODEL_ARTIFACT" not in env

    def test_no_ssm_read_is_granted_for_the_router(self) -> None:
        template = _create_stack(intent_router_enabled=True)
        for policy in template.find_resources("AWS::IAM::Policy").values():
            for statement in policy["Properties"]["PolicyDocument"]["Statement"]:
                if "ssm:GetParameter" in str(statement.get("Action")):
                    assert "intent-router" not in json.dumps(statement.get("Resource"))

    def test_the_api_may_invoke_only_the_live_alias(self) -> None:
        """Not the unqualified function, which would bypass the warm provisioned target."""
        template = _create_stack(intent_router_enabled=True)
        granted = [
            resource
            for policy in template.find_resources("AWS::IAM::Policy").values()
            for statement in policy["Properties"]["PolicyDocument"]["Statement"]
            if "lambda:InvokeFunction" in str(statement.get("Action"))
            for resource in _as_list(statement.get("Resource"))
            if isinstance(resource, str) and "search-intent-router" in resource
        ]
        assert granted, "no lambda:InvokeFunction grant for the router"
        for resource in granted:
            assert resource.endswith(":live"), (
                f"router invoke grant is not alias-qualified: {resource!r} — an "
                "unqualified grant lets $LATEST be invoked cold"
            )

    def test_the_stack_never_references_the_router_stack(self) -> None:
        """The grant is built from the NAME pattern precisely to avoid this edge.

        A cross-stack reference would make the search API's deploy wait on a
        50-minute GGUF build, and would couple an always-on service to an optional
        one.
        """
        template = _create_stack(intent_router_enabled=True)
        rendered = json.dumps(template.to_json())
        assert "IntentRouterStack" not in rendered


class TestTheRuntimeIntentRouterGrants:
    """Search's runtime-model IAM.

    A read of ``models-runtime`` for the deployment-wide router descriptor, and invoke on
    exactly the deterministic future
    ``{prefix}-{env}-model-search-intent-router:live`` ARN — never the ``model-*``
    namespace the Models Service holds.
    """

    @pytest.fixture(scope="class")
    def statements(self, template: Template) -> list[dict]:
        return [
            statement
            for policy in template.find_resources("AWS::IAM::Policy").values()
            for statement in policy["Properties"]["PolicyDocument"]["Statement"]
        ]

    def _sid(self, statements: list[dict], sid: str) -> dict:
        matches = [s for s in statements if s.get("Sid") == sid]
        assert len(matches) == 1, matches
        return matches[0]

    def test_the_runtime_table_is_read_only(self, statements: list[dict]) -> None:
        read = self._sid(statements, "ReadModelsRuntimeTable")
        assert sorted(_as_list(read["Action"])) == ["dynamodb:GetItem", "dynamodb:Query"]
        table = f"arn:aws:dynamodb:{_REGION}:{_ACCOUNT}:table/{_PREFIX}-{_ENV}-models-runtime"
        assert sorted(_as_list(read["Resource"])) == [table, f"{table}/index/*"]
        decrypt = self._sid(statements, "DecryptModelsRuntimeTable")
        assert decrypt["Condition"]["StringEquals"]["kms:ViaService"] == (
            f"dynamodb.{_REGION}.amazonaws.com"
        )

    def test_only_the_router_binding_may_be_invoked(self, statements: list[dict]) -> None:
        invoke = self._sid(statements, "InvokeRuntimeIntentRouter")
        assert _as_list(invoke["Resource"]) == [
            f"arn:aws:lambda:{_REGION}:{_ACCOUNT}:function:"
            f"{_PREFIX}-{_ENV}-model-search-intent-router:live"
        ]
        reaching = [
            r
            for s in statements
            if "lambda:InvokeFunction" in str(s.get("Action"))
            for r in _as_list(s.get("Resource"))
            if f"{_PREFIX}-{_ENV}-model-" in str(r)
        ]
        assert reaching == _as_list(invoke["Resource"]), reaching


class TestTheChannelRankCaptureFlagReachesTheApi:
    """An operator diagnostic, gated the same way and reported the same way.

    It is not a router setting even though it arrived with the router: it records the
    fusion INPUT, which is equally useful for tuning static profile weights. What matters
    here is that it defaults off and travels independently of the router flag — a
    deployment consulting the router must not silently start disclosing retrieval depth,
    and one capturing ranks must not thereby start routing.
    """

    @staticmethod
    def _api_env(template: Template) -> dict:
        functions = template.find_resources("AWS::Lambda::Function")
        matches = [
            props
            for props in functions.values()
            if (props.get("Properties", {}).get("FunctionName") or "").endswith("search-api")
        ]
        assert len(matches) == 1
        return matches[0]["Properties"]["Environment"]["Variables"]

    def test_it_is_the_literal_string_true_when_enabled(self) -> None:
        env = self._api_env(_create_stack(capture_channel_ranks=True))
        assert env["SEARCH_PLAN_CHANNEL_RANKS"] == "true"

    def test_it_is_false_by_default(self) -> None:
        env = self._api_env(_create_stack())
        assert env["SEARCH_PLAN_CHANNEL_RANKS"] == "false"

    def test_the_two_flags_are_independent(self) -> None:
        """Each of the four combinations renders exactly as configured.

        Coupling them would mean an operator who wanted a scored eval had to put the
        router on the live query path to get the data to evaluate it with — the ordering
        the whole phase plan exists to avoid.
        """
        for router, capture in [(True, False), (False, True), (True, True), (False, False)]:
            env = self._api_env(
                _create_stack(intent_router_enabled=router, capture_channel_ranks=capture)
            )
            assert env["SEARCH_INTENT_ROUTER_ENABLED"] == ("true" if router else "false")
            assert env["SEARCH_PLAN_CHANNEL_RANKS"] == ("true" if capture else "false")


class TestTheRouterBudgetReachesTheApi:
    """A real deployment proved this had to be tunable rather than a constant.

    The gateway's budget was justified by a generation time measured on a dev laptop; on
    the arm64 Lambda it is 3-4x that, so the deployed default abandoned every router call
    and the feature was inert while looking configured. The env var is how an operator
    responds to their own hardware without a code change.
    """

    @staticmethod
    def _api_env(template: Template) -> dict:
        functions = template.find_resources("AWS::Lambda::Function")
        matches = [
            props
            for props in functions.values()
            if (props.get("Properties", {}).get("FunctionName") or "").endswith("search-api")
        ]
        assert len(matches) == 1
        return matches[0]["Properties"]["Environment"]["Variables"]

    def test_the_default_budget_clears_the_measured_generation_time(self) -> None:
        """8000 ms against a measured 3.4-6.5 s. A default below the measured maximum
        would make `consult_on_query` a no-op, which is the bug this replaced."""
        env = self._api_env(_create_stack())
        assert env["SEARCH_INTENT_ROUTER_BUDGET_MS"] == "8000"

    def test_an_override_reaches_the_function_as_a_string(self) -> None:
        """Lambda environment values are strings; an int would fail synth."""
        env = self._api_env(_create_stack(intent_router_budget_ms=9000))
        assert env["SEARCH_INTENT_ROUTER_BUDGET_MS"] == "9000"

    def test_it_is_published_even_when_the_router_is_not_consulted(self) -> None:
        """So raising the budget and enabling consultation are independent steps, and
        neither has to be discovered while debugging the other."""
        env = self._api_env(
            _create_stack(intent_router_enabled=False, intent_router_budget_ms=8000)
        )
        assert env["SEARCH_INTENT_ROUTER_ENABLED"] == "false"
        assert env["SEARCH_INTENT_ROUTER_BUDGET_MS"] == "8000"


def _arn(value) -> str:
    """An ARN as a string, with the stack partition token rendered as ``aws``."""
    if isinstance(value, str):
        return value
    sep, parts = value["Fn::Join"]
    return sep.join(
        "aws" if p == {"Ref": "AWS::Partition"} else p if isinstance(p, str) else json.dumps(p)
        for p in parts
    )


class TestBedrockKnowledgeBasePlane:
    """The per-tenant Bedrock managed KB provider (feat/search-marengo-kb).

    CDK owns the SHARED half: one service role every tenant's KB assumes, the
    provisioning worker, its queue and rule. The per-tenant KB itself is a runtime
    resource and is asserted in the worker's tests, not here.
    """

    def _role(self, template: Template) -> dict:
        roles = template.find_resources("AWS::IAM::Role")
        matching = [r for rid, r in roles.items() if "SearchKbServiceRole" in rid]
        assert len(matching) == 1, "expected exactly one KB service role"
        return matching[0]["Properties"]

    def test_the_kb_service_role_is_assumable_only_by_bedrock_in_this_account(
        self, template: Template
    ) -> None:
        """A KB created in another account cannot borrow the role."""
        statement = self._role(template)["AssumeRolePolicyDocument"]["Statement"][0]
        assert statement["Principal"] == {"Service": "bedrock.amazonaws.com"}
        assert statement["Condition"]["StringEquals"] == {"aws:SourceAccount": _ACCOUNT}
        assert _arn(statement["Condition"]["ArnLike"]["aws:SourceArn"]) == (
            f"arn:aws:bedrock:{_REGION}:{_ACCOUNT}:knowledge-base/*"
        )

    def test_the_kb_service_role_can_invoke_marengo_sync_and_async(
        self, template: Template
    ) -> None:
        """A native multimodal KB embeds queries synchronously and ingests asynchronously."""
        policies = json.dumps(template.find_resources("AWS::IAM::Policy"))
        assert "bedrock:InvokeModel" in policies
        assert "bedrock:StartAsyncInvoke" in policies
        assert "twelvelabs.marengo-embed-3-0-v1:0" in policies

    @staticmethod
    def _marengo_model_arns(template: Template) -> set[str]:
        statements = [
            s
            for p in template.find_resources("AWS::IAM::Policy").values()
            for s in p["Properties"]["PolicyDocument"]["Statement"]
            if s.get("Sid") == "InvokeMarengoForEmbeddings"
        ]
        assert len(statements) == 1
        return {_arn(r) for r in statements[0]["Resource"] if "foundation-model" in _arn(r)}

    def test_marengo_is_granted_in_every_us_destination_region(self, template: Template) -> None:
        """us. from us-east-1 routes to us-east-1, us-east-2 and us-west-2."""
        assert self._marengo_model_arns(template) == {
            f"arn:aws:bedrock:{r}::foundation-model/twelvelabs.marengo-embed-3-0-v1:0"
            for r in ("us-east-1", "us-east-2", "us-west-2")
        }

    def test_marengo_is_granted_in_every_eu_destination_region(self) -> None:
        """eu. from eu-west-1 routes to six EU Regions."""
        assert self._marengo_model_arns(_create_stack(region="eu-west-1")) == {
            f"arn:aws:bedrock:{r}::foundation-model/twelvelabs.marengo-embed-3-0-v1:0"
            for r in (
                "eu-central-1",
                "eu-north-1",
                "eu-south-1",
                "eu-south-2",
                "eu-west-1",
                "eu-west-3",
            )
        }

    def test_the_role_arn_is_published_to_ssm(self, template: Template) -> None:
        params = template.find_resources("AWS::SSM::Parameter")
        names = {p["Properties"]["Name"] for p in params.values()}
        assert f"/{_PREFIX}/{_ENV}/search/kb-service-role-arn" in names

    def test_the_provisioner_can_pass_the_role_only_to_bedrock(self, template: Template) -> None:
        """Without the service condition the worker could hand the role to anything."""
        policies = template.find_resources("AWS::IAM::Policy")
        pass_role = [
            s
            for p in policies.values()
            for s in p["Properties"]["PolicyDocument"]["Statement"]
            if s.get("Action") == "iam:PassRole" or "iam:PassRole" in (s.get("Action") or [])
        ]
        assert pass_role, "no iam:PassRole statement"
        assert all(
            s["Condition"]["StringEquals"]["iam:PassedToService"] == "bedrock.amazonaws.com"
            for s in pass_role
        )

    def test_the_provisioner_consumes_the_three_provider_events(self, template: Template) -> None:
        """The rule keyed on the mirrored detail-types, from Search's own source."""
        rules = template.find_resources("AWS::Events::Rule")
        matching = [
            r["Properties"]["EventPattern"]
            for r in rules.values()
            if "SearchProviderRequested" in json.dumps(r)
        ]
        assert len(matching) == 1
        pattern = matching[0]
        assert pattern["source"] == ["media-lake.search"]
        assert set(pattern["detail-type"]) == {
            "SearchProviderRequested",
            "SearchProviderDeletionRequested",
            "SearchProviderSyncRequested",
        }

    def test_the_provisioner_queue_processes_one_message_at_a_time(
        self, template: Template
    ) -> None:
        """Two CreateKnowledgeBase calls for one tenant in one batch would mint two KBs."""
        mappings = template.find_resources("AWS::Lambda::EventSourceMapping")
        provisioner = [
            m["Properties"]
            for m in mappings.values()
            if "SearchKbProvisionerFn" in json.dumps(m["Properties"]["FunctionName"])
        ]
        assert len(provisioner) == 1
        assert provisioner[0]["BatchSize"] == 1

    def test_the_api_can_only_retrieve_from_knowledge_bases(self, template: Template) -> None:
        """The query path reads; it never creates or deletes a tenant's KB."""
        policies = template.find_resources("AWS::IAM::Policy")
        query = [
            s
            for p in policies.values()
            for s in p["Properties"]["PolicyDocument"]["Statement"]
            if s.get("Sid") == "QueryTenantKnowledgeBases"
        ]
        assert len(query) == 1
        assert "bedrock:Retrieve" in query[0]["Action"]
        assert "bedrock:CreateKnowledgeBase" not in query[0]["Action"]
        assert "bedrock:DeleteKnowledgeBase" not in query[0]["Action"]

    def test_a_deleted_tenant_tears_down_its_provider(self, template: Template) -> None:
        """The tenants domain's cascade-erasure event reaches the same worker queue."""
        rules = template.find_resources("AWS::Events::Rule")
        matching = [
            r["Properties"]["EventPattern"]
            for r in rules.values()
            if r["Properties"]["EventPattern"].get("source") == ["media-lake.tenants"]
            and "SearchProviders" in json.dumps(r["Properties"]["Targets"])
        ]
        assert len(matching) == 1
        assert matching[0]["detail-type"] == ["TenantDeletionRequested"]


class TestTheKbWorkerMayPollItself:
    """The worker polls an ingestion job by re-sending itself a delayed SQS message.

    Lambda's recursive-loop detection dropped that message after ~16 hops
    (RecursiveInvocationsDropped), silently stopping the poll chain on any job longer than
    ~8 minutes and leaving the provider IN_PROGRESS after Bedrock had finished.
    """

    def test_recursive_loop_is_allowed_on_the_kb_provisioner(self, template: Template) -> None:
        fns = template.find_resources("AWS::Lambda::Function")
        kb = [
            p
            for p in fns.values()
            if "search-kb-provisioner" in str(p["Properties"].get("FunctionName"))
        ]
        assert len(kb) == 1
        assert kb[0]["Properties"].get("RecursiveLoop") == "Allow"


class TestEveryAlarmNotifies:
    """An alarm without an action changes state and tells no one."""

    def test_every_alarm_has_an_alarm_action(self, template):
        alarms = template.find_resources("AWS::CloudWatch::Alarm")
        assert alarms
        for logical_id, alarm in alarms.items():
            assert alarm["Properties"].get("AlarmActions"), logical_id


# ---------------------------------------------------------------------------
# Saved matches (collection rules): table, registrar, re-registrar
# ---------------------------------------------------------------------------


def _function(template: Template, fragment: str) -> dict:
    fns = template.find_resources("AWS::Lambda::Function")
    matching = [r for rid, r in fns.items() if fragment in rid]
    assert len(matching) == 1, f"expected one {fragment}, found {len(matching)}"
    return matching[0]


def _policy_statements(template: Template, fragment: str) -> list[dict]:
    out: list[dict] = []
    for rid, policy in template.find_resources("AWS::IAM::Policy").items():
        if fragment in rid:
            out.extend(policy["Properties"]["PolicyDocument"]["Statement"])
    return out


def _actions(statements: list[dict]) -> set[str]:
    found: set[str] = set()
    for statement in statements:
        actions = statement.get("Action", [])
        found.update([actions] if isinstance(actions, str) else actions)
    return found


class TestSavedMatchesTable:
    def _props(self, template: Template) -> dict:
        return _table_by_construct(template, "SearchSavedMatchesTable")["Properties"]

    def test_it_is_tenant_partitioned_with_no_gsis(self, template: Template) -> None:
        props = self._props(template)
        assert [k["AttributeName"] for k in props["KeySchema"]] == ["PK", "SK"]
        assert not props.get("GlobalSecondaryIndexes")

    def test_it_has_no_ttl_so_a_saved_match_never_expires(self, template: Template) -> None:
        assert "TimeToLiveSpecification" not in self._props(template)

    def test_its_stream_carries_both_images(self, template: Template) -> None:
        assert self._props(template)["StreamSpecification"]["StreamViewType"] == (
            "NEW_AND_OLD_IMAGES"
        )

    def test_the_name_is_the_constant(self, template: Template) -> None:
        name = self._props(template)["TableName"]
        assert "search-saved-matches" in json.dumps(name)


class TestTheSavedMatchWorkers:
    def test_the_registrar_reads_the_table_stream_and_only_saved_match_rows(
        self, template: Template
    ) -> None:
        mappings = template.find_resources("AWS::Lambda::EventSourceMapping")
        streams = [
            m["Properties"]
            for m in mappings.values()
            if "FunctionName" in m["Properties"]
            and "RegisterSavedMatchFn" in json.dumps(m["Properties"]["FunctionName"])
        ]
        assert len(streams) == 1
        props = streams[0]
        assert props["StartingPosition"] == "TRIM_HORIZON"
        assert props["FunctionResponseTypes"] == ["ReportBatchItemFailures"]
        assert "DestinationConfig" in props
        assert "SAVEDMATCH#" in json.dumps(props["FilterCriteria"])

    def test_the_reregistrar_consumes_content_index_reconciled_through_a_queue(
        self, template: Template
    ) -> None:
        rules = template.find_resources("AWS::Events::Rule")
        matching = [
            r["Properties"]
            for rid, r in rules.items()
            if "SavedMatchContentIndexReconciledRule" in rid
        ]
        assert len(matching) == 1
        pattern = matching[0]["EventPattern"]
        assert pattern["detail-type"] == ["ContentIndexReconciled"]
        assert pattern["source"] == ["media-lake.indexes"]
        mappings = template.find_resources("AWS::Lambda::EventSourceMapping")
        assert any(
            "ReregisterSavedMatchesFn" in json.dumps(m["Properties"].get("FunctionName"))
            and "EventSourceArn" in m["Properties"]
            for m in mappings.values()
        )

    def test_each_worker_has_its_own_function_and_runs_in_the_vpc(self, template: Template) -> None:
        a = _function(template, "RegisterSavedMatchFn")
        b = _function(template, "ReregisterSavedMatchesFn")
        assert a is not b
        for fn in (a, b):
            assert fn["Properties"].get("VpcConfig")

    def test_each_worker_has_a_role_of_its_own_not_the_query_paths(
        self, template: Template
    ) -> None:
        api_role = _function(template, "SearchApiFn")["Properties"]["Role"]
        a = _function(template, "RegisterSavedMatchFn")["Properties"]["Role"]
        b = _function(template, "ReregisterSavedMatchesFn")["Properties"]["Role"]
        assert len({json.dumps(r, sort_keys=True) for r in (api_role, a, b)}) == 3

    def test_the_reregistrar_reads_the_table_and_may_only_mark_a_row_failed(
        self, template: Template
    ) -> None:
        actions = _actions(_policy_statements(template, "ReregisterSavedMatchesFn"))
        assert {"dynamodb:Query", "dynamodb:GetItem", "dynamodb:UpdateItem"} <= actions
        assert not {
            a for a in actions if a.startswith("dynamodb:") and a.endswith(("Item", "Write*"))
        } - {
            "dynamodb:GetItem",
            "dynamodb:BatchGetItem",
            "dynamodb:UpdateItem",
        }

    def test_the_registrar_may_only_mark_a_row_failed_beyond_the_stream(
        self, template: Template
    ) -> None:
        actions = _actions(_policy_statements(template, "RegisterSavedMatchFn"))
        assert "dynamodb:UpdateItem" in actions
        assert not {"dynamodb:PutItem", "dynamodb:DeleteItem"} & actions

    def test_both_workers_may_announce_a_failed_saved_match(self, template: Template) -> None:
        for fragment in ("RegisterSavedMatchFn", "ReregisterSavedMatchesFn"):
            assert "events:PutEvents" in _actions(_policy_statements(template, fragment))

    def test_the_api_may_only_get_put_update_and_delete_saved_match_rows(
        self, template: Template
    ) -> None:
        statements = [
            s
            for s in _policy_statements(template, "")
            if "dynamodb:PutItem" in json.dumps(s.get("Action"))
            and "SearchSavedMatchesTable" in json.dumps(s.get("Resource"))
        ]
        assert statements, "the API has no grant on the saved-match table"
        actions = _actions(statements)
        assert actions == {
            "dynamodb:GetItem",
            "dynamodb:PutItem",
            "dynamodb:UpdateItem",
            "dynamodb:DeleteItem",
        }

    def test_the_api_carries_the_table_name_and_the_limit_setting(self, template: Template) -> None:
        env = _function(template, "SearchApiFn")["Properties"]["Environment"]["Variables"]
        assert "SEARCH_SAVED_MATCHES_TABLE_NAME" in env
        assert env["SEARCH_SAVED_MATCH_TENANT_LIMIT"] == "500"

    def test_both_workers_carry_the_table_name_and_the_opensearch_endpoint(
        self, template: Template
    ) -> None:
        for fragment in ("RegisterSavedMatchFn", "ReregisterSavedMatchesFn"):
            env = _function(template, fragment)["Properties"]["Environment"]["Variables"]
            assert "SEARCH_SAVED_MATCHES_TABLE_NAME" in env and "OPENSEARCH_ENDPOINT" in env

    def test_the_api_gets_no_opensearch_grant_for_the_percolator(self, template: Template) -> None:
        text = json.dumps(_policy_statements(template, "SearchApiFn"))
        assert "saved-matches" not in text


# ---------------------------------------------------------------------------
# Saved matches: the match worker (document events -> hits and misses)
# ---------------------------------------------------------------------------


def _evaluator_rule(template: Template) -> dict:
    rules = [
        r["Properties"]
        for rid, r in template.find_resources("AWS::Events::Rule").items()
        if "EvaluateSavedMatchesSubscription" in rid
    ]
    assert len(rules) == 1, "the evaluator is fed by exactly one rule"
    return rules[0]


def _evaluator_mapping(template: Template) -> dict:
    mappings = [
        m["Properties"]
        for m in template.find_resources("AWS::Lambda::EventSourceMapping").values()
        if "EvaluateSavedMatchesFn" in json.dumps(m["Properties"].get("FunctionName"))
        and "EventSourceArn" in m["Properties"]
    ]
    assert len(mappings) == 1
    return mappings[0]


class TestTheMatchWorker:
    def test_it_consumes_document_events_from_assets_and_entities(self, template: Template) -> None:
        pattern = _evaluator_rule(template)["EventPattern"]
        assert sorted(pattern["detail-type"]) == ["DocumentDeleted", "DocumentIndexed"]
        assert sorted(pattern["source"]) == ["media-lake.assets", "media-lake.entities"]

    def test_it_reads_a_queue_with_partial_batch_failures_and_a_bounded_concurrency(
        self, template: Template
    ) -> None:
        mapping = _evaluator_mapping(template)
        assert mapping["FunctionResponseTypes"] == ["ReportBatchItemFailures"]
        assert mapping["ScalingConfig"]["MaximumConcurrency"] == (
            SearchService.SAVED_MATCH_EVALUATOR_MAX_CONCURRENCY
        )

    def test_its_queue_has_a_dead_letter_queue_and_a_backlog_alarm(
        self, template: Template
    ) -> None:
        queues = template.find_resources("AWS::SQS::Queue")
        evaluator = [
            q["Properties"]
            for qid, q in queues.items()
            if "EvaluateSavedMatchesSubscription" in qid and "RedrivePolicy" in q["Properties"]
        ]
        assert len(evaluator) == 1
        alarms = template.find_resources("AWS::CloudWatch::Alarm")
        assert any(
            "backlog-age" in json.dumps(a["Properties"].get("AlarmName", ""))
            for a in alarms.values()
        )

    def test_it_has_a_function_and_a_role_of_its_own_in_the_vpc(self, template: Template) -> None:
        fn = _function(template, "EvaluateSavedMatchesFn")
        assert fn["Properties"].get("VpcConfig")
        roles = {
            json.dumps(_function(template, f)["Properties"]["Role"], sort_keys=True)
            for f in (
                "EvaluateSavedMatchesFn",
                "BackfillSavedMatchFn",
                "RegisterSavedMatchFn",
                "ReregisterSavedMatchesFn",
                "SearchApiFn",
            )
        }
        assert len(roles) == 5

    def test_it_can_publish_and_names_both_tables(self, template: Template) -> None:
        env = _function(template, "EvaluateSavedMatchesFn")["Properties"]["Environment"][
            "Variables"
        ]
        assert env["EVENT_BUS_NAME"]
        assert {
            "SEARCH_SAVED_MATCHES_TABLE_NAME",
            "SEARCH_SAVED_MATCH_STATE_TABLE_NAME",
            "OPENSEARCH_ENDPOINT",
        } <= set(env)

    def test_it_may_read_saved_matches_but_not_write_them(self, template: Template) -> None:
        text = json.dumps(_policy_statements(template, "EvaluateSavedMatchesFn"))
        actions = _actions(_policy_statements(template, "EvaluateSavedMatchesFn"))
        assert "dynamodb:GetItem" in actions
        assert "SearchSavedMatchesTable" in text
        for statement in _policy_statements(template, "EvaluateSavedMatchesFn"):
            if "SearchSavedMatchesTable" in json.dumps(statement.get("Resource")):
                assert _actions([statement]) <= {"dynamodb:GetItem"}

    def test_it_may_publish_the_hits_and_misses_it_emits(self, template: Template) -> None:
        # Regression (dev20 check 04): the role had no events:PutEvents, so every SavedMatchHit
        # failed to publish and the evaluation was retried until the message was dead-lettered.
        statements = [
            s
            for s in _policy_statements(template, "EvaluateSavedMatchesFn")
            if "events:PutEvents" in _actions([s])
        ]
        assert statements, "the evaluator cannot publish SavedMatchHit"
        assert "event-bus" in json.dumps([s.get("Resource") for s in statements])

    def test_it_may_get_put_and_delete_state_rows_only(self, template: Template) -> None:
        for statement in _policy_statements(template, "EvaluateSavedMatchesFn"):
            if "SearchSavedMatchStateTable" in json.dumps(statement.get("Resource")):
                assert _actions([statement]) == {
                    "dynamodb:GetItem",
                    "dynamodb:PutItem",
                    "dynamodb:DeleteItem",
                }
                return
        raise AssertionError("no grant on the state table")

    def test_the_state_table_is_tenant_partitioned_without_a_stream_or_gsis(
        self, template: Template
    ) -> None:
        props = _table_by_construct(template, "SearchSavedMatchStateTable")["Properties"]
        assert [k["AttributeName"] for k in props["KeySchema"]] == ["PK", "SK"]
        assert not props.get("GlobalSecondaryIndexes")
        assert "StreamSpecification" not in props
        assert "search-saved-match-state" in json.dumps(props["TableName"])

    def test_it_alarms_on_lag_and_on_failed_records_with_the_workers_metrics(
        self, template: Template
    ) -> None:
        alarms = {
            a["Properties"]["MetricName"]: a["Properties"]
            for a in template.find_resources("AWS::CloudWatch::Alarm").values()
            if a["Properties"].get("MetricName", "").startswith("SavedMatch")
        }
        lag = alarms["SavedMatchLagSeconds"]
        assert (lag["Namespace"], lag["ExtendedStatistic"]) == ("MediaLake", "p99")
        assert lag["Threshold"] == SearchService.SAVED_MATCH_LAG_ALARM_SECONDS
        assert {"Name": "service", "Value": "evaluate-saved-matches"} in lag["Dimensions"]
        failed = alarms["SavedMatchEventFailed"]
        assert failed["Statistic"] == "Sum" and failed["Threshold"] == 1
        for alarm in (lag, failed):
            assert alarm["AlarmActions"]
            assert alarm["TreatMissingData"] == "notBreaching"

    def test_the_metric_names_are_the_ones_the_worker_emits(self) -> None:
        import re
        from pathlib import Path

        source = (
            Path(__file__).resolve().parents[3]
            / "backend/src/search/workers/saved_match/handler.py"
        ).read_text()
        emitted = set(re.findall(r'"(SavedMatch[A-Za-z]+)"', source))
        assert {
            "SavedMatchEvaluations",
            "SavedMatchHits",
            "SavedMatchMisses",
            "SavedMatchLagSeconds",
            "SavedMatchEventFailed",
        } <= emitted

    def test_the_evaluators_function_name_is_its_metric_service_dimension(self) -> None:
        assert SearchService.SAVED_MATCH_EVALUATOR_NAME == "evaluate-saved-matches"


class TestTheBackfillWorker:
    """The job is a table row and a chain of queue messages; the worker only reads content."""

    def _queue(self, template: Template) -> dict:
        queues = [
            r
            for rid, r in template.find_resources("AWS::SQS::Queue").items()
            if "BackfillSavedMatch" in rid and "Dlq" not in rid and "DLQ" not in rid
        ]
        main = [q for q in queues if "RedrivePolicy" in q["Properties"]]
        assert len(main) == 1
        return main[0]["Properties"]

    def test_a_queue_with_a_dead_letter_queue_drives_the_worker_one_message_at_a_time(
        self, template: Template
    ) -> None:
        props = self._queue(template)
        assert props["RedrivePolicy"]["maxReceiveCount"] == 5
        # Above the function's five-minute timeout, so a running slice is not delivered twice.
        assert props["VisibilityTimeout"] > 300
        mappings = [
            m["Properties"]
            for m in template.find_resources("AWS::Lambda::EventSourceMapping").values()
            if "BackfillSavedMatchFn" in json.dumps(m["Properties"].get("FunctionName"))
        ]
        assert len(mappings) == 1
        assert mappings[0]["BatchSize"] == 1
        assert mappings[0]["FunctionResponseTypes"] == ["ReportBatchItemFailures"]

    def test_it_is_its_own_function_in_the_vpc_with_its_own_role(self, template: Template) -> None:
        fn = _function(template, "BackfillSavedMatchFn")
        assert fn["Properties"].get("VpcConfig")
        role = json.dumps(fn["Properties"]["Role"], sort_keys=True)
        for other in (
            "EvaluateSavedMatchesFn",
            "RegisterSavedMatchFn",
            "ReregisterSavedMatchesFn",
            "SearchApiFn",
        ):
            assert role != json.dumps(
                _function(template, other)["Properties"]["Role"], sort_keys=True
            )

    def test_it_reads_and_updates_rows_but_never_creates_or_deletes_them(
        self, template: Template
    ) -> None:
        statements = [
            s
            for s in _policy_statements(template, "BackfillSavedMatchFn")
            if "SearchSavedMatchesTable" in json.dumps(s.get("Resource"))
        ]
        actions = _actions(statements)
        assert {"dynamodb:GetItem", "dynamodb:UpdateItem"} <= actions
        assert not {"dynamodb:PutItem", "dynamodb:DeleteItem", "dynamodb:Query"} & actions

    def test_it_can_publish_events_and_send_the_next_message(self, template: Template) -> None:
        actions = _actions(_policy_statements(template, "BackfillSavedMatchFn"))
        assert "events:PutEvents" in actions and "sqs:SendMessage" in actions

    def test_the_api_can_send_to_the_queue_and_both_know_its_url(self, template: Template) -> None:
        senders = [
            s
            for s in _policy_statements(template, "")
            if "sqs:SendMessage" in json.dumps(s.get("Action"))
            and "BackfillSavedMatch" in json.dumps(s.get("Resource"))
        ]
        # One statement per sender: the worker's policy and the API's.
        assert len(senders) >= 2
        for fragment in ("SearchApiFn", "BackfillSavedMatchFn"):
            env = _function(template, fragment)["Properties"]["Environment"]["Variables"]
            assert "SEARCH_SAVED_MATCH_BACKFILL_QUEUE_URL" in env

    def test_it_records_hits_in_the_match_state_with_writes_only(self, template: Template) -> None:
        env = _function(template, "BackfillSavedMatchFn")["Properties"]["Environment"]["Variables"]
        assert "SEARCH_SAVED_MATCH_STATE_TABLE_NAME" in env
        statements = [
            s
            for s in _policy_statements(template, "BackfillSavedMatchFn")
            if "SearchSavedMatchStateTable" in json.dumps(s.get("Resource"))
        ]
        assert _actions(statements) == {"dynamodb:UpdateItem", "dynamodb:PutItem"}

    def test_it_carries_the_table_name_and_the_opensearch_endpoint(
        self, template: Template
    ) -> None:
        env = _function(template, "BackfillSavedMatchFn")["Properties"]["Environment"]["Variables"]
        assert "SEARCH_SAVED_MATCHES_TABLE_NAME" in env and "OPENSEARCH_ENDPOINT" in env


def test_the_backfill_attempts_match_the_worker_and_the_queue() -> None:
    import re
    from pathlib import Path

    from constants import SearchService

    source = (
        Path(__file__).resolve().parents[3]
        / "backend/src/search/workers/backfill_saved_match/handler.py"
    ).read_text()
    attempts = int(re.search(r"^MAX_ATTEMPTS = (\d+)", source, re.MULTILINE).group(1))
    assert attempts == SearchService.SAVED_MATCH_BACKFILL_MAX_ATTEMPTS


class TestTheErasureWorker:
    """``TenantDeletionRequested`` → queue (DLQ, alarms) → delete rows and index → acknowledge."""

    NAME = "erase-saved-matches"

    def test_the_rule_matches_only_tenant_deletion_requested(self, template: Template) -> None:
        rules = [
            r["Properties"]
            for r in template.find_resources("AWS::Events::Rule").values()
            if "TenantDeletionRequested" in json.dumps(r["Properties"].get("EventPattern", {}))
            # The provider-deprovision rule is the other consumer of the event.
            and "EraseSavedMatches" in json.dumps(r["Properties"]["Targets"])
        ]
        assert len(rules) == 1
        assert rules[0]["EventPattern"]["source"] == ["media-lake.tenants"]
        assert rules[0]["EventPattern"]["detail-type"] == ["TenantDeletionRequested"]
        (target,) = rules[0]["Targets"]
        assert "Queue" in json.dumps(target["Arn"])

    def test_the_queue_has_a_dead_letter_queue_and_room_to_resume(self, template: Template) -> None:
        queues = {
            r["Properties"]["QueueName"]: r["Properties"]
            for r in template.find_resources("AWS::SQS::Queue").values()
            if "QueueName" in r["Properties"]
        }
        main = f"{_PREFIX}-{_ENV}-{self.NAME}"
        assert main in queues and f"{main}-dlq" in queues
        assert queues[main]["RedrivePolicy"]["maxReceiveCount"] >= 10
        # Above the function's timeout, so a running erasure is not delivered twice.
        assert (
            queues[main]["VisibilityTimeout"]
            > _function(template, "EraseSavedMatchesFn")["Properties"]["Timeout"]
        )

    def test_it_takes_one_tenant_per_invocation_and_reports_partial_failures(
        self, template: Template
    ) -> None:
        mappings = [
            m["Properties"]
            for m in template.find_resources("AWS::Lambda::EventSourceMapping").values()
            if "EraseSavedMatchesFn" in json.dumps(m["Properties"].get("FunctionName"))
        ]
        assert len(mappings) == 1
        assert mappings[0]["BatchSize"] == 1
        assert mappings[0]["FunctionResponseTypes"] == ["ReportBatchItemFailures"]

    def test_the_dead_letter_queue_is_alarmed(self, template: Template) -> None:
        alarms = {
            r["Properties"]["AlarmName"]
            for r in template.find_resources("AWS::CloudWatch::Alarm").values()
            if "AlarmName" in r["Properties"]
        }
        assert f"{_PREFIX}-{_ENV}-{self.NAME}-dlq-depth" in alarms

    def test_it_is_its_own_function_in_the_vpc_with_its_own_role(self, template: Template) -> None:
        fn = _function(template, "EraseSavedMatchesFn")
        assert fn["Properties"].get("VpcConfig")
        role = json.dumps(fn["Properties"]["Role"], sort_keys=True)
        for other in (
            "EvaluateSavedMatchesFn",
            "RegisterSavedMatchFn",
            "ReregisterSavedMatchesFn",
            "BackfillSavedMatchFn",
            "SearchApiFn",
        ):
            assert role != json.dumps(
                _function(template, other)["Properties"]["Role"], sort_keys=True
            )

    def test_it_knows_both_tables_and_the_domain(self, template: Template) -> None:
        env = _function(template, "EraseSavedMatchesFn")["Properties"]["Environment"]["Variables"]
        assert "SEARCH_SAVED_MATCHES_TABLE_NAME" in env
        assert "SEARCH_SAVED_MATCH_STATE_TABLE_NAME" in env
        assert "SEARCH_CONFIG_TABLE_NAME" in env
        assert "OPENSEARCH_ENDPOINT" in env and env["EVENT_BUS_NAME"]

    @pytest.mark.parametrize(
        "table", ["SearchSavedMatchesTable", "SearchSavedMatchStateTable", "SearchConfigTable"]
    )
    def test_it_queries_and_deletes_each_table_and_never_writes_or_reads_by_scan(
        self, template: Template, table: str
    ) -> None:
        statements = [
            s
            for s in _policy_statements(template, "EraseSavedMatchesFn")
            if table in json.dumps(s.get("Resource"))
        ]
        assert _actions(statements) == {
            "dynamodb:Query",
            "dynamodb:BatchWriteItem",
            "dynamodb:DeleteItem",
        }
        for statement in statements:
            # No index: both tables are read by their own key.
            assert "/index/" not in json.dumps(statement["Resource"])

    def test_it_can_publish_the_acknowledgement(self, template: Template) -> None:
        assert "events:PutEvents" in _actions(_policy_statements(template, "EraseSavedMatchesFn"))

    def test_no_other_saved_match_worker_can_delete_match_state(self, template: Template) -> None:
        for fragment in (
            "RegisterSavedMatchFn",
            "ReregisterSavedMatchesFn",
            "BackfillSavedMatchFn",
            "SearchApiFn",
        ):
            statements = [
                s
                for s in _policy_statements(template, fragment)
                if "SearchSavedMatchStateTable" in json.dumps(s.get("Resource"))
            ]
            assert "dynamodb:BatchWriteItem" not in _actions(statements), fragment

    def test_the_names_match_the_worker(self) -> None:
        from pathlib import Path

        assert SearchService.SAVED_MATCH_ERASURE_NAME == self.NAME
        source = (
            Path(__file__).resolve().parents[3]
            / "backend/src/search/workers/tenant_erasure/handler.py"
        ).read_text()
        assert 'SAVED_MATCHES_TABLE_ENV = "SEARCH_SAVED_MATCHES_TABLE_NAME"' in source
        assert 'MATCH_STATE_TABLE_ENV = "SEARCH_SAVED_MATCH_STATE_TABLE_NAME"' in source
        assert 'SEARCH_CONFIG_TABLE_ENV = "SEARCH_CONFIG_TABLE_NAME"' in source
