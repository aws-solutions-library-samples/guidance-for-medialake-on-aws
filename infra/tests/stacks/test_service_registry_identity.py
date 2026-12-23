"""The service-registry entries the identity feature depends on.

A registry entry is not documentation: the IAM auth strategy grants a service ONLY the
``allowedActions`` on its item, so a missing entry is a 403 at runtime and the remedy is
a deploy. The identity **erasure worker** makes exactly two governed writes through other
services' APIs, and without them the erasure records a failure it cannot recover from —
which is the worst place for a missing config line, because the data it was asked to
erase is still there.

These tests assert the entry exists, is scoped to the two redaction capabilities and
nothing broader, and that the capabilities it names are the ones the routes actually
require. That last check is the one that catches a rename: the registry and
``route_permissions.py`` are two files that have to agree, and nothing else makes them.

"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest
from aws_cdk import App, Environment, assertions

from stacks.api_stack import ApiStack, ApiStackProps

ROUTE_PERMISSIONS_PY = (
    Path(__file__).resolve().parents[3]
    / "backend"
    / "src"
    / "auth"
    / "custom_authorizer"
    / "route_permissions.py"
)


def _route_permissions() -> dict[tuple[str, str], str | None]:
    """The authorizer's route table, loaded by path.

    ``infra`` and ``backend/src/auth`` are separate import roots, so the table is loaded
    from its file rather than imported. That is the point of the check: these two files
    have to agree and nothing but a test makes them.
    """
    spec = importlib.util.spec_from_file_location("_route_permissions", ROUTE_PERMISSIONS_PY)
    assert spec and spec.loader, ROUTE_PERMISSIONS_PY
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.ROUTE_PERMISSIONS


def _flatten(value) -> str | None:
    """The literal JSON of a ``Create`` property, or None if it is not one.

    CDK renders the ``AwsSdkCall`` as an ``Fn::Join`` whose parts interleave literal
    JSON fragments with intrinsics (the table name is a ``Ref``). Substituting a
    placeholder for each intrinsic restores parseable JSON without needing to resolve
    anything — the table name is not what these tests are about.
    """
    if isinstance(value, str):
        return value
    if not isinstance(value, dict):
        return None
    join = value.get("Fn::Join")
    if not isinstance(join, list) or len(join) != 2:
        return None
    delimiter, parts = join
    if not isinstance(parts, list):
        return None
    return str(delimiter).join(part if isinstance(part, str) else "<resolved>" for part in parts)


def _registry(template) -> dict[str, list[str]]:
    """Every seeded ``SERVICE#{id}`` item's allowed actions, keyed by service id.

    Read out of the synthesized custom resources rather than by importing the dict, so
    the assertion is about what a deploy would actually write.
    """
    entries: dict[str, list[str]] = {}
    for resource in template.find_resources("Custom::AWS").values():
        create = _flatten(resource["Properties"].get("Create"))
        if not isinstance(create, str):
            continue
        try:
            payload = json.loads(create)
        except (TypeError, ValueError):
            continue
        item = (payload.get("parameters") or {}).get("Item") or {}
        pk = ((item.get("PK") or {}).get("S")) or ""
        if not pk.startswith("SERVICE#"):
            continue
        actions = (item.get("allowed_actions") or item.get("allowedActions") or {}).get("L") or []
        entries[pk.removeprefix("SERVICE#")] = [
            entry.get("S", "") for entry in actions if isinstance(entry, dict)
        ]
    return entries


@pytest.fixture(scope="module")
def registry() -> dict[str, list[str]]:
    stack = ApiStack(
        App(),
        "RegistryApiStack",
        props=ApiStackProps(
            environment="dev",
            resource_prefix="ml2",
            deploy_api=True,
            use_custom_authorizer=True,
        ),
        env=Environment(account="123456789012", region="us-east-1"),
    )
    return _registry(assertions.Template.from_stack(stack))


class TestErasureWorkerRegistration:
    def test_the_erasure_worker_is_registered(self, registry):
        """Without the entry the LANES and REVIEWS erasure steps 403, and the erasure
        records a failure whose only remedy is a deploy."""
        assert "entities-erasure-worker" in registry, sorted(registry)

    def test_it_holds_exactly_the_two_redaction_capabilities(self, registry):
        assert set(registry["entities-erasure-worker"]) == {
            "assets.segments:redact",
            "reviews.identity:redact",
        }

    def test_it_holds_no_general_update_capability(self, registry):
        """``assets:update`` would let this worker rewrite any asset's metadata and
        ``reviews:update`` any review's title — neither of which an erasure does. The
        dedicated redaction capabilities keep the grant and the route agreeing on the
        blast radius."""
        granted = set(registry["entities-erasure-worker"])
        for over_broad in (
            "assets:update",
            "reviews:update",
            "assets:delete",
            "reviews:delete",
            "entities:update",
        ):
            assert over_broad not in granted, over_broad

    def test_the_capabilities_match_what_the_routes_require(self, registry):
        """The registry and route_permissions.py are two files that must agree, and
        nothing else makes them. A rename on either side silently 403s an erasure."""
        route_permissions = _route_permissions()

        assert route_permissions[("POST", "assets/*/segments/redact")] == ("assets.segments:redact")
        assert route_permissions[("POST", "reviews/identity/redact")] == ("reviews.identity:redact")
        assert set(registry["entities-erasure-worker"]) == {
            route_permissions[("POST", "assets/*/segments/redact")],
            route_permissions[("POST", "reviews/identity/redact")],
        }

    def test_the_rollup_worker_is_still_registered_read_only(self, registry):
        """Guards against a copy-paste that widens the neighbouring entry: the rollup
        worker reads segment lanes and writes nothing through an API."""
        assert registry["entities-rollup-worker"] == ["assets:read"]


class TestReviewServiceRegistration:
    """The Review Service's one Entity Service capability.

    A keep-distinct outcome is written by the review rather than by the pipeline, because
    a reviewer can decide a review long after its Step Functions execution timed out —
    and a suppression that travelled only on the typed callback would be silently lost in
    exactly that case.

    The narrowness is the security property. Naming, merging and face attachment travel
    back to the pipeline and are applied under the pipeline's own identity, so a
    compromised Review Service cannot rename people. That is only true while this entry
    holds one capability.
    """

    def test_the_review_service_is_registered(self, registry):
        assert "reviews-service" in registry, sorted(registry)

    def test_it_holds_exactly_the_match_exclusion_writes_and_directory_lists(self, registry):
        # The two list capabilities serve GET /reviews/directory (people/team pickers and
        # name labels for non-admin roles). List only: no users:read / teams:read.
        assert registry["reviews-service"] == [
            "entities.match-exclusions:create",
            "entities.match-exclusions:remove",
            "entities:transition",
            "users:list",
            "teams:list",
        ]

    def test_it_cannot_name_or_attach(self, registry):
        """The capabilities a review outcome deliberately does NOT hold.

        Each of these would let the Review Service change who a person is, rather than
        record a reviewer's decision, and each is applied by the pipeline instead, from
        the typed callback. ``entities:transition`` is held for merges only:
        the merge route admits this service with a reviewId,
        and promote and verify refuse it.
        """
        granted = set(registry["reviews-service"])
        for withheld in (
            "entities:create",
            "entities:update",
            "entities.faces:attach",
            "entities:delete",
            "assets:update",
            "users:read",
            "teams:read",
            "users:update",
        ):
            assert withheld not in granted, withheld

    def test_the_capabilities_match_what_the_routes_require(self, registry):
        route_permissions = _route_permissions()
        assert registry["reviews-service"] == [
            route_permissions[("POST", "entities/match-exclusions")],
            route_permissions[("DELETE", "entities/match-exclusions/*/*")],
            route_permissions[("POST", "entities/*/merge")],
            route_permissions[("GET", "users")],
            route_permissions[("GET", "teams")],
        ]

    def test_reading_exclusions_needs_only_the_read_capability(self, registry):
        """The pipeline consults exclusions on every suggestion pass. It holds the read
        and never the authority to plant or lift one."""
        route_permissions = _route_permissions()
        assert route_permissions[("GET", "entities/match-exclusions")] == (
            "entities.match-exclusions:read"
        )
        node = set(registry["pipeline-node"])
        assert "entities.match-exclusions:read" in node
        assert not node & {"entities.match-exclusions:create", "entities.match-exclusions:remove"}


def _route_permissions_values(table) -> set[str]:
    return {value for value in table.values() if isinstance(value, str)}


class TestThePipelineNodeCanUseTheVectorPlane:
    """`store-embeddings` must hold the capabilities its own HTTP calls require.

    This is a regression test for a failure that no local suite and no deploy could
    surface. The vector index plane replaced the retired
    `/indexes/search-indexes/*` surface, whose reads/writes rode on
    `search:read` / `search:update`. The new routes are gated on
    `platform.indexes:read` / `platform.indexes:write`, and the `pipeline-node`
    service identity was never granted them.

    Every other signal stayed green: synth passed, all 42 stacks deployed, the
    routes seeded, and `GET /indexes/vector-routes` answered a human caller
    correctly. Only the node's own SigV4 call was refused — surfacing three
    Marengo invocations later as

        StoreEmbeddingsError: reading route 'video-audio-segment' failed:
        Access denied [FORBIDDEN]

    after the embedding had already been generated and paid for. Asserting the
    grant against the route table means the omission fails here instead.
    """

    VECTOR_ROUTE_KEYS = (
        ("GET", "indexes/vector-routes"),
        ("GET", "indexes/vector-routes/resolve"),
        ("POST", "indexes/vector-routes/*/vectors"),
        ("DELETE", "indexes/vector-routes/*/vectors"),
    )

    def test_it_holds_every_capability_its_vector_calls_require(self, registry):
        granted = set(registry["pipeline-node"])
        route_permissions = _route_permissions()
        for key in self.VECTOR_ROUTE_KEYS:
            required = route_permissions[key]
            assert required in granted, (
                f"pipeline-node calls {key[0]} /{key[1]} but is not granted "
                f"{required!r}; store-embeddings will fail with a 403 mid-pipeline"
            )

    def test_it_is_granted_read_and_write_but_never_manage(self, registry):
        """A node writes vectors through a route. It never creates, repoints or
        deletes one — that is an operator action, and granting it here would let
        any shipped node silently redirect a tenant's whole corpus."""
        granted = set(registry["pipeline-node"])
        assert "platform.indexes:read" in granted
        assert "platform.indexes:write" in granted
        assert "platform.indexes:manage" not in granted

    def test_the_retired_planes_capabilities_are_not_what_gates_vectors(self):
        """`search:update` must not appear on any vector route.

        If it did, the stale grant would keep the node working and this whole class
        of failure would stay hidden until the next environment.
        """
        route_permissions = _route_permissions()
        for key in self.VECTOR_ROUTE_KEYS:
            assert route_permissions[key].startswith("platform.indexes:"), key


