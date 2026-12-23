"""The RESOLUTION half of the semantic stage — `routes/semantic_gate`.

``domain/view_semantics.py`` is exhaustively covered by
``tests/entities/domain/test_view_semantics.py``, but every one of those rows
*injects* a hand-written :class:`ResolutionInputs`. That leaves the impure half —
the code that actually goes and gets those facts — untested, and it is where the
interesting failures live, because **every failure there is silent by design**: a
read that raises yields ``None`` or ``{}`` and the corresponding rules simply
stop firing. Nothing 500s, nothing logs at ERROR, and the API keeps returning
201.

That is not hypothetical. The first version of this module called
``merge_relationship_types(system, tenant)`` — a two-argument call to a
one-argument function. The ``TypeError`` was caught by the module's own
``except Exception``, so **every relationship rule was skipped on every request,
permanently**, and the entire unit suite stayed green because it never went
through this file. These rows exist so that a resolution bug is a red test rather
than a rule that quietly stops existing.

"""

import boto3
import pytest
from domain.view_semantics import FieldSet
from infra.repositories import SYSTEM_TENANT_ID
from moto import mock_aws

ENTITIES_TABLE = "test-entities-table"

_TENANT = "tenant-a"

#: A definition that binds no relationship type, so ``build_resolution_inputs``
#: does no edge-metadata resolution unless a row deliberately asks for it.
_DEFINITION = {
    "schemaVersion": "1",
    "entityTypeId": "person",
    "sections": [{"id": "bio", "component": "field-group"}],
}


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "dev")
    monkeypatch.setenv("ENTITIES_DATA_TABLE_NAME", ENTITIES_TABLE)
    monkeypatch.setenv("ENTITIES_CONTROL_TABLE_NAME", ENTITIES_TABLE)


@pytest.fixture
def repo():
    """A moto-backed entities table plus the repository the gate reads through."""
    with mock_aws():
        ddb = boto3.resource("dynamodb", region_name="us-east-1")
        ddb.create_table(
            TableName=ENTITIES_TABLE,
            KeySchema=[
                {"AttributeName": "PK", "KeyType": "HASH"},
                {"AttributeName": "SK", "KeyType": "RANGE"},
            ],
            AttributeDefinitions=[
                {"AttributeName": "PK", "AttributeType": "S"},
                {"AttributeName": "SK", "AttributeType": "S"},
            ],
            BillingMode="PAY_PER_REQUEST",
        )
        import infra.repositories as _repo_mod

        _repo_mod._dynamodb_resource = None
        yield _repo_mod.EntityRepository()
        _repo_mod._dynamodb_resource = None


@pytest.fixture
def gate(views_modules):
    """The views_api ``routes.semantic_gate`` module — the REFUSAL half.

    What is left in it after the resolvers moved out: ``enforce_semantics``, ``enforce_publish_gate``,
    and the re-exported ``build_resolution_inputs`` route code imports through it.
    """
    return views_modules["semantic_gate"]


@pytest.fixture
def resolution():
    """``infra.semantic_resolution`` — the RESOLUTION half.

    Moved out of the views API so the revalidation worker judges
    against the same facts the gate does; a second resolver would let a view publish
    clean and then be flagged by the drift plane, which is the system disagreeing with
    itself. Imported directly rather than through ``views_modules`` because it is a
    domain-layer module, not one of the Lambda's bare-named route modules.
    """
    import infra.semantic_resolution as module

    return module


def _seed_rel(repo, tenant_id: str, name: str, **kwargs) -> None:
    repo.upsert_relationship_type(
        tenant_id,
        kwargs.pop("schema_id", f"sch-{name}-{tenant_id}"),
        name=name,
        display_name=kwargs.pop("display_name", name),
        origin=("system" if tenant_id == SYSTEM_TENANT_ID else "tenant"),
        **kwargs,
    )


class TestTheRelationshipCatalogIsActuallyResolved:
    """The regression home of the two-argument bug.

    Each row goes through the real repository against moto, so a signature or
    shape change in ``merge_relationship_types`` breaks a test instead of
    disabling a rule.
    """

    def test_it_returns_contracts_for_system_and_tenant_types(self, resolution, repo):
        _seed_rel(repo, SYSTEM_TENANT_ID, "partOf", target_types=["location"])
        _seed_rel(repo, _TENANT, "appearsIn", source_types=["person"], target_types=["story"])

        resolved = resolution._relationship_contracts(_TENANT)

        assert resolved is not None, "a successful read must never look like a failed one"
        contracts, schema_ids, _majors = resolved
        assert set(contracts) == {"partOf", "appearsIn"}
        # The source schema id rides along so edge metadata can be resolved
        # without a second read of the same projection.
        assert schema_ids["appearsIn"] == "sch-appearsIn-tenant-a"
        assert contracts["appearsIn"].source_types == frozenset({"person"})
        assert contracts["appearsIn"].target_types == frozenset({"story"})
        assert contracts["appearsIn"].deprecated is False

    def test_a_read_failure_skips_the_rules_instead_of_failing_them(
        self, resolution, repo, monkeypatch
    ):
        """``None`` is the "unknown" signal the validator skips on. A ``{}`` here
        would mean "no relationship type exists", which fails every bound
        section — the exact false-flag this design refuses."""
        monkeypatch.setattr(
            resolution._entity_repository,
            "list_relationship_types",
            lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError("dynamo down")),
        )
        assert resolution._relationship_contracts(_TENANT) is None

    def test_system_wins_over_a_tenant_type_sharing_its_slug(self, resolution, repo):
        """The same precedence ``GET /entities/relationship-types`` reports, so
        the validator cannot disagree with the catalog the author is reading."""
        _seed_rel(repo, SYSTEM_TENANT_ID, "partOf", target_types=["location"])
        _seed_rel(repo, _TENANT, "partOf", target_types=["shadowed"])

        contracts, _schema_ids, _majors = resolution._relationship_contracts(_TENANT)

        assert contracts["partOf"].target_types == frozenset({"location"})

    def test_a_deprecated_type_is_reported_as_deprecated_not_as_unknown(self, resolution, repo):
        """``merge_relationship_types`` DROPS deprecated types — correct for a
        catalog listing, wrong for a validator, which would then tell the author
        their type "never existed". The fix an author needs differs: a typo gets
        retyped, a deprecation gets migrated."""
        _seed_rel(repo, _TENANT, "oldRel", status="deprecated", target_types=["story"])

        contracts, _schema_ids, _majors = resolution._relationship_contracts(_TENANT)

        assert "oldRel" in contracts, "a deprecated type must not read as nonexistent"
        assert contracts["oldRel"].deprecated is True

    def test_a_tenant_row_deprecated_under_a_live_system_type_is_not_deprecated(
        self, resolution, repo
    ):
        """System won, so from the author's point of view the type is live. This
        is the row that stops the deprecated re-entry from re-shadowing."""
        _seed_rel(repo, SYSTEM_TENANT_ID, "partOf", target_types=["location"])
        _seed_rel(repo, _TENANT, "partOf", status="deprecated", target_types=["shadowed"])

        contracts, _schema_ids, _majors = resolution._relationship_contracts(_TENANT)

        assert contracts["partOf"].deprecated is False
        assert contracts["partOf"].target_types == frozenset({"location"})

    def test_the_system_partition_is_read_once_for_a_system_caller(
        self, resolution, repo, monkeypatch
    ):
        """A platform-scope write must not query its own partition twice."""
        calls: list[str] = []
        original = resolution._entity_repository.list_relationship_types

        def _spy(tenant_id):
            calls.append(tenant_id)
            return original(tenant_id)

        monkeypatch.setattr(resolution._entity_repository, "list_relationship_types", _spy)
        resolution._relationship_contracts(SYSTEM_TENANT_ID)
        assert calls == [SYSTEM_TENANT_ID]


