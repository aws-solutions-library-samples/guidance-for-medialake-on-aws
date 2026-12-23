"""The internal service registry's capability ceilings, read from their source.

``ApiStack._seed_service_registry`` is the ONLY writer of ``SERVICE#{id}`` /
SK=IDENTITY items, and the authorizer's IAM strategy grants a signed service caller
exactly that item's ``allowedActions`` — an unregistered service resolves to ``[]``
and is denied. So this dict is a security boundary, and it is one that fails
QUIETLY in both directions:

* a capability MISSING from a ceiling turns every cross-service call into a 403
  that the calling gateway is written to swallow (both the Schema and Templates
  gateways degrade to a named "unknown" rather than raising) — the surface loses a
  column and nothing logs an error;
* a capability ADDED too broadly is invisible until it is abused.

There is no ``test_api_stack.py``: synthesising ApiStack drags in the whole edge
(WAF, authorizer layer, Cognito wiring) for a dict literal. This module reads the
literal out of the source with ``ast`` instead, which is the same technique story
1.6 used to pin "no Neptune import reaches this module". It asserts the ceilings
whose absence has already cost this repo a deployed silent failure, not every
entry — a registry-wide snapshot would just be a second copy of the dict.

"""

import ast
from pathlib import Path

import pytest

_API_STACK = Path(__file__).resolve().parents[2] / "stacks" / "api_stack.py"