class TestTheSearchServiceCanRunSemanticRetrieval:
    """Search needs every capability its semantic lane's own calls require.

    Three calls, three capabilities, and the failure mode of each missing one is
    different and progressively later:

      POST /models/embed        -> models:invoke
      GET  /models/jobs/{id}    -> models:read
      POST /indexes/vector-routes/{alias}/query -> platform.indexes:read

    The middle one is the trap, and it cost a live cycle. Marengo implements no
    ``InvokeModel``, so embedding a query is submit-then-poll. With ``models:invoke``
    alone the SUBMIT succeeds and a job id comes back — the inference is dispatched
    and billed — and then the poll 403s. The search reports

        channelErrored: could not embed the query with '...': embedding job
        8b4ce997... status returned 403

    which names the symptom precisely and still requires knowing that job status is
    gated on a different capability than invocation. Asserting the grant against the
    route table means the omission fails here instead.
    """

    SEMANTIC_ROUTE_KEYS = (
        ("POST", "models/embed"),
        ("GET", "models/jobs/*"),
        ("POST", "indexes/vector-routes/*/query"),
    )

    def test_it_holds_every_capability_its_semantic_calls_require(self, registry):
        granted = set(registry["search-service"])
        route_permissions = _route_permissions()
        for key in self.SEMANTIC_ROUTE_KEYS:
            required = route_permissions[key]
            assert required in granted, (
                f"search-service calls {key[0]} /{key[1]} but is not granted "
                f"{required!r}; the semantic channel will fail mid-search"
            )

    def test_polling_a_job_needs_a_different_capability_than_starting_one(self):
        """The asymmetry itself, pinned.

        If these two ever collapsed onto one capability this test would be redundant —
        and its failure would be the signal that the grant above can be narrowed.
        """
        route_permissions = _route_permissions()
        assert route_permissions[("POST", "models/embed")] == "models:invoke"
        assert route_permissions[("GET", "models/jobs/*")] == "models:read"

    def test_it_can_read_a_collection_for_the_collection_filter(self, registry):
        """`GET /collections/{id}` on the searching user's behalf (the readability check)."""
        from constants import ServiceIdentity

        assert _route_permissions()[("GET", "collections/*")] in set(registry["search-service"])
        assert "search-service" in ServiceIdentity.ON_BEHALF_OF_SERVICES
        for capability in ("collections:update", "collections:delete", "collections:create"):
            assert capability not in set(registry["search-service"])

    def test_prompt_callers_may_act_for_the_person(self, registry):
        """Models compiles and Pipelines binds a prompt as the person (prompts v3).

        Without the seeded ``allowOnBehalfOf`` the authorizer refuses the call with
        "Service 'models-api' may not act on behalf of a user", so every Prompt Run
        and playground compile fails.
        """
        from constants import ServiceIdentity

        routes = _route_permissions()
        assert "models-api" in ServiceIdentity.ON_BEHALF_OF_SERVICES
        assert routes[("POST", "prompts/*/compile")] in set(registry["models-api"])
        assert "pipelines-api" in ServiceIdentity.ON_BEHALF_OF_SERVICES
        assert routes[("POST", "prompts/*/bindings/validate")] in set(registry["pipelines-api"])

    def test_it_can_assert_a_relayed_tenant_admin_and_nothing_wider(self, registry):
        """`X-On-Behalf-Of-Admin` becomes `collections:admin` only inside this ceiling."""
        granted = set(registry["search-service"])
        assert "collections:admin" in granted
        assert not {c for c in granted if c.startswith("collections:")} - {
            "collections:read",
            "collections:admin",
        }

    def test_it_can_read_vectors_but_never_write_them(self, registry):
        """A query path must not be able to mutate the corpus it reads."""
        granted = set(registry["search-service"])
        assert "platform.indexes:read" in granted
        assert "platform.indexes:write" not in granted
        assert "platform.indexes:manage" not in granted