class TestAProjectionMissFallsBackToTheAuthoritativeCatalog:
    """Found on a live deploy: the Templates import engine publishes a relationship-type
    schema and the view that binds it in the SAME run (every resource is created before
    any is activated), seconds ahead of the ``project_schema_types`` projection worker's
    own queue. A definition referencing a relationship type the projection has not caught
    up to yet used to be refused ENTITYVIEW-010 for a type the same job had just
    published. ``infra.entity_type_authority.confirm_relationship_type`` is the fallback;
    these rows prove it is actually wired into ``build_resolution_inputs``, not just
    unit-tested in isolation.
    """

    class _Response:
        def __init__(self, status_code=200, payload=None):
            self.status_code = status_code
            self._payload = payload

        def json(self):
            return self._payload

    @staticmethod
    def _definition(rel_type: str) -> dict:
        return {
            "schemaVersion": "1",
            "entityTypeId": "person",
            "sections": [
                {
                    "id": "r0",
                    "component": "relationship-table",
                    "relationshipProfile": {"relationshipType": rel_type},
                }
            ],
        }

    @staticmethod
    def _stub_catalog_seam(monkeypatch, responses: list):
        """Stub the HTTP seam `confirm_relationship_type` calls directly — distinct from
        the `_schema_validator()` seam `TestEdgeMetadataIsResolvedForBoundRelationshipsOnly`
        stubs, because this fallback never goes through the schema artifact resolver."""
        monkeypatch.setenv("PLATFORM_API_BASE_URL", "https://api.example.test/v1")
        queue = list(responses)
        calls: list[str] = []

        def fake(method, url, *, headers=None, timeout=None, **_kwargs):
            calls.append(url)
            if not queue:
                raise AssertionError(f"unexpected extra call to {url}")
            return queue.pop(0)

        monkeypatch.setattr("infra.sigv4.signed_request", fake)

        # The artifact resolve goes through the shared `schema_client` transport; route it
        # through the same queue so the call order stays observable.
        import shared_utilities.schema_client as schema_client
        from shared_utilities.http_exceptions import HttpNotFoundError

        class _QueuedHttpClient:
            def __init__(self, config):
                self._base = config.base_url

            def get(self, path, *, headers=None, timeout=None):
                url = f"{self._base}{path}"
                calls.append(url)
                if not queue:
                    raise AssertionError(f"unexpected extra call to {url}")
                response = queue.pop(0)
                if response.status_code == 404:
                    raise HttpNotFoundError(message="not found")
                return response

        monkeypatch.setattr(schema_client, "HttpClient", _QueuedHttpClient)
        monkeypatch.setattr(schema_client, "_default_signer", lambda _source: lambda u, t: {})
        from shared_utilities import service_urls

        service_urls.reset_cache()
        return calls

    def test_a_relationship_type_absent_from_the_projection_is_confirmed_live(
        self, gate, repo, monkeypatch
    ):
        # Not seeded in `repo` at all: this is the projection-miss case.
        calls = self._stub_catalog_seam(
            monkeypatch,
            [
                self._Response(
                    payload={
                        "data": {
                            "blockId": "blk-mentions",
                            "activeMajor": 1,
                            "status": "active",
                        }
                    }
                ),
                self._Response(
                    payload={
                        "data": {
                            "relationship": {
                                "sourceTypes": ["person"],
                                "targetTypes": ["topic"],
                                "hierarchy": False,
                            }
                        }
                    }
                ),
                # The fallback feeds `schema_ids`, so `_with_edge_fields` can go on to
                # try the usual cold-path artifact resolve for the SAME block id — a
                # third call this stub answers too, exercising that the fallback's
                # result composes with the existing edge-field path rather than
                # bypassing it.
                self._Response(payload={"compiledSchema": {}}),
            ],
        )

        inputs = gate.build_resolution_inputs(self._definition("mentions"), _TENANT, "person")

        assert inputs.relationship_types is not None
        contract = inputs.relationship_types["mentions"]
        assert contract.source_types == frozenset({"person"})
        assert contract.target_types == frozenset({"topic"})
        assert contract.deprecated is False
        assert len(calls) == 3
        assert calls[0].endswith("/blocks/by-namespace/relationship.mentions/config")
        assert calls[1].endswith("/blocks/blk-mentions/versions/1")
        assert calls[2].endswith("/blocks/blk-mentions/versions/1/artifact")

    def test_a_type_the_projection_already_has_is_never_asked_about(self, gate, repo, monkeypatch):
        """The fallback must be inert on the warm path — it is only for a miss."""
        _seed_rel(repo, _TENANT, "appearsIn", target_types=["story"])

        def boom(*_args, **_kwargs):
            raise AssertionError("must not call the authoritative seam for a projected type")

        monkeypatch.setattr("infra.sigv4.signed_request", boom)

        class _Artifact:
            compiled_schema: dict = {}

        class _Validator:
            def resolve_entity_artifact(self, tenant_id, schema_id, major=1):
                return _Artifact()

            def resolve_relationship_artifact(self, tenant_id, schema_id, major=1):
                return _Artifact()

        import infra.schema_validator_adapter as adapter

        monkeypatch.setattr(adapter, "build_default_validator", lambda: _Validator())

        inputs = gate.build_resolution_inputs(self._definition("appearsIn"), _TENANT, "person")

        assert inputs.relationship_types["appearsIn"].target_types == frozenset({"story"})

    def test_a_genuinely_unknown_relationship_type_is_still_skipped_not_refused(
        self, gate, repo, monkeypatch
    ):
        """A 404 from the authoritative catalog too: still a miss, same as any other
        unresolvable relationship type — the rule skips, it does not refuse."""
        calls = self._stub_catalog_seam(monkeypatch, [self._Response(status_code=404)])

        inputs = gate.build_resolution_inputs(self._definition("ghost"), _TENANT, "person")

        assert "ghost" not in (inputs.relationship_types or {})
        assert len(calls) == 1

    def test_a_draft_relationship_type_is_admitted_with_no_endpoint_constraint(
        self, gate, repo, monkeypatch
    ):
        """The real race, reproduced on a live deploy: the relationship schema's own
        PUBLISH call lands after the view's CREATE has already run (the installer creates every
        resource before activating any), so at save time the type is created but not
        yet a published contract — a draft, not an unknown type. Admitted with empty
        endpoint sets, which `_relationship_findings` reads as "no constraint", rather
        than left missing, which reads as `CODE_RELATIONSHIP_UNKNOWN` and refused the
        page outright."""
        calls = self._stub_catalog_seam(
            monkeypatch,
            [
                self._Response(
                    payload={
                        "data": {
                            "blockId": "blk-mentions",
                            "activeMajor": None,
                            "status": "active",
                        }
                    }
                )
            ],
        )

        inputs = gate.build_resolution_inputs(self._definition("mentions"), _TENANT, "person")

        assert inputs.relationship_types is not None
        contract = inputs.relationship_types["mentions"]
        assert contract.source_types == frozenset()
        assert contract.target_types == frozenset()
        assert contract.deprecated is False
        # Only the one config call — a draft has no published version to read a
        # contract from, so there is no second call to make.
        assert len(calls) == 1

    def test_platform_scope_never_asks_the_authoritative_catalog(self, gate, repo, monkeypatch):
        """Relationship types are imported per tenant; confirming one on behalf of a
        platform-scope definition would be exactly the per-tenant-enforcement mistake
        `relationship_catalog_authoritative` already exists to prevent."""
        from domain.view_definitions import SCOPE_PLATFORM

        def boom(*_args, **_kwargs):
            raise AssertionError("must not call the authoritative seam for a platform scope")

        monkeypatch.setattr("infra.sigv4.signed_request", boom)

        inputs = gate.build_resolution_inputs(
            self._definition("mentions"), SYSTEM_TENANT_ID, "person", scope=SCOPE_PLATFORM
        )

        assert inputs.relationship_catalog_authoritative is False