def _registry() -> dict[str, list[str]]:
    """The ``registry`` dict literal inside ``_seed_service_registry``.

    Parsed rather than imported: importing the stack module is cheap, but reaching
    the dict requires *constructing* the stack, which is the cost this file exists
    to avoid. ``ast.literal_eval`` also means a dict built with anything other than
    literals fails loudly here instead of being silently half-read.
    """
    tree = ast.parse(_API_STACK.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if not isinstance(node, ast.FunctionDef) or node.name != "_seed_service_registry":
            continue
        for statement in ast.walk(node):
            if (
                isinstance(statement, ast.Assign)
                and len(statement.targets) == 1
                and isinstance(statement.targets[0], ast.Name)
                and statement.targets[0].id == "registry"
            ):
                return ast.literal_eval(statement.value)
    pytest.fail("no `registry = {...}` literal found in _seed_service_registry")


class TestTheEntityServiceCeiling:
    """entity-service signs calls to Schema, Templates (3.8) and Models (6.1)."""

    def test_it_can_read_schemas_and_templates_and_invoke_a_model(self) -> None:
        """All three, because the views API makes all three calls from one identity.

        ``templates:read`` covers ``POST /templates/update-availability`` (the overview's Source
        column) and ``GET /templates/resources/*/releases/*/body`` (the diff). Drop it
        and the deployment still looks correct: env var set, IAM grant present,
        answers ``unknown`` forever.

        ``models:invoke`` is the wizard's AI path. It has the same
        looks-correct-but-dead failure mode and one degree worse: the gateway reports
        ``model-unavailable`` and returns the deterministic fallback, so every generation
        succeeds with a 201 and NO generation ever uses the model.
        """
        assert set(_registry()["entity-service"]) == {
            "schemas:read",
            "templates:read",
            "models:invoke",
            # The metadata write's execution-mode check reaches the public
            # ``GET /pipelines/node-runs/{id}/verification`` (pipelines:read).
            "pipelines:read",
            # The agent run a gateway write names, verified before the write is
            # stamped origin agent (``GET /agents/invocations/{id}/verification``).
            "agents:verify_run",
            # The read plane's snapshot of the asset at the source end of an
            # asset-sourced relationship (``GET /assets/{id}/link-snapshot``).
            "assets:read",
            # Naming the person who made a link on a relationship row (``GET /users``).
            "users:list",
        }

    def test_it_cannot_write_or_author_anything(self) -> None:
        """Reads, plus exactly one non-mutating ACTION. No authoring verbs.

        Re-adopting a template is an IMPORT, and it is initiated with the operator's
        own JWT from the browser precisely so this service identity never needs
        ``templates:import`` or the entity-views write verbs. If a later story is
        tempted to add one here, that is the signal it has re-invented the
        fabricated-service-actor anti-pattern the hydration rework removed.

        ``models:invoke`` is the ONE allowed exception to the reads-only shape, and it is
        allowlisted BY NAME rather than by relaxing the rule to "no ``:write``": it creates
        no durable resource in the models domain (no prompt, no model, no catalog entry) —
        it sends messages and reads an answer. A capability like ``prompts:create`` or
        ``models:register`` would be a real write and must fail this test.
        """
        # ``agents:verify_run`` is a read in all but name: it answers whether a run is
        # live and who launched it, and changes nothing.
        # ``users:list`` is the directory read that names who made a link; it lists and
        # changes nothing.
        non_read_allowlist = {"models:invoke", "agents:verify_run", "users:list"}
        for capability in _registry()["entity-service"]:
            if capability in non_read_allowlist:
                continue
            assert capability.endswith(":read"), capability


class TestTheRegistryShape:
    """Cheap invariants that hold for every entry, so a new one cannot skip them."""

    def test_every_ceiling_is_a_non_empty_list_of_scoped_capabilities(self) -> None:
        """``[]`` is what an UNREGISTERED service resolves to — a registered service
        with no capabilities is a row that exists only to be denied, which is a
        mistake rather than a policy.

        One exception, on purpose: ``release-flags-reader``. Nearly every role of the
        deployment is bound to it, and the one route it calls (the release flag read)
        asks for no capability, so its ceiling is empty and must stay so. Its row exists
        so the authorizer finds a record instead of warning on every read."""
        registry = _registry()
        assert registry["release-flags-reader"] == []
        for service_id, capabilities in registry.items():
            if service_id == "release-flags-reader":
                continue
            assert capabilities, service_id
            for capability in capabilities:
                assert ":" in capability, f"{service_id}: {capability}"
                assert capability != "*:*", service_id


class TestConnectorWorkerCeiling:
    """The connector can resolve one credential reference without browsing integrations."""

    def test_it_has_only_the_narrow_integration_resolve_capability(self) -> None:
        capabilities = set(_registry()["connector-worker"])
        integration_capabilities = {
            capability for capability in capabilities if capability.startswith("integrations")
        }

        assert integration_capabilities == {"integrations.credentials:resolve"}
        assert "integrations:read" not in capabilities
        assert "integrations:list" not in capabilities

    def test_a_copying_connector_reports_source_facts_without_delete(self) -> None:
        """A connector that copies a file from another system reports it through the
        narrow route and never holds the asset's delete or update."""
        capabilities = set(_registry()["connector-worker"])
        assert "assets.source-facts:write" in capabilities
        assert "assets:delete" not in capabilities

    def test_a_worker_that_runs_its_own_sync_reports_it(self) -> None:
        """The worker engine: the connector's worker reports its sync's progress,
        failures and end, and never starts or cancels a sync itself."""
        capabilities = set(_registry()["connector-worker"])
        assert "connectors.sync:write" in capabilities
        assert "connectors:sync" not in capabilities
        assert "connectors:update" not in capabilities

    def test_a_live_source_worker_can_write_its_media_timeline(self) -> None:
        """TAMS 1.0.0 observe: register (assets:create), look up (assets:read),
        resolve its integration, and PUT /assets/{id}/media-timeline."""
        capabilities = set(_registry()["connector-worker"])
        assert {
            "assets:create",
            "assets:read",
            "integrations.credentials:resolve",
            "assets.media-timeline:write",
        } <= capabilities
        assert "connectors.sources:read-range" not in capabilities


class TestMediaServiceCeiling:
    """The media Lambda's signed calls: the two that find a store credential."""

    def test_it_holds_only_the_credential_lookups(self) -> None:
        assert _registry()["media-service"] == [
            "connectors:read",
            "integrations.credentials:resolve",
        ]

    def test_the_capabilities_match_what_the_routes_require(self) -> None:
        import importlib.util

        route_file = (
            Path(__file__).resolve().parents[3]
            / "backend/src/auth/custom_authorizer/route_permissions.py"
        )
        spec = importlib.util.spec_from_file_location("_rp_live_source", route_file)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        table = module.ROUTE_PERMISSIONS
        assert table[("GET", "connectors/*")] in _registry()["media-service"]
        assert table[("POST", "integrations/*/resolve")] in _registry()["media-service"]
        assert table[("PUT", "assets/*/media-timeline")] in _registry()["connector-worker"]
        assert table[("PUT", "assets/*/source-renditions")] in _registry()["connector-worker"]
        assert table[("PUT", "assets/*/source-facts")] in _registry()["connector-worker"]
        assert table[("POST", "connectors/*/sync/*/report")] in _registry()["connector-worker"]
        # A live-source node reaches both through their one alternative capability.
        for route in ("assets/*/media-timeline", "assets/*/source-renditions"):
            assert set(module.ROUTE_ALTERNATIVE_PERMISSIONS[("PUT", route)]) <= set(
                _registry()["live-source-node"]
            )


class TestLiveSourceNodeCeiling:
    """The TAMS pipeline nodes acting for a connector (live-source-renditions)."""

    def test_it_holds_exactly_its_set(self) -> None:
        assert set(_registry()["live-source-node"]) == {
            "assets:read",
            "assets:create",
            "assets.live-sources:write",
            "connectors:read",
            # The source's playing rendition for the derived asset's origin rendition
            # (GET /connectors/{id}/sources; read-only, tenant-bound).
            "connectors:list",
            "connectors.source-scope:write",
            "integrations.credentials:resolve",
        }

    def test_no_human_capability_rides_on_it(self) -> None:
        capabilities = set(_registry()["live-source-node"])
        assert "assets:update" not in capabilities
        assert "assets.source-renditions:write" not in capabilities
        assert "assets.source-facts:write" not in capabilities
        assert "connectors.sync:write" not in capabilities
        assert not any(c.startswith("integrations:") for c in capabilities)


class TestConnectorsServiceCeiling:
    """The connectors API's signed calls: by-location asset reads, the tenant's satellites
    from the config API (main's satellite directory), the integration resolve (metadata
    only) and the connection test a declared integration check runs. None of them
    returns a secret, so the connectors API needs no secret grant."""

    def test_it_holds_the_lookups_the_connection_test_and_its_endpoints_only(self) -> None:
        assert _registry()["connectors-service"] == [
            "assets:read",
            "config:read",
            "integrations.credentials:resolve",
            "integrations:test",
            "webhooks.connectors:create",
            "webhooks.connectors:update",
            "webhooks.connectors:delete",
        ]

    def test_the_capabilities_match_what_the_routes_require(self) -> None:
        import importlib.util

        route_file = (
            Path(__file__).resolve().parents[3]
            / "backend/src/auth/custom_authorizer/route_permissions.py"
        )
        spec = importlib.util.spec_from_file_location("_rp_connectors", route_file)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        table = module.ROUTE_PERMISSIONS
        ceiling = _registry()["connectors-service"]
        assert table[("POST", "integrations/*/resolve")] in ceiling
        assert table[("POST", "integrations/*/test")] in ceiling
        # Webhook mode: the connector-endpoint routes on the webhooks API.
        assert table[("POST", "webhooks/connector-endpoints")] in ceiling
        assert table[("PATCH", "webhooks/connector-endpoints/*")] in ceiling
        assert table[("DELETE", "webhooks/connector-endpoints/*")] in ceiling
        # ...and nothing that changes a user-managed endpoint.
        assert table[("PATCH", "webhooks/*")] not in ceiling
        assert table[("POST", "webhooks")] not in ceiling

    def test_the_connectors_api_can_never_read_or_write_a_secret_value(self) -> None:
        """The connection test is asked for over the platform API, so no integration
        secret is ever read here. Webhook mode (spec live-source-tams-webhooks) adds
        exactly the grants that create, delete and lock down a connector's key secret;
        reading or writing a secret's value stays absent from the whole stack (the
        resource-scoped check is ``test_connector_service_stack_iam``)."""
        import re

        stack = (
            Path(__file__).resolve().parents[2] / "stacks" / "connector_service_stack.py"
        ).read_text(encoding="utf-8")
        actions = set(re.findall(r'"(secretsmanager:[A-Za-z*]+)"', stack))
        assert actions == {
            "secretsmanager:CreateSecret",
            "secretsmanager:DeleteSecret",
            "secretsmanager:DescribeSecret",
            "secretsmanager:RestoreSecret",
            "secretsmanager:TagResource",
            "secretsmanager:PutResourcePolicy",
            "secretsmanager:GetRandomPassword",
        }


class TestPipelinesApiCeiling:
    """The pipelines API resolves node truth from the Nodes catalog on every save and
    validate (``pipelines/api/routes/_catalog.py``), fail-closed. Its ceiling must
    therefore carry whatever capability the ``GET /nodes/*`` routes demand — read from
    the route table itself, so the two cannot drift apart again. They did once: the
    presets work moved the nodes routes onto ``nodes:*`` and left this ceiling on
    ``pipelines:read``; every pipeline create then failed 503 ``nodes-catalog`` and
    deploy-time hydration timed out (found live on a fresh deploy)."""

    def test_it_can_read_the_nodes_catalog(self) -> None:
        import importlib.util
        from pathlib import Path

        route_file = (
            Path(__file__).resolve().parents[2]
            / "backend/src/auth/custom_authorizer/route_permissions.py"
        )
        spec = importlib.util.spec_from_file_location("route_permissions", route_file)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        table = next(
            v for k, v in vars(module).items() if isinstance(v, dict) and ("GET", "nodes") in v
        )
        required = {table[("GET", "nodes/*")], table[("GET", "nodes/*/versions/*")]}
        assert required <= set(_registry()["pipelines-api"]), (
            f"pipelines-api ceiling lacks {required - set(_registry()['pipelines-api'])}: "
            "catalog_client's GET /nodes lookups would be denied and every pipeline save "
            "would fail closed 503"
        )


class TestNotificationsServiceCeiling:
    """The notification bridges call two read routes as ``NotificationsService``: a
    team's members (comment mentions) and the tenant's administrators (integration
    reconnect notices). The ceiling carries what those routes demand, read from the
    route table itself so the two cannot drift apart."""

    @staticmethod
    def _route_table() -> dict:
        import importlib.util

        route_file = (
            Path(__file__).resolve().parents[2]
            / "backend/src/auth/custom_authorizer/route_permissions.py"
        )
        spec = importlib.util.spec_from_file_location("route_permissions", route_file)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return next(
            v for k, v in vars(module).items() if isinstance(v, dict) and ("GET", "nodes") in v
        )

    def test_it_can_read_team_members_and_tenant_administrators(self) -> None:
        table = self._route_table()
        required = {
            table[("GET", "teams/*/members")],
            table[("GET", "permissions/tenant-admins")],
        }
        assert required <= set(_registry()["notifications-service"])

    def test_it_holds_nothing_else(self) -> None:
        assert sorted(_registry()["notifications-service"]) == [
            "permissions:list",
            "teams.members:list",
        ]

    def test_the_administrators_route_is_not_the_per_set_read(self) -> None:
        """``GET /permissions/tenant-admins`` must resolve to its own entry, not fall
        through to ``permissions/*`` (``permissions:read``, which no service holds)."""
        table = self._route_table()
        assert table[("GET", "permissions/tenant-admins")] == "permissions:list"
        assert table[("GET", "permissions/*")] == "permissions:read"


class TestSelfServiceIdentities:
    """The /me tenant routes moved to the Users Lambda, so their ceiling did too."""

    def test_users_service_may_read_tenant_display_and_nothing_wider(self) -> None:
        ceiling = _registry()["users-service"]
        assert "tenants.display:read" in ceiling
        assert not any(a.startswith("platform.tenants") for a in ceiling), ceiling

    def test_the_me_service_identity_is_retired(self) -> None:
        """Me makes no cross-service calls any more; its identity must not linger."""
        assert "me-service" not in _registry()


class TestTheAgentsServiceCeilings:
    """The teams and agents service routes run through the custom authorizer.

    They were AWS_IAM methods on explicit resources until 2026-11-12; under
    ``/teams/{proxy+}`` and ``/agents/{proxy+}`` the IAM strategy grants each
    caller exactly its ceiling, so these lists are now the gate.
    """

    def test_agents_api_can_call_the_three_teams_service_routes(self) -> None:
        assert _registry()["agents-api"] == [
            "models:read",
            # ``use_prompt``: Run invokes a model, Apply compiles the
            # prompt and records the execution on the chat user's behalf.
            "models:invoke",
            "prompts:read",
            "prompts:execute",
            # keep-existing, admin-check (team-admin authority) and member-ids.
            # The Teams guard refuses this identity on the other teams:read routes.
            "teams:list",
            "teams:read",
            "teams.members:list",
        ]

    def test_the_run_contract_identity_holds_only_run_writes(self) -> None:
        assert _registry()["agents-run-contract"] == ["agents.runs:write"]

    def test_pipeline_node_can_start_an_agent_task(self) -> None:
        assert "agents.tasks:create" in _registry()["pipeline-node"]

    def test_no_other_identity_holds_the_run_or_task_capabilities(self) -> None:
        holders = {
            (sid, cap)
            for sid, caps in _registry().items()
            for cap in caps
            if cap.startswith(("agents.runs:", "agents.tasks:"))
        }
        assert holders == {
            ("agents-run-contract", "agents.runs:write"),
            ("pipeline-node", "agents.tasks:create"),
        }


class TestThePermissionsServiceCeiling:
    """permission-service signs ``GET /schemas/blocks/by-namespace/{ns}`` to verify a metadata
    grant's namespace exists. Without ``schemas:read`` the call 403s and every non-wildcard
    grant is refused (the lookup fails closed)."""

    def test_it_can_read_schemas_and_nothing_else(self) -> None:
        assert _registry()["permission-service"] == ["schemas:read"]


class TestCollectionsServiceCeiling:
    """Collections registers a rule's saved match with Search, reads the principal picker, reads
    the Schema block a type binds and the media type of assets a type's rules check."""

    def test_it_holds_exactly_its_set(self) -> None:
        assert set(_registry()["collections-service"]) == {
            "users:list",
            "teams:list",
            "teams:read",
            "search.saved-matches:write",
            "schemas:read",
            "assets:read",
            "entities:read",
            "tenants.settings:read",
            "pipelines:execute",
        }

    def test_it_reads_tenant_settings_and_not_the_platform_tenant_plane(self) -> None:
        assert not any(a.startswith("platform.tenants") for a in _registry()["collections-service"])

    def test_the_schema_and_asset_reads_require_a_capability_it_holds(self) -> None:
        import importlib.util

        route_file = (
            Path(__file__).resolve().parents[3]
            / "backend/src/auth/custom_authorizer/route_permissions.py"
        )
        spec = importlib.util.spec_from_file_location("_rp_collections_reads", route_file)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        for route in (
            ("GET", "schemas/blocks/by-namespace/*"),
            ("GET", "schemas/blocks/*/versions/*/artifact"),
            ("POST", "assets/resolve"),
            ("POST", "entities/batch-get"),
        ):
            assert module.ROUTE_PERMISSIONS[route] in _registry()["collections-service"], route

    def test_the_saved_match_routes_require_a_capability_it_holds(self) -> None:
        import importlib.util

        route_file = (
            Path(__file__).resolve().parents[3]
            / "backend/src/auth/custom_authorizer/route_permissions.py"
        )
        spec = importlib.util.spec_from_file_location("_rp_saved_matches", route_file)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        for method in ("PUT", "DELETE"):
            assert (
                module.ROUTE_PERMISSIONS[(method, "search/saved-matches/*")]
                in _registry()["collections-service"]
            )

    def test_no_other_service_holds_it(self) -> None:
        for service, capabilities in _registry().items():
            if service != "collections-service":
                assert "search.saved-matches:write" not in capabilities, service

    def test_the_pipeline_run_route_requires_a_capability_it_holds(self) -> None:
        import importlib.util

        route_file = (
            Path(__file__).resolve().parents[3]
            / "backend/src/auth/custom_authorizer/route_permissions.py"
        )
        spec = importlib.util.spec_from_file_location("_rp_pipeline_run", route_file)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        assert (
            module.ROUTE_PERMISSIONS[("POST", "pipelines/*/executions")]
            in _registry()["collections-service"]
        )

    def test_it_may_name_an_actor(self) -> None:
        from constants import ServiceIdentity

        assert "collections-service" in ServiceIdentity.ON_BEHALF_OF_SERVICES


class TestPipelineNodeStateAndMessageCeiling:
    """set-asset-state, add-asset-comment and send-notification act as the service, and the two
    limits they obey are read from the tenant settings. Each capability is held by the pipeline
    node, and by no one else unless named here."""

    _ADDED = (
        "assets:delete",
        "assets.representations:remove",
        "assets.comments:write",
        "notifications:send",
        "tenants.settings:read",
    )

    def test_the_pipeline_node_holds_all_five(self) -> None:
        held = set(_registry()["pipeline-node"])
        for capability in self._ADDED:
            assert capability in held, capability

    def test_the_holders_are_exactly_the_expected_services(self) -> None:
        holders = {
            capability: {service for service, held in _registry().items() if capability in held}
            for capability in self._ADDED
        }
        assert holders == {
            "assets:delete": {"pipeline-node"},
            "assets.representations:remove": {"pipeline-node"},
            "assets.comments:write": {"pipeline-node"},
            "notifications:send": {"pipeline-node"},
            "tenants.settings:read": {"collections-service", "models-api", "pipeline-node"},
        }

    def test_the_routes_the_nodes_call_require_a_capability_it_holds(self) -> None:
        import importlib.util

        route_file = (
            Path(__file__).resolve().parents[3]
            / "backend/src/auth/custom_authorizer/route_permissions.py"
        )
        spec = importlib.util.spec_from_file_location("_rp_pipeline_node_state", route_file)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        for route in (
            ("POST", "assets/bulk/trash"),
            ("POST", "assets/*/restore"),
            ("POST", "assets/*/archive"),
            ("POST", "assets/*/unarchive"),
            ("POST", "assets/*/comments"),
            ("POST", "notifications/send"),
            ("GET", "tenants/*/settings"),
        ):
            assert module.ROUTE_PERMISSIONS[route] in _registry()["pipeline-node"], route


class TestPipelineNodePhase3Ceiling:
    """Phase 3 service nodes: hold, entity state, connector sync and team members.
    Least privilege: the five lines below and nothing from the not-added list."""

    _ADDED = (
        "assets:hold",
        "entities:delete",
        "entities:restore",
        "connectors:sync",
        "teams.members:list",
    )
    _NOT_ADDED = (
        "reviews:decide",
        "reviews:assign",
        "entities:purge",
        "assets:purge",
        "collections:admin",
        "collections.rules:write",
    )

    def test_the_pipeline_node_holds_the_five_lines(self) -> None:
        held = set(_registry()["pipeline-node"])
        for capability in self._ADDED:
            assert capability in held, capability

    def test_the_pipeline_node_holds_nothing_from_the_not_added_list(self) -> None:
        held = set(_registry()["pipeline-node"])
        for capability in self._NOT_ADDED:
            assert capability not in held, capability

    def test_the_routes_the_nodes_call_require_a_capability_it_holds(self) -> None:
        import importlib.util

        route_file = (
            Path(__file__).resolve().parents[3]
            / "backend/src/auth/custom_authorizer/route_permissions.py"
        )
        spec = importlib.util.spec_from_file_location("_rp_pipeline_node_p3", route_file)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        for route in (
            ("POST", "assets/*/holds"),
            ("POST", "entities/bulk/delete"),
            ("DELETE", "entities/*"),
            ("POST", "entities/*/restore"),
            ("POST", "connectors/*/sync"),
            ("POST", "connectors/*/sources/*/sync"),
            ("GET", "teams/*/members"),
        ):
            assert module.ROUTE_PERMISSIONS[route] in _registry()["pipeline-node"], route

    def test_the_models_api_reads_the_tenant_settings(self) -> None:
        assert "tenants.settings:read" in _registry()["models-api"]