class TestPipelinesApiCanReadTheNodesCatalog:
    """`pipelines-api` must hold every capability its Nodes-catalog reads require.

    Regression for a deploy-blocking failure that no local suite surfaced. The
    The capability migration flipped GET /nodes/* in ``route_permissions.py``
    from ``pipelines:*`` to ``nodes:read``, but the ``pipelines-api`` service
    identity was left at ``pipelines:read``. The pipelines-api validate-on-save
    path and the deploy worker both read the live catalog over SigV4 as
    ``X-Source-Service: pipelines-api`` (``pipelines/infra/catalog_client.py``), so
    every read 403'd. The client reports that as ``CatalogUnavailableError`` and the
    route surfaces a 503 ``nodes-catalog`` — indistinguishable from catalog
    downtime — which stalled deploy-time pipeline hydration until ``InstantiateCR``
    timed out after 10 minutes and rolled the stack back.

    Every other signal stayed green: synth passed and the routes seeded. Asserting
    the grant against the route table means the omission fails here instead.
    """

    #: The catalog reads the pipelines domain performs (list_nodes / get_node /
    #: validate_node_exists in catalog_client.py — all GET). Latest and pinned-version.
    CATALOG_ROUTE_KEYS = (
        ("GET", "nodes"),
        ("GET", "nodes/*"),
        ("GET", "nodes/*/versions/*"),
    )

    def test_it_holds_every_capability_its_catalog_reads_require(self, registry):
        granted = set(registry["pipelines-api"])
        route_permissions = _route_permissions()
        for key in self.CATALOG_ROUTE_KEYS:
            required = route_permissions[key]
            assert required in granted, (
                f"pipelines-api calls {key[0]} /{key[1]} but is not granted "
                f"{required!r}; pipeline validate/save and deploy-time hydration "
                f"will 403 as a 503 nodes-catalog"
            )

    def test_the_catalog_reads_gate_on_nodes_read_after_the_migration(self):
        """Pins the capability-migration outcome: if these ever moved off ``nodes:read`` the grant
        above could be narrowed, and this test is the signal to do so."""
        route_permissions = _route_permissions()
        for key in self.CATALOG_ROUTE_KEYS:
            assert route_permissions[key] == "nodes:read", key