class TestFieldSetsAreReadOffTheCompiledArtifact:
    """A compiled artifact in, a :class:`FieldSet` or ``None`` out. ``None`` is
    load-bearing: it is what keeps an artifact we cannot read from being reported
    as a type with no fields."""

    def test_names_and_declared_types_are_extracted(self, resolution):
        """The artifact shape is the COMPILER's, not a hand-invented one: ``date``
        lowers to ``{"type": "string", "format": "date"}``, ``geoPoint`` to a JSON
        ``object``, and the declared token rides in
        ``x-medialake-capabilities[name]["fieldType"]``."""
        field_set = resolution._field_set_from_compiled(
            {
                "properties": {
                    "name": {"type": "string"},
                    "bornOn": {"type": "string", "format": "date"},
                    "site": {"type": "object", "properties": {"lat": {}, "lon": {}}},
                },
                "x-medialake-capabilities": {
                    "name": {"fieldType": "string", "filterable": True},
                    "bornOn": {"fieldType": "date", "searchable": True},
                    "site": {"fieldType": "geoPoint", "filterable": False},
                },
            }
        )

        assert field_set is not None
        assert field_set.names == frozenset({"name", "bornOn", "site"})
        assert field_set.types == {"name": "string", "bornOn": "date", "site": "geoPoint"}

    def test_the_capability_token_beats_the_json_carrier_type(self, resolution):
        """The bug this row exists for: reading ``properties[name]["type"]`` sees
        ``object`` for a ``geoPoint`` and ``string`` for a ``date``, so rule 022
        would refuse every map and every timeline the moment a field set resolved.
        ``field_types.GEO_FIELD_TYPES``' own docstring names this validator as a
        consumer and mandates the capabilities channel."""
        field_set = resolution._field_set_from_compiled(
            {
                "properties": {"site": {"type": "object"}, "bornOn": {"type": "string"}},
                "x-medialake-capabilities": {
                    "site": {"fieldType": "geoPoint"},
                    "bornOn": {"fieldType": "date"},
                },
            }
        )
        assert field_set is not None
        assert field_set.types == {"site": "geoPoint", "bornOn": "date"}

    def test_the_json_type_is_the_fallback_when_no_capability_is_declared(self, resolution):
        """A pre-``fieldType`` artifact still yields names; the carrier type never
        satisfies a geo/timeline rule, which is the correct outcome — an artifact
        that cannot state the declared type must not be used to accuse a binding."""
        field_set = resolution._field_set_from_compiled(
            {"properties": {"site": {"type": "object"}}}
        )
        assert field_set is not None
        assert field_set.types == {"site": "object"}

    @pytest.mark.parametrize("compiled", [{}, {"properties": {}}, {"properties": "nonsense"}])
    def test_an_artifact_without_properties_is_unknown_not_empty(self, resolution, compiled):
        """The single most important row in this file: ``None``, never
        ``FieldSet(names=frozenset())``. An empty field set claims the type has no
        fields, which fails every binding on the page."""
        assert resolution._field_set_from_compiled(compiled) is None


class TestFieldSetResolutionFailsSilentAndSaysSo:
    """``_field_sets`` returns a MAP; an absent key means "this type's fields are
    unknown" and every field rule skips. It must never raise into the request."""

    def test_an_unknown_type_resolves_to_no_field_set(self, resolution, repo):
        assert resolution._field_sets(_TENANT, "nope") == {}

    def test_an_ungoverned_type_resolves_to_no_field_set(self, resolution, repo):
        """A type with no bound schema has nothing to check bindings against —
        not an error, just silence."""
        repo.upsert_entity_type(_TENANT, "", slug="freeform", display_name="Freeform")
        # The row IS found — otherwise this row would pass through the
        # unknown-type branch above and prove nothing about ungoverned types.
        assert (resolution._entity_type_row(_TENANT, "freeform") or {}).get(
            "entity_type_id"
        ) == "freeform"
        assert resolution._field_sets(_TENANT, "freeform") == {}

    def test_a_resolver_exception_skips_rather_than_500s(self, resolution, repo, monkeypatch):
        """A draft save must not fail because the Schema Service is having a bad
        minute."""
        repo.upsert_entity_type(_TENANT, "sch-person", slug="person", display_name="Person")

        import infra.schema_validator_adapter as adapter

        monkeypatch.setattr(
            adapter,
            "build_default_validator",
            lambda: (_ for _ in ()).throw(RuntimeError("schema service down")),
        )
        assert resolution._field_sets(_TENANT, "person") == {}

    def test_a_resolved_artifact_produces_a_field_set_for_that_type_only(
        self, resolution, repo, monkeypatch
    ):
        """The positive control: resolution works, and it resolves exactly one
        type — a view binds one type, and resolving the catalog would turn one
        save into N schema calls."""
        repo.upsert_entity_type(_TENANT, "sch-person", slug="person", display_name="Person")

        class _Artifact:
            compiled_schema = {"properties": {"name": {"type": "string"}}}

        class _Validator:
            calls: list[tuple[str, str]] = []

            def resolve_entity_artifact(self, tenant_id, schema_id, major=1):
                self.calls.append((tenant_id, schema_id))
                return _Artifact()

        validator = _Validator()
        import infra.schema_validator_adapter as adapter

        monkeypatch.setattr(adapter, "build_default_validator", lambda: validator)

        field_sets = resolution._field_sets(_TENANT, "person")

        assert set(field_sets) == {"person"}
        assert field_sets["person"].names == frozenset({"name"})
        assert validator.calls == [(_TENANT, "sch-person")]

    def test_an_unresolvable_artifact_yields_no_key(self, resolution, repo, monkeypatch):
        repo.upsert_entity_type(_TENANT, "sch-person", slug="person", display_name="Person")

        class _Validator:
            def resolve_entity_artifact(self, *_a, **_k):
                return None

        import infra.schema_validator_adapter as adapter

        monkeypatch.setattr(adapter, "build_default_validator", lambda: _Validator())
        assert resolution._field_sets(_TENANT, "person") == {}

    def test_a_system_type_is_resolvable_from_a_tenant_request(self, resolution, repo, monkeypatch):
        """Views bind system types (``person`` is one), so the row lookup must
        fall through to the SYSTEM partition — otherwise field rules skip for
        every platform type, which is most of them."""
        repo.upsert_entity_type(
            SYSTEM_TENANT_ID, "sch-person", slug="person", display_name="Person", origin="system"
        )

        class _Validator:
            def resolve_entity_artifact(self, *_a, **_k):
                class _A:
                    compiled_schema = {"properties": {"name": {"type": "string"}}}

                return _A()

        import infra.schema_validator_adapter as adapter

        monkeypatch.setattr(adapter, "build_default_validator", lambda: _Validator())
        assert set(resolution._field_sets(_TENANT, "person")) == {"person"}