def _sdk_calls(template, phase: str) -> list[dict]:
    calls = []
    for resource in template.find_resources("Custom::AWS").values():
        raw = _flatten(resource["Properties"].get(phase))
        if isinstance(raw, str):
            try:
                calls.append(json.loads(raw))
            except (TypeError, ValueError):
                continue
    return calls


@pytest.fixture(scope="module")
def api_template():
    stack = ApiStack(
        App(),
        "RetiredRegistryApiStack",
        props=ApiStackProps(
            environment="dev",
            resource_prefix="ml2",
            deploy_api=True,
            use_custom_authorizer=True,
        ),
        env=Environment(account="123456789012", region="us-east-1"),
    )
    return assertions.Template.from_stack(stack)


def _deleted_keys(calls: list[dict]) -> set[str]:
    return {
        ((c.get("parameters") or {}).get("Key") or {}).get("PK", {}).get("S", "")
        for c in calls
        if c.get("action") == "deleteItem"
    }


class TestRetiredIdentities:
    def test_a_retired_identity_row_is_deleted_on_deploy(self, api_template):
        """Its seed resource was deployed without on_delete, so its removal deleted
        nothing; the row has to be deleted by a resource of its own."""
        assert "SERVICE#me-service" in _deleted_keys(_sdk_calls(api_template, "Create"))
        assert "SERVICE#me-service" in _deleted_keys(_sdk_calls(api_template, "Update"))

    def test_a_retired_identity_is_not_seeded(self, api_template):
        assert "me-service" not in _registry(api_template)

    def test_every_seeded_identity_deletes_its_row_when_removed(self, api_template):
        seeded = {f"SERVICE#{sid}" for sid in _registry(api_template)}
        assert seeded and seeded <= _deleted_keys(_sdk_calls(api_template, "Delete"))


def test_a_seed_resource_deletes_only_the_row_it_wrote(api_template):
    """A replaced seed resource (new logical id) must not delete its successor's row."""
    puts = {
        c["parameters"]["Item"]["PK"]["S"]: c["parameters"]["Item"]["seededBy"]["S"]
        for c in _sdk_calls(api_template, "Create")
        if c.get("action") == "putItem"
        and c["parameters"]["Item"]["PK"]["S"].startswith("SERVICE#")
    }
    deletes = [c for c in _sdk_calls(api_template, "Delete") if c.get("action") == "deleteItem"]
    assert puts and len(deletes) == len(puts)
    for call in deletes:
        pk = call["parameters"]["Key"]["PK"]["S"]
        assert call["parameters"]["ConditionExpression"] == "seededBy = :me"
        assert call["parameters"]["ExpressionAttributeValues"][":me"]["S"] == puts[pk]
        assert call["ignoreErrorCodesMatching"] == "ConditionalCheckFailedException"
    assert len(set(puts.values())) == len(puts)  # one stamp per resource