class TestEdgeMetadataIsResolvedForBoundRelationshipsOnly:
    """The ``RELTYPE#`` projection does not store a relationship's field list —
    ``SchemaVersionPublished`` carries the endpoint contract and the presentation
    block, not the version's ``fields`` — so edge metadata comes off the
    relationship schema's COMPILED ARTIFACT through the same pointer → memo →
    cold-path ladder the entity field sets use.

    That makes bounded work important: resolve the types the definition binds and
    no others, or one draft save fans out into a schema call per catalog entry.
    """

    @staticmethod
    def _definition(*relationship_types: str) -> dict:
        return {
            "schemaVersion": "1",
            "entityTypeId": "person",
            "sections": [
                {
                    "id": f"r{i}",
                    "component": "relationship-table",
                    "relationshipProfile": {"relationshipType": rel},
                }
                for i, rel in enumerate(relationship_types)
            ],
        }

    @staticmethod
    def _validator(monkeypatch, *, properties: dict | None, calls: list | None = None):
        """A resolver exposing BOTH accessors.

        The resolver is sub-collection-scoped: a relationship schema lives under
        ``/v1/schemas/relationship-types/...`` and asking ``entity-types`` for it
        404s. That mistake fails SILENTLY (unresolvable ⇒ the rule skips), so it was
        found by probing a deployed environment rather than by any test. Recording
        which accessor is called is what stops it recurring.
        """

        class _Artifact:
            compiled_schema = {"properties": properties} if properties is not None else {}

        class _Validator:
            def resolve_entity_artifact(self, tenant_id, schema_id, major=1):
                if calls is not None:
                    calls.append(("entity", schema_id))
                return _Artifact()

            def resolve_relationship_artifact(self, tenant_id, schema_id, major=1):
                if calls is not None:
                    calls.append(("relationship", schema_id))
                return _Artifact()

        import infra.schema_validator_adapter as adapter

        monkeypatch.setattr(adapter, "build_default_validator", lambda: _Validator())

    def test_a_bound_relationship_gets_its_edge_fields(self, gate, repo, monkeypatch):
        _seed_rel(repo, _TENANT, "appearsIn", target_types=["story"])
        calls: list[tuple[str, str]] = []
        self._validator(
            monkeypatch, properties={"role": {"type": "string"}, "year": {}}, calls=calls
        )

        inputs = gate.build_resolution_inputs(self._definition("appearsIn"), _TENANT, "person")

        assert inputs.relationship_types["appearsIn"].edge_fields == frozenset({"role", "year"})
        # Resolved through the RELATIONSHIP sub-collection, not the entity one.
        assert calls == [("relationship", "sch-appearsIn-tenant-a")]

    def test_unbound_relationships_are_not_resolved(self, gate, repo, monkeypatch):
        """The cost control, asserted as a call log rather than described."""
        _seed_rel(repo, _TENANT, "appearsIn", target_types=["story"])
        _seed_rel(repo, _TENANT, "ignored", target_types=["story"])
        calls: list[str] = []
        self._validator(monkeypatch, properties={"role": {}}, calls=calls)

        inputs = gate.build_resolution_inputs(self._definition("appearsIn"), _TENANT, "person")

        assert calls == [("relationship", "sch-appearsIn-tenant-a")]
        assert inputs.relationship_types["ignored"].edge_fields is None

    def test_each_type_resolves_independently(self, gate, repo, monkeypatch):
        """One unresolvable relationship type must not silence the rule for the
        others — which is why the resolve loop catches per id, not once around the
        whole loop."""
        _seed_rel(repo, _TENANT, "good", target_types=["story"])
        _seed_rel(repo, _TENANT, "bad", target_types=["story"])

        class _Validator:
            def resolve_relationship_artifact(self, tenant_id, schema_id, major=1):
                if "bad" in schema_id:
                    raise RuntimeError("schema service down")

                class _A:
                    compiled_schema = {"properties": {"role": {}}}

                return _A()

        import infra.schema_validator_adapter as adapter

        monkeypatch.setattr(adapter, "build_default_validator", lambda: _Validator())

        inputs = gate.build_resolution_inputs(self._definition("good", "bad"), _TENANT, "person")

        assert inputs.relationship_types["good"].edge_fields == frozenset({"role"})
        assert inputs.relationship_types["bad"].edge_fields is None

    def test_an_artifact_without_properties_leaves_edge_fields_unknown(
        self, gate, repo, monkeypatch
    ):
        """Not ``frozenset()``: empty is a positive claim that the relationship
        carries no edge metadata, which would refuse every ``edgeFields`` entry."""
        _seed_rel(repo, _TENANT, "appearsIn", target_types=["story"])
        self._validator(monkeypatch, properties=None)

        inputs = gate.build_resolution_inputs(self._definition("appearsIn"), _TENANT, "person")

        assert inputs.relationship_types["appearsIn"].edge_fields is None

    def test_a_resolver_that_cannot_be_built_skips_the_rule(self, gate, repo, monkeypatch):
        _seed_rel(repo, _TENANT, "appearsIn", target_types=["story"])
        import infra.schema_validator_adapter as adapter

        monkeypatch.setattr(
            adapter,
            "build_default_validator",
            lambda: (_ for _ in ()).throw(RuntimeError("no resolver")),
        )
        inputs = gate.build_resolution_inputs(self._definition("appearsIn"), _TENANT, "person")
        assert inputs.relationship_types["appearsIn"].edge_fields is None

    def test_a_type_with_no_source_schema_id_is_skipped(self, gate, repo, monkeypatch):
        """A hand-seeded projection row has nothing to resolve against."""
        repo.upsert_relationship_type(
            _TENANT, "", name="handmade", display_name="Handmade", target_types=["story"]
        )
        calls: list[str] = []
        self._validator(monkeypatch, properties={"role": {}}, calls=calls)

        inputs = gate.build_resolution_inputs(self._definition("handmade"), _TENANT, "person")

        assert calls == []
        assert inputs.relationship_types["handmade"].edge_fields is None

    def test_the_referenced_id_reader_tolerates_a_malformed_definition(self, resolution):
        """The revalidation worker runs this over stored bodies of any age."""
        assert resolution._referenced_relationship_ids(None) == set()
        assert resolution._referenced_relationship_ids({"sections": "nonsense"}) == set()
        assert resolution._referenced_relationship_ids({"sections": [None, {}, {"a": 1}]}) == set()
        assert resolution._referenced_relationship_ids(
            {"sections": [{"relationshipProfile": {"relationshipType": "x"}}]}
        ) == {"x"}


class TestCatalogCompletenessIsDecidedByScope:
    """Which catalog a definition will be RESOLVED against decides whether the
    one we can READ is a complete statement of what exists.

    A tenant view resolves against the tenant's own catalog — the same rows this
    read returns, so absence is refutable. A platform view resolves against every
    tenant's catalog, none of which the platform partition can see; only ``partOf``
    is system-seeded, so absence there is uninformative.
    """

    def test_a_tenant_scope_write_gets_a_complete_catalog(self, gate, repo):
        inputs = gate.build_resolution_inputs(_DEFINITION, _TENANT, "person", scope="tenant")
        assert inputs.relationship_catalog_authoritative is True

    def test_a_platform_scope_write_does_not(self, gate, repo):
        inputs = gate.build_resolution_inputs(_DEFINITION, _TENANT, "person", scope="platform")
        assert inputs.relationship_catalog_authoritative is False

    def test_the_default_is_the_strict_reading(self, gate, repo):
        assert (
            gate.build_resolution_inputs(
                _DEFINITION, _TENANT, "person"
            ).relationship_catalog_authoritative
            is True
        )

    def test_the_publish_gate_derives_it_from_the_partition(self, gate, repo, monkeypatch):
        """Publish carries no scope string — it resolves a PARTITION, and the
        reserved SYSTEM partition *is* the platform scope."""
        seen: list[bool] = []
        original = gate.build_resolution_inputs

        def _spy(definition, tenant_id, entity_type_id, *, scope="tenant"):
            inputs = original(definition, tenant_id, entity_type_id, scope=scope)
            seen.append(inputs.relationship_catalog_authoritative)
            return inputs

        monkeypatch.setattr(gate, "build_resolution_inputs", _spy)
        definition = {
            "schemaVersion": "1",
            "entityTypeId": "person",
            "sections": [{"id": "bio", "component": "field-group"}],
        }
        gate.enforce_publish_gate(definition, SYSTEM_TENANT_ID, "person")
        gate.enforce_publish_gate(definition, _TENANT, "person")
        assert seen == [False, True]


class TestOneValidatorPerContainer:
    """``build_default_validator()`` returns a validator with an EMPTY artifact
    memo, so building one per call made the schema resolver's warm rung unreachable: every save
    paid 1 + N synchronous Schema calls (entity type, plus one per bound
    relationship type) for artifacts it had already fetched."""

    def test_the_validator_is_built_once_across_many_resolves(
        self, gate, resolution, repo, monkeypatch
    ):
        repo.upsert_entity_type(_TENANT, "sch-person", slug="person", display_name="Person")
        _seed_rel(repo, _TENANT, "appearsIn", target_types=["story"])
        builds: list[int] = []

        class _Validator:
            def resolve_entity_artifact(self, *_a, **_k):
                class _A:
                    compiled_schema = {"properties": {"name": {}}}

                return _A()

            resolve_relationship_artifact = resolve_entity_artifact

        import infra.schema_validator_adapter as adapter

        def _build():
            builds.append(1)
            return _Validator()

        monkeypatch.setattr(adapter, "build_default_validator", _build)
        resolution._validator = None

        definition = {
            "schemaVersion": "1",
            "entityTypeId": "person",
            "sections": [
                {
                    "id": "r",
                    "component": "relationship-table",
                    "relationshipProfile": {"relationshipType": "appearsIn"},
                }
            ],
        }
        # Two resolution passes, each of which needs the entity type AND the
        # relationship schema: four resolves, one validator.
        gate.build_resolution_inputs(definition, _TENANT, "person")
        gate.build_resolution_inputs(definition, _TENANT, "person")

        assert builds == [1]


class TestTheWritePartitionIsWhatGetsResolved:
    """A definition must be judged against the partition it will LIVE in.

    Using the caller's tenant for a platform write judged the body against one
    arbitrary tenant's schemas on save, while the publish gate (which only has the
    partition) judged the same body against SYSTEM — save-clean/publish-refused,
    and the reverse, both reachable from one document.
    """

    @staticmethod
    def _definition(scope: str) -> dict:
        return {
            "schemaVersion": "1",
            "entityTypeId": "person",
            "scope": scope,
            "sections": [{"id": "bio", "component": "field-group"}],
        }

    def test_a_platform_write_resolves_against_the_SYSTEM_partition(
        self, gate, repo, views_modules, monkeypatch
    ):
        seen: list[str] = []
        original = gate.build_resolution_inputs

        def _spy(definition, tenant_id, entity_type_id, *, scope="tenant"):
            seen.append(tenant_id)
            return original(definition, tenant_id, entity_type_id, scope=scope)

        monkeypatch.setattr(gate, "build_resolution_inputs", _spy)
        repo.upsert_entity_type(
            SYSTEM_TENANT_ID, "sch-person", slug="person", display_name="Person", origin="system"
        )
        definition_gate = views_modules["definition_gate"]
        monkeypatch.setattr(definition_gate, "validate_definition", lambda _d: [])
        monkeypatch.setattr(definition_gate, "is_system_installer", lambda _ctx: True)
        monkeypatch.setattr(definition_gate, "_require_known_entity_type", lambda *_a: None)

        definition_gate.validate_and_gate(self._definition("platform"), _TENANT)
        definition_gate.validate_and_gate(self._definition("tenant"), _TENANT)

        assert seen == [SYSTEM_TENANT_ID, _TENANT]


class TestTheDeclaredSeamsStayDeclared:
    """Two inputs are deliberately ``None``. Both are stated in the module doc as
    seams rather than omissions, and a test pins each so a later "fix" that
    invents a list has to argue with a row here first."""

    def test_workflow_ids_stay_unresolved(self, gate, repo):
        inputs = gate.build_resolution_inputs(_DEFINITION, _TENANT, "person")
        assert inputs.known_workflow_ids is None

    def test_edge_metadata_is_unknown_until_a_relationship_is_bound(self, gate, resolution, repo):
        """A definition that binds nothing costs no edge-metadata resolve, and an
        unresolved contract's ``edge_fields`` stays ``None`` — unknown, which the
        rule skips rather than reading as "carries no edge metadata"."""
        _seed_rel(repo, _TENANT, "appearsIn", target_types=["story"])
        inputs = gate.build_resolution_inputs(_DEFINITION, _TENANT, "person")
        assert inputs.relationship_types["appearsIn"].edge_fields is None

    def test_build_resolution_inputs_survives_a_total_resolution_failure(
        self, gate, resolution, repo, monkeypatch
    ):
        """Everything unknown is a legal state: the validator then reports only
        the rules it can actually decide."""
        monkeypatch.setattr(
            resolution._entity_repository,
            "list_relationship_types",
            lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError("down")),
        )
        monkeypatch.setattr(
            resolution._entity_repository,
            "list_entity_types",
            lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError("down")),
        )
        inputs = gate.build_resolution_inputs(_DEFINITION, _TENANT, "person")
        assert inputs.relationship_types is None
        assert inputs.field_sets == {}


class TestTheEnvelopeCarriesEveryFinding:
    """``_raise_if_blocking`` is the join between findings and the wire."""

    def test_warnings_ride_alongside_the_blocking_errors(self, gate):
        from domain.errors import ViewSemanticValidationError
        from domain.view_semantics import (
            SEVERITY_BLOCKING,
            SEVERITY_WARNING,
            ResolutionInputs,
            SemanticFinding,
        )

        findings = [
            SemanticFinding("ENTITYVIEW-012", "sections.0", "inert", "inert", SEVERITY_BLOCKING),
            SemanticFinding(
                "ENTITYVIEW-027", "actions.0", "workflow", "advisory", SEVERITY_WARNING
            ),
        ]
        with pytest.raises(ViewSemanticValidationError) as excinfo:
            gate._raise_if_blocking(findings, {"entityTypeId": "person"}, ResolutionInputs(), "no")

        details = excinfo.value.details
        assert [e["code"] for e in details["errors"]] == ["ENTITYVIEW-012"]
        assert [w["code"] for w in details["warnings"]] == ["ENTITYVIEW-027"]

    def test_warnings_alone_do_not_refuse_the_write(self, gate):
        from domain.view_semantics import SEVERITY_WARNING, ResolutionInputs, SemanticFinding

        findings = [
            SemanticFinding("ENTITYVIEW-027", "actions.0", "workflow", "advisory", SEVERITY_WARNING)
        ]
        gate._raise_if_blocking(findings, {"entityTypeId": "person"}, ResolutionInputs(), "no")

    def test_field_set_resolved_reports_the_type_that_was_actually_resolved(self, gate):
        from domain.errors import ViewSemanticValidationError
        from domain.view_semantics import ResolutionInputs, SemanticFinding

        findings = [SemanticFinding("ENTITYVIEW-012", "sections.0", "inert", "inert")]
        definition = {"entityTypeId": "person"}

        with pytest.raises(ViewSemanticValidationError) as unresolved:
            gate._raise_if_blocking(findings, definition, ResolutionInputs(field_sets={}), "no")
        assert unresolved.value.details["fieldSetResolved"] is False

        with pytest.raises(ViewSemanticValidationError) as resolved:
            gate._raise_if_blocking(
                findings,
                definition,
                ResolutionInputs(field_sets={"person": FieldSet(names=frozenset({"name"}))}),
                "no",
            )
        assert resolved.value.details["fieldSetResolved"] is True


class TestSaveTimeIsNotRefusedForAFreshlyCreatedRelationshipType:
    """End to end at the actual layer that failed live: `enforce_semantics` (the save
    gate `create_view`/`update_draft` call) must not raise ENTITYVIEW-010 for a
    relationship type that exists but has not been published yet, nor for one that is
    published but the projection has not caught up to.
    """

    @staticmethod
    def _definition(rel_type: str) -> dict:
        return {
            "schemaVersion": "1",
            "entityTypeId": "person",
            "sections": [
                {
                    "id": "r0",
                    "component": "relationship-table",
                    "relationshipProfile": {"relationshipType": rel_type},
                }
            ],
        }

    def test_a_save_against_a_relationship_type_still_a_draft_succeeds(
        self, gate, repo, monkeypatch
    ):
        """The real race, reproduced on a live deploy: the Templates import engine
        creates every resource before activating any, so the relationship
        schema's own PUBLISH call lands AFTER the view's save has already run — the
        type is created but not yet a contract, which used to refuse the save with
        ENTITYVIEW-010 for a type the SAME job was about to publish moments later.
        """
        monkeypatch.setenv("PLATFORM_API_BASE_URL", "https://api.example.test/v1")
        responses = [{"data": {"blockId": "blk-mentions", "activeMajor": None, "status": "active"}}]
        calls: list[str] = []

        class _Response:
            def __init__(self, payload):
                self.status_code = 200
                self._payload = payload

            def json(self):
                return self._payload

        def fake(method, url, *, headers=None, timeout=None, **_kwargs):
            calls.append(url)
            return _Response(responses.pop(0))

        monkeypatch.setattr("infra.sigv4.signed_request", fake)

        # Must not raise.
        gate.enforce_semantics(self._definition("mentions"), _TENANT, "person")
        assert len(calls) == 1

    def test_a_save_against_an_unprojected_but_published_relationship_type_succeeds(
        self, gate, repo, monkeypatch
    ):
        monkeypatch.setenv("PLATFORM_API_BASE_URL", "https://api.example.test/v1")
        responses = [
            {"data": {"blockId": "blk-mentions", "activeMajor": 1, "status": "active"}},
            {
                "data": {
                    "relationship": {
                        "sourceTypes": ["person"],
                        "targetTypes": ["topic"],
                        "hierarchy": False,
                    }
                }
            },
            {"compiledSchema": {}},
        ]
        calls: list[str] = []

        class _Response:
            def __init__(self, payload):
                self.status_code = 200
                self._payload = payload

            def json(self):
                return self._payload

        def fake(method, url, *, headers=None, timeout=None, **_kwargs):
            calls.append(url)
            return _Response(responses.pop(0))

        monkeypatch.setattr("infra.sigv4.signed_request", fake)

        # The artifact read goes through the shared `schema_client` transport.
        import shared_utilities.schema_client as schema_client
        from shared_utilities import service_urls

        class _HttpClient:
            def __init__(self, config):
                self._base = config.base_url

            def get(self, path, *, headers=None, timeout=None):
                calls.append(f"{self._base}{path}")
                return _Response(responses.pop(0))

        monkeypatch.setattr(schema_client, "HttpClient", _HttpClient)
        monkeypatch.setattr(schema_client, "_default_signer", lambda _source: lambda u, t: {})
        service_urls.reset_cache()

        # Must not raise. Before the fix this refused ENTITYVIEW-010 for a relationship
        # type the SAME templates-import job had just published, found on a dev account.
        gate.enforce_semantics(self._definition("mentions"), _TENANT, "person")
        assert len(calls) == 3


class TestTheGateStillGetsNoWorkflowSetAndTheReasonIsStructural:
    """The workflow projection was built to be "shared with the publish gate and the
    summary's action evaluation" — and sharing it did not arm ENTITYVIEW-027.

    That rule asks whether a bound id is absent from the set of workflows that EXIST, and
    that set is unknowable: the projection is fed by pipeline lifecycle events with no
    backfill route, so an id it has never seen may exist perfectly well. Handing over the
    ids it happens to hold would flag every workflow created before the worker deployed —
    on a rule whose author can do nothing about it.

    A completeness MARKER was built to bridge this and then removed, because it could only
    ever mean "events have been flowing since the first sweep" while every reader took it
    for "this is the whole set". These rows pin the silence so it stays a decision.
    """

    def test_the_resolver_returns_NONE_however_many_rows_the_projection_holds(
        self, resolution, repo
    ):
        repo.upsert_workflow(_TENANT, {"workflow_id": "wf-1"})
        repo.upsert_workflow(_TENANT, {"workflow_id": "wf-2"})
        inputs = resolution.build_resolution_inputs(_DEFINITION, _TENANT, "person")
        assert inputs.known_workflow_ids is None

    def test_an_EMPTY_projection_is_not_read_as_the_empty_set(self, resolution, repo):
        """The dangerous confusion, pinned. "No rows" and "no workflows" look identical and
        are not: the second would refute every bound id in the tenant."""
        inputs = resolution.build_resolution_inputs(_DEFINITION, _TENANT, "person")
        assert inputs.known_workflow_ids is None

    def test_the_SYSTEM_partition_does_not_ATTEMPT_a_schema_resolve(
        self, resolution, repo, monkeypatch
    ):
        """The platform authorizer rejects ``SYSTEM`` as a tenant id, and it is right to.

        ``SYSTEM`` is a reserved provenance partition that owns the shipped library, not a
        tenant, and the Schema Service's resolve route is tenant-scoped. Found by deploying:
        both platform seeds came back ``field_set_resolved: false`` with the authorizer's
        audit trail saying ``Tenant id 'SYSTEM' is reserved``.

        The call is SKIPPED rather than attempted, which matters for a reason beyond cost:
        a request that always fails is indistinguishable from a Schema Service outage, so
        attempting it makes the resulting ``unchecked`` flag mean two different things.
        """
        calls: list[tuple] = []
        monkeypatch.setattr(
            resolution,
            "_schema_validator",
            lambda: calls.append(("resolver-built",)) or None,
        )
        repo.upsert_entity_type(
            SYSTEM_TENANT_ID, "sch-person", slug="person", display_name="Person", origin="system"
        )

        inputs = resolution.build_resolution_inputs(
            _DEFINITION, SYSTEM_TENANT_ID, "person", scope="platform"
        )

        assert inputs.field_sets == {}
        assert calls == [], "a resolve was attempted for the SYSTEM partition"

    def test_a_TENANT_partition_still_resolves(self, resolution, repo, monkeypatch):
        """The positive control that keeps the skip narrow — the gate's own path is
        untouched, and a resolver IS built for a real tenant."""
        calls: list[str] = []

        class _Validator:
            def resolve_entity_artifact(self, tenant_id, schema_id, *_a, **_k):
                calls.append(tenant_id)
                return None

        monkeypatch.setattr(resolution, "_schema_validator", lambda: _Validator())
        repo.upsert_entity_type(_TENANT, "sch-person", slug="person", display_name="Person")

        resolution.build_resolution_inputs(_DEFINITION, _TENANT, "person")

        assert calls == [_TENANT]

    def test_a_PLATFORM_scope_write_gets_no_workflow_set_either(self, resolution, repo):
        """Silent for a second, independent reason, so removing one does not arm the rule.

        A ``scope: platform`` definition is written in the SYSTEM partition and later
        resolved in N tenants whose workflows its author cannot see, so even a complete
        SYSTEM set would prove nothing about the tenants that read the view.
        """
        inputs = resolution.build_resolution_inputs(
            _DEFINITION, SYSTEM_TENANT_ID, "person", scope="platform"
        )
        assert inputs.known_workflow_ids is None

    def test_it_needs_no_table_read_to_answer(self, resolution, repo, monkeypatch):
        """The silence is decided in code, not observed from data — so no DynamoDB outage,
        empty table or slow query can change the answer, and the gate pays nothing for it.
        """
        called: list[str] = []
        for method in ("workflow_tombstones",):
            monkeypatch.setattr(
                resolution._entity_repository,
                method,
                lambda *_a, _m=method, **_k: called.append(_m),
            )
        inputs = resolution.build_resolution_inputs(_DEFINITION, _TENANT, "person")
        assert inputs.known_workflow_ids is None
        assert called == []

    def test_the_marker_accessors_are_gone_from_the_repository(self, repo):
        """Removed rather than left unused: the next author reaching for "is the projection
        complete" must find nothing that answers it."""
        for removed in (
            "get_workflow_sync_marker",
            "put_workflow_sync_marker",
            "remove_workflow",
            # Removed with the `runWorkflow` capability: the coarse "does this tenant have
            # any workflow" answer is the one the workflow rule rules out, so nothing should offer it.
            "has_any_live_workflow",
        ):
            assert not hasattr(repo, removed), removed
