"""Tests for the destination port.

The classification table is the subject. The table exists because "record a refusal per
resource" is not a specification: the same HTTP status means different things to
different destinations, and the difference has to be a *row* in one table rather
than logic in five methods.
"""

from __future__ import annotations

import pytest

from templates.infra.destinations import (
    DESTINATION_SPECS,
    Actor,
    DestinationClient,
    OutcomeKind,
    carry_identities,
    classify_activate,
    classify_create,
    classify_delete,
    classify_update,
    idempotency_key,
)

PIPELINES = DESTINATION_SPECS["pipelines"]
PROMPTS = DESTINATION_SPECS["prompts"]
AGENTS = DESTINATION_SPECS["agents"]
SCHEMAS = DESTINATION_SPECS["schemas"]


def _ok(pipeline_id="pl-1"):
    return {"data": {"pipelineId": pipeline_id, "status": "draft"}}


class TestCreateClassification:
    def test_a_201_with_an_id_is_created(self):
        outcome = classify_create(201, _ok(), PIPELINES)
        assert outcome.kind == OutcomeKind.CREATED.value
        assert outcome.runtime_resource_id == "pl-1"
        assert outcome.landed is True

    def test_a_200_with_an_id_is_created(self):
        assert classify_create(200, _ok(), PIPELINES).kind == OutcomeKind.CREATED.value

    def test_a_202_with_an_id_is_created(self):
        # The pipelines create route answers 202; reading only 201 as success would
        # classify every real pipeline creation as ambiguous.
        assert classify_create(202, _ok(), PIPELINES).kind == OutcomeKind.CREATED.value

    def test_a_success_with_no_id_is_ambiguous_not_created(self):
        # The most dangerous shape: something probably exists and nothing can
        # address it. Calling it created would record a lineage mapping of None.
        outcome = classify_create(201, {"data": {}}, PIPELINES)
        assert outcome.kind == OutcomeKind.AMBIGUOUS.value
        assert outcome.runtime_resource_id is None

    def test_a_409_with_an_id_is_already_created(self):
        outcome = classify_create(409, _ok("pl-existing"), PIPELINES)
        assert outcome.kind == OutcomeKind.ALREADY_CREATED.value
        assert outcome.runtime_resource_id == "pl-existing"
        assert outcome.landed is True

    def test_a_409_with_no_id_and_no_declared_code_is_ambiguous_not_refused(self):
        # "duplicate, refused" and "idempotent hit, already yours" are both reasonable
        # readings of an undeclared 409. Calling it refused abandons a resource that may
        # exist — the permanent-orphan path.
        outcome = classify_create(409, {"error": {"code": "CONFLICT"}}, PIPELINES)
        assert outcome.kind == OutcomeKind.AMBIGUOUS.value

    def test_every_tenant_unique_destination_declares_its_identity_code(self):
        # Shared installations: a taken identity must be decidable everywhere it can
        # happen, or a hand-made resource reads as a lost create and blocks a retry.
        assert PIPELINES.identity_conflict_codes == frozenset({"PIPE_003"})
        assert PROMPTS.identity_conflict_codes == frozenset({"PROMPTS-005", "PROMPTS-026"})
        # The agents API agent display names are not tenant-unique, so the agents
        # destination has no identity code: a 409 there is never a name collision.
        assert DESTINATION_SPECS["agents"].identity_conflict_codes == frozenset()
        assert classify_create(409, {"error": {"code": "PIPE_003"}}, PIPELINES).kind == (
            OutcomeKind.IDENTITY_TAKEN.value
        )

    def test_a_409_carries_the_destinations_own_message(self):
        """The 409 body is the only thing that says WHICH name collided.

        A re-import of a schema-bearing package reported
        ``TEMPLATE-024 :: schemas reported a conflict without a resource id`` — true,
        and useless. The real answer was in the response body being discarded, three
        lines above a transient branch that reads exactly the same field.

        Uses a destination that declares no collision codes, so this exercises the
        AMBIGUOUS branch specifically; the declared-code branch is below.
        """
        outcome = classify_create(
            409,
            {"error": {"code": "CONFLICT", "message": "Pipeline name 'Sports-Review' exists"}},
            PIPELINES,
        )
        assert outcome.kind == OutcomeKind.AMBIGUOUS.value
        assert "Sports-Review" in outcome.message
        # And it still says the structural fact, so the row does not lose the reason
        # the engine could not simply adopt the existing resource.
        assert "without a resource id" in outcome.message

    def test_a_declared_collision_code_is_name_taken_not_ambiguous(self):
        """A DECLARED code makes a bare 409 decidable.

        Without it the engine must read a bare 409 as AMBIGUOUS, because guessing
        wrong either abandons a resource that exists or creates a duplicate. SCHEMA-043
        is the Schema service's name-collision code and the only 409 its create route
        raises, so it is safe to act on — which is what lets a repeat import proceed
        under a disambiguated machine name instead of dead-ending.
        """
        outcome = classify_create(
            409,
            {
                "error": {
                    "code": "SCHEMA-043",
                    "message": "Schema name 'sportsReviewOutput' already exists for "
                    "scope 'asset' grain 'whole'",
                }
            },
            SCHEMAS,
        )
        assert outcome.kind == OutcomeKind.IDENTITY_TAKEN.value
        assert outcome.code == "SCHEMA-043"
        assert "sportsReviewOutput" in outcome.message
        # Not landed: nothing was created by this call.
        assert outcome.landed is False

    def test_an_undeclared_409_code_on_the_same_destination_stays_ambiguous(self):
        # The declaration is a closed set, not "any 409 from schemas".
        outcome = classify_create(409, {"error": {"code": "SCHEMA-999"}}, SCHEMAS)
        assert outcome.kind == OutcomeKind.AMBIGUOUS.value

    def test_a_409_with_an_id_beats_the_collision_code(self):
        # An id means the destination told us what it already has — an idempotent
        # replay. That reading wins over the collision code, because adopting the
        # existing resource is strictly better than creating a second one.
        outcome = classify_create(
            409, {"error": {"code": "SCHEMA-043"}, "data": {"blockId": "blk-1"}}, SCHEMAS
        )
        assert outcome.kind == OutcomeKind.ALREADY_CREATED.value
        assert outcome.runtime_resource_id == "blk-1"

    def test_a_409_with_a_bare_message_field_is_also_carried(self):
        # Not every destination nests under `error`; the platform envelope has both
        # shapes and `_error_message` already tolerates each.
        outcome = classify_create(409, {"message": "duplicate display name"}, PIPELINES)
        assert "duplicate display name" in outcome.message

    def test_a_409_with_no_message_keeps_the_structural_line(self):
        # No trailing colon, no dangling separator — the message is read by humans.
        outcome = classify_create(409, {"error": {"code": "CONFLICT"}}, PIPELINES)
        assert outcome.message == "pipelines reported a conflict without a resource id"

    def test_a_409_message_is_bounded(self):
        # An unbounded error string is how a 400 KB item budget gets blown in
        # production rather than in test.
        outcome = classify_create(409, {"message": "x" * 5000}, PIPELINES)
        assert len(outcome.message) <= 240

    @pytest.mark.parametrize("status", [408, 425, 429, 500, 502, 503, 504])
    def test_transient_statuses_are_retryable(self, status):
        outcome = classify_create(status, {}, PIPELINES)
        assert outcome.kind == OutcomeKind.TRANSIENT.value
        assert outcome.retryable is True

    def test_a_throttle_is_transient_not_a_refusal(self):
        # 429 recorded as a refusal would make the row unretryable, so a busy
        # destination would permanently fail an import that just needed to wait.
        assert classify_create(429, {}, PIPELINES).retryable is True

    @pytest.mark.parametrize("status", [400, 403, 404, 422])
    def test_client_errors_are_refusals(self, status):
        outcome = classify_create(status, {"error": {"code": "PIPE_009"}}, PIPELINES)
        assert outcome.kind == OutcomeKind.REFUSED.value
        assert outcome.retryable is False

    def test_a_refusal_carries_the_destinations_own_error_code(self):
        outcome = classify_create(
            422, {"error": {"code": "PIPE_011", "message": "unknown output handle"}}, PIPELINES
        )
        assert outcome.code == "PIPE_011"
        assert "unknown output handle" in outcome.message

    def test_no_response_at_all_is_transient(self):
        outcome = classify_create(0, None, PIPELINES, error="connection reset")
        assert outcome.kind == OutcomeKind.TRANSIENT.value
        assert "connection reset" in outcome.message

    def test_the_message_is_bounded(self):
        # Per-resource error detail lands on the job item, which holds up to 100 of
        # them against a 400 KB limit.
        outcome = classify_create(422, {"error": {"message": "x" * 5000}}, PIPELINES)
        assert len(outcome.message) <= 240

    def test_a_flat_envelope_is_read_as_well_as_a_wrapped_one(self):
        assert classify_create(201, {"pipelineId": "pl-2"}, PIPELINES).runtime_resource_id == "pl-2"

    def test_each_destination_reads_its_own_id_field(self):
        assert classify_create(201, {"data": {"promptId": "p-1"}}, PROMPTS).runtime_resource_id == (
            "p-1"
        )
        # A pipelines id field must not satisfy a prompts create.
        assert classify_create(201, {"data": {"pipelineId": "pl-1"}}, PROMPTS).kind == (
            OutcomeKind.AMBIGUOUS.value
        )


class TestDeleteClassification:
    def test_a_204_is_deleted(self):
        outcome = classify_delete(204, {}, PIPELINES)
        assert outcome.kind == OutcomeKind.DELETED.value
        assert outcome.removed is True

    def test_not_found_is_already_deleted_and_counts_as_removed(self):
        # Identical facts must not yield `rolled_back` from one destination and
        # `partial_rolled_back` from another.
        outcome = classify_delete(404, {}, PIPELINES)
        assert outcome.kind == OutcomeKind.ALREADY_DELETED.value
        assert outcome.removed is True

    def test_a_refused_delete_is_not_removed(self):
        outcome = classify_delete(409, {"error": {"message": "in use"}}, PIPELINES)
        assert outcome.kind == OutcomeKind.REFUSED.value
        assert outcome.removed is False

    def test_a_5xx_delete_is_transient(self):
        assert classify_delete(503, {}, PIPELINES).retryable is True


class TestActivateClassification:
    def test_a_200_is_activated(self):
        assert classify_activate(200, {}, PIPELINES).kind == OutcomeKind.ACTIVATED.value

    def test_a_refused_activation_is_refused_not_a_creation_failure(self):
        # The resource exists, it is simply not live. The caller records
        # created_inactive; the job still resolves `completed`.
        outcome = classify_activate(422, {"error": {"message": "scopes insufficient"}}, PIPELINES)
        assert outcome.kind == OutcomeKind.REFUSED.value
        assert "scopes insufficient" in outcome.message


class TestIdempotencyKey:
    def test_it_is_derived_from_the_job_and_the_resource(self):
        assert idempotency_key("job-1", "app") == "job-1:app"

    def test_it_is_stable_across_calls(self):
        # Stable by construction rather than by anything remembering it — which is
        # what makes a retry safe, including an in-execution Map retry.
        assert idempotency_key("job-1", "app") == idempotency_key("job-1", "app")

    def test_different_resources_in_one_job_get_different_keys(self):
        assert idempotency_key("job-1", "a") != idempotency_key("job-1", "b")

    def test_different_jobs_over_one_resource_get_different_keys(self):
        assert idempotency_key("job-1", "a") != idempotency_key("job-2", "a")


class TestActor:
    def test_a_user_actor_is_never_the_system_installer(self):
        # The installer actor is resolvable only inside the hydration entry
        # point. A recovery route must not be able to construct one.
        actor = Actor.for_user("t-1", "u-1", ["pipelines:create"])
        assert actor.system_installer is False

    def test_the_identity_headers_name_the_service_and_the_actor(self):
        headers = Actor.for_user("t-1", "u-1", ["pipelines:create"]).headers()
        # The seeded registry key — `templates-api` resolved to no
        # entry, which ran every destination call with an empty ceiling.
        assert headers["X-Source-Service"] == "templates-service"
        assert headers["X-Tenant-ID"] == "t-1"
        assert headers["X-On-Behalf-Of-User"] == "u-1"
        assert headers["X-On-Behalf-Of-Permissions"] == "pipelines:create"

    def test_permissions_are_comma_joined_in_declaration_order(self):
        headers = Actor.for_user("t-1", "u-1", ["a:read", "b:write"]).headers()
        assert headers["X-On-Behalf-Of-Permissions"] == "a:read,b:write"

    def test_an_actor_without_a_user_omits_the_actor_header(self):
        # A service acting as itself, not on behalf of anyone. Omitted rather than
        # empty: the authorizer treats an empty actor as absent anyway, and an empty
        # header in the signed set is noise that reads like an intent.
        headers = Actor(tenant_id="t-1", user_id="").headers()
        assert "X-On-Behalf-Of-User" not in headers


class TestSpecs:
    def test_every_planned_destination_has_a_spec(self):
        from templates.domain.import_plan import DESTINATION_BY_KIND

        for destination in set(DESTINATION_BY_KIND.values()):
            assert destination in DESTINATION_SPECS, destination

    def test_an_unknown_destination_raises_rather_than_guessing_a_url(self):
        client = DestinationClient(endpoint="https://example.invalid/v1")
        with pytest.raises(ValueError) as exc:
            client.create(
                destination="spaceship",
                body={},
                actor=Actor.for_user("t-1", "u-1"),
                job_id="j",
                resource_logical_id="r",
            )
        assert "no destination spec" in str(exc.value)

    def test_a_destination_with_no_activation_step_declares_it_as_none(self):
        # Declared rather than omitted, so "creation is activation" is a decision on
        # the record instead of a gap. Nodes is the genuine no-activation
        # destination now: the agents API gave agents and skills a create→publish→activate
        # sequence, so their `activate_path` is set.
        assert DESTINATION_SPECS["nodes"].activate_path is None
        assert PIPELINES.activate_path is not None
        assert AGENTS.activate_path == "/agents/{runtime_id}/default-version"

    def test_a_prompt_is_activated_by_publishing_its_first_version(self):
        """v2 creates a DRAFT — status=draft, no version, nothing can resolve it.

        This spec row was `None` ("a prompt is usable the moment it exists"), which
        was true of the v1 service and false of v2: every imported prompt landed
        unusable. Publish is what flips it to `active`, and it parses a body, so one
        is always sent rather than relying on an absent body defaulting cleanly.
        """
        assert PROMPTS.activate_path == "/prompts/{runtime_id}/versions"
        assert PROMPTS.activate_body == {"release_notes": "Published by template import"}


class TestNoDestinationRoutesByVariant:
    """Variants are gone, and the schemas destination is why they existed.

    V1 addressed SEVEN typed schema sub-collections and derived a schema's scope and grain from
    the URL segment alone, so ``{variant}`` was the only record of what a schema was — and a
    hardcoded route silently mis-filed six of the seven types. A V2 block carries ``scope`` and
    ``plane`` in its BODY and there is one create route, so there is no route left to choose.

    This replaces ``TestVariantRouting`` wholesale rather than being adjusted: every assertion
    in it was about a mechanism that no longer has a user, and keeping it green by weakening it
    would have left a guard that asserts nothing.
    """

    def test_no_destination_requires_a_variant(self):
        for name, spec in DESTINATION_SPECS.items():
            assert not spec.requires_variant, (
                f"{name} still requires a variant. VARIANTS_BY_KIND is empty, so no manifest "
                "can declare one and every create for this destination would refuse."
            )

    def test_no_route_template_anywhere_carries_the_placeholder(self):
        """Including publish, deprecate and observe. A half-templated spec would raise on the
        one route nobody exercised locally."""
        for name, spec in DESTINATION_SPECS.items():
            routes = (
                spec.create_path,
                spec.seed_path,
                spec.activate_path,
                spec.delete_path,
                spec.item_path,
                spec.update_path,
                spec.update_activate_path,
            )
            for route in routes:
                assert "{variant}" not in (route or ""), f"{name}: {route}"

    def test_a_variant_supplied_to_a_single_route_destination_is_refused(self):
        """The machinery is kept and still refuses. Silently ignoring a variant would hide a
        plan that thinks it is routing somewhere."""
        with pytest.raises(ValueError, match="single route"):
            PIPELINES.route(PIPELINES.create_path, variant="entity-types")

    def test_the_schemas_create_route_is_the_one_block_collection(self):
        assert SCHEMAS.create_path == "/schemas/blocks"
        assert SCHEMAS.route(SCHEMAS.create_path) == "/schemas/blocks"

    def test_activation_on_a_no_activation_destination_reports_success(self):
        client = DestinationClient(endpoint="https://example.invalid/v1")
        outcome = client.activate(
            destination="nodes",
            runtime_resource_id="a-1",
            actor=Actor.for_user("t-1", "u-1"),
            job_id="j",
            resource_logical_id="r",
        )
        assert outcome.kind == OutcomeKind.ACTIVATED.value
        assert outcome.code == "no_activation_required"


class TestTheBlockIsSeededBeforeItIsActivated:
    """A block is a CONTAINER; its majors are the contract.

    ``POST /schemas/blocks`` returns ``latestMajor: 0`` and no fields, so unlike every other
    destination here creation alone leaves nothing usable — an imported schema nobody can mount.
    The fields land in a second call between create and activate.
    """

    def test_only_schemas_agents_and_skills_declare_a_seed_hop(self):
        # The seed hop is the second create call where creation alone leaves nothing
        # usable: a schema block with no major, and — since the agents API — an agent or
        # skill entity with no version. Everything else is complete on its create.
        assert SCHEMAS.seed_path == "/schemas/blocks/{runtime_id}/draft"
        assert AGENTS.seed_path == "/agents/{runtime_id}/versions"
        assert DESTINATION_SPECS["skills"].seed_path == "/agents/skills/{runtime_id}/versions"
        for name, spec in DESTINATION_SPECS.items():
            if name not in ("schemas", "agents", "skills"):
                assert spec.seed_path is None, name

    def test_the_seed_carries_the_version_keys_and_the_create_carries_the_rest(self):
        """Both request models forbid extras, so the split is load-bearing: sending the whole
        authored body to either route is a 400, not a tolerated superset."""
        assert set(SCHEMAS.seed_body_fields) == {
            "fields",
            "relationship",
            "keyPolicy",
            "granularityPolicy",
            "open",
        }

    def test_a_failed_seed_keeps_the_runtime_id(self):
        """The block exists at that point and HOLDS ITS NAMESPACE, so a retry cannot re-create
        it. Dropping the id would leak the namespace permanently — worse than the failure."""
        client = DestinationClient(endpoint="")
        outcome = client.create(
            destination="schemas",
            body={"namespace": "acme.x", "plane": "asset", "fields": []},
            actor=Actor.for_user("t-1", "u-1"),
            job_id="j",
            resource_logical_id="r",
        )
        # Endpoint unconfigured, so the create itself is transient and the seed never runs —
        # what matters is that create() did not raise on the extra hop.
        assert outcome.kind == OutcomeKind.TRANSIENT.value

    def test_the_seed_hop_actually_runs_and_addresses_the_created_block(self, monkeypatch):
        """The seed hop EXECUTED, not merely declared.

        Its sibling above never reaches ``_seed`` — an unconfigured endpoint makes the create
        transient, so the branch is skipped and the body of ``_seed`` was covered by nothing.
        That is how it came to reference an outcome attribute that does not exist: the field is
        ``runtime_resource_id``, the seed read ``runtime_id``, and every import of a schema
        resource died with ``AttributeError`` at the hop rather than at any assertion here.

        So this drives the real thing: a 201 create, then a 201 seed, and it pins the SPLIT and
        the ADDRESS as well as the absence of an exception. Stubbing ``_send`` is the whole
        point — the bug lived between ``classify_create`` and the second request, which is
        exactly the seam a spec-shape assertion cannot see."""
        client = DestinationClient(endpoint="https://api.invalid")
        calls: list[tuple[str, str, dict | None]] = []

        def fake_send(method, path, *, actor, body, extra_headers=None):
            calls.append((method, path, body))
            if path == "/schemas/blocks":
                return 201, {"data": {"blockId": "blk-abc"}}, ""
            if method == "DELETE":
                return 404, {}, ""
            return 201, {"data": {"status": "draft"}}, ""

        monkeypatch.setattr(client, "_send", fake_send)

        outcome = client.create(
            destination="schemas",
            body={
                "namespace": "acme.x",
                "plane": "segment",
                "displayName": "Acme",
                "fields": [{"fieldId": "fld-1", "name": "label"}],
                "granularityPolicy": {"enabled": False, "policyVersion": 1},
            },
            actor=Actor.for_user("t-1", "u-1"),
            job_id="j",
            resource_logical_id="r",
        )

        assert outcome.kind == OutcomeKind.CREATED.value
        assert outcome.runtime_resource_id == "blk-abc"
        assert [c[0:2] for c in calls] == [
            ("POST", "/schemas/blocks"),
            # A leftover draft from an interrupted import is dropped first; 404 is normal.
            ("DELETE", "/schemas/blocks/blk-abc/draft"),
            # The id the create MINTED, interpolated into `seed_path`. A seed addressed at
            # the template's literal `{runtime_id}` would 404.
            ("POST", "/schemas/blocks/blk-abc/draft"),
        ]
        create_body, seed_body = calls[0][2], calls[2][2]
        assert set(seed_body) == {"fields", "granularityPolicy"}
        assert "fields" not in create_body and "granularityPolicy" not in create_body
        assert create_body["namespace"] == "acme.x"

    def test_the_field_display_lists_travel_on_the_create_before_any_field_exists(
        self, monkeypatch
    ):
        """A block is created empty and its fields land in the seed hop, so the create call
        carries ``presentation`` with both display lists and the service must accept them
        unchecked; the first publish prunes whatever the version lacks."""
        client = DestinationClient(endpoint="https://api.invalid")
        calls: list[tuple[str, str, dict | None]] = []

        def fake_send(method, path, *, actor, body, extra_headers=None):
            calls.append((method, path, body))
            if path == "/schemas/blocks":
                return 201, {"data": {"blockId": "blk-abc"}}, ""
            if method == "DELETE":
                return 404, {}, ""
            return 201, {"data": {"status": "draft"}}, ""

        monkeypatch.setattr(client, "_send", fake_send)
        presentation = {
            "fieldDisplay": [
                {"name": "label", "show": "card"},
                {"name": "modelName", "show": "more"},
                {"name": "modelId", "show": "hidden"},
            ],
            "unnamedKeys": "hidden",
            "titleField": "label",
            "confidenceField": "confidence",
        }
        outcome = client.create(
            destination="schemas",
            body={
                "namespace": "acme.x",
                "plane": "asset",
                "displayName": "Acme",
                "presentation": presentation,
                "fields": [{"fieldId": "fld-1", "name": "label"}],
            },
            actor=Actor.for_user("t-1", "u-1"),
            job_id="j",
            resource_logical_id="r",
        )
        assert outcome.kind == OutcomeKind.CREATED.value
        assert calls[0][2]["presentation"] == presentation
        assert "presentation" not in calls[2][2]

    def test_a_seed_that_fails_reports_failed_and_names_the_orphaned_block(self, monkeypatch):
        """The other half of the same seam, and the one that would have raised twice over: the
        failure branch CONSTRUCTS an outcome, so on top of reading a missing attribute it named
        constructor keywords the dataclass does not have (``runtime_id``, ``detail``) and an
        ``OutcomeKind.FAILED`` member that does not exist.

        ``AMBIGUOUS`` is asserted rather than any terminal-refusal kind because it is the only
        one the import task handles with ``possibly_created=True`` — retry excludes the row,
        rollback includes it. A block created without a major holds its namespace and cannot be
        re-created, so if rollback skips it the namespace leaks forever."""
        client = DestinationClient(endpoint="https://api.invalid")

        def fake_send(method, path, *, actor, body, extra_headers=None):
            if path == "/schemas/blocks":
                return 201, {"data": {"blockId": "blk-orphan"}}, ""
            return 400, {"error": {"code": "SCHEMA-046", "message": "policy required"}}, ""

        monkeypatch.setattr(client, "_send", fake_send)

        outcome = client.create(
            destination="schemas",
            body={"namespace": "acme.y", "plane": "segment", "fields": []},
            actor=Actor.for_user("t-1", "u-1"),
            job_id="j",
            resource_logical_id="r",
        )

        assert outcome.kind == OutcomeKind.AMBIGUOUS.value
        assert outcome.code == "seed_failed"
        assert outcome.runtime_resource_id == "blk-orphan"
        assert "blk-orphan" in outcome.message
        # Not retryable: the namespace is taken, so a second create cannot succeed.
        assert not outcome.retryable
        assert not outcome.landed

    def test_activation_publishes_the_draft_and_names_no_number(self):
        """The schema service picks the bump, so the template names no version."""
        assert SCHEMAS.activate_path == "/schemas/blocks/{runtime_id}/draft/publish"
        assert SCHEMAS.update_activate_path is None
        assert SCHEMAS.version_fields == ()

    def test_removal_is_deprecate_with_no_body(self):
        """V1 sent ``gracePeriodDays: 0`` to mean "archive now". V2 deprecation is immediate
        and its request forbids extras, so the old body is a 400."""
        assert SCHEMAS.delete_method == "POST"
        assert SCHEMAS.delete_path == "/schemas/blocks/{runtime_id}/versions/{version}/deprecate"
        assert SCHEMAS.delete_body is None

    @staticmethod
    def _walk(monkeypatch, versions_status=200, versions=(), deprecate_status=200):
        client = DestinationClient(endpoint="https://api.example")
        calls: list[tuple[str, str]] = []

        def fake_send(method, path, *, actor, body, extra_headers=None):
            calls.append((method, path))
            if method == "GET":
                return versions_status, {"data": {"items": list(versions)}}, ""
            return deprecate_status, {"data": {}}, ""

        monkeypatch.setattr(client, "_send", fake_send)
        outcome = client.delete(
            destination="schemas",
            runtime_resource_id="blk-1",
            actor=Actor.for_user("t-1", "u-1"),
            job_id="j",
            resource_logical_id="r",
        )
        return outcome, calls

    def test_removal_deprecates_every_active_major_not_major_one(self, monkeypatch):
        """After an upgrade minted major 2, deprecating a fixed major 1 left major 2
        governing the namespace."""
        outcome, calls = self._walk(
            monkeypatch,
            versions=[
                {"major": 3, "status": "active"},
                {"major": 2, "status": "active"},
                {"major": 1, "status": "deprecated"},
            ],
        )
        assert outcome.removed
        assert calls == [
            ("GET", "/schemas/blocks/blk-1/versions?pageSize=200"),
            ("POST", "/schemas/blocks/blk-1/versions/3/deprecate"),
            ("POST", "/schemas/blocks/blk-1/versions/2/deprecate"),
        ]

    def test_no_active_major_is_a_removal_that_already_happened(self, monkeypatch):
        outcome, calls = self._walk(monkeypatch, versions=[{"major": 1, "status": "deprecated"}])
        assert outcome.kind == OutcomeKind.ALREADY_DELETED.value
        assert [m for m, _ in calls] == ["GET"]

    def test_a_block_with_only_a_draft_is_refused_not_removed(self, monkeypatch):
        outcome, calls = self._walk(monkeypatch, versions=[{"major": 1, "status": "draft"}])
        assert not outcome.removed
        assert outcome.code == "draft_only"

    def test_a_refused_deprecate_stops_the_walk(self, monkeypatch):
        outcome, calls = self._walk(
            monkeypatch,
            versions=[{"major": 2, "status": "active"}, {"major": 1, "status": "active"}],
            deprecate_status=409,
        )
        assert not outcome.removed
        assert [m for m, _ in calls] == ["GET", "POST"]

    def test_a_missing_block_is_already_removed(self, monkeypatch):
        outcome, _ = self._walk(monkeypatch, versions_status=404)
        assert outcome.kind == OutcomeKind.ALREADY_DELETED.value

    def test_a_failed_listing_is_transient(self, monkeypatch):
        outcome, _ = self._walk(monkeypatch, versions_status=503)
        assert outcome.retryable

    def test_a_namespace_collision_is_not_auto_disambiguated(self):
        """**Reverses V1 deliberately.** V1 renamed a colliding machine ``name`` because
        nothing referenced it — a governed schema's namespace was its minted id. In V2 the
        namespace IS the identity: the ``_block`` stamp, the grant subject, the storage key and
        the mapping path. Disambiguating would mint a block nothing refers to.
        """
        assert not hasattr(SCHEMAS, "unique_name_field")
        assert SCHEMAS.identity_conflict_codes == frozenset({"SCHEMA-043"})


class TestTheImportWorkerWaitsForTheGatewaysAnswer:
    def test_its_read_timeout_outlasts_the_api_gateway_integration_cap(self, monkeypatch):
        """A pipeline PUT takes 21-28 s on a dev account; API Gateway answers by 29 s.

        A 20 s client timeout gave up on updates the pipelines service then saved, so
        every upgrade of a package with a large pipeline ended ``partial_failed`` with a
        ``network_error`` on a change that had in fact landed.
        """
        monkeypatch.setenv("TEMPLATE_IMPORTS_TABLE_NAME", "t")
        from templates.workers.import_task import handler as task

        assert task._destinations().timeout_seconds > 29

    def test_the_api_keeps_answering_inside_the_gateway_window(self):
        assert DestinationClient(endpoint="").timeout_seconds < 29


class TestUnconfiguredEndpoint:
    def test_an_unconfigured_endpoint_is_transient_not_a_crash(self):
        # A missing env var must not take down the task with a KeyError mid-import;
        # it is an operational fault the retrier can survive and the log names it.
        client = DestinationClient(endpoint="")
        outcome = client.create(
            destination="pipelines",
            body={},
            actor=Actor.for_user("t-1", "u-1"),
            job_id="j",
            resource_logical_id="r",
        )
        assert outcome.retryable is True


class TestUpdateClassification:
    """The update half of the table — where three statuses read differently.

    Every difference from ``classify_create`` protects a tenant edit, which is the
    thing the update planner has least right to discard.

    Prerequisite 2
    """

    def test_a_200_is_updated_and_mints_no_new_id(self):
        outcome = classify_update(200, {"data": {"pipelineId": "pl-1"}}, PIPELINES)
        assert outcome.kind == OutcomeKind.UPDATED.value
        assert outcome.updated is True
        # An update keeps the runtime id; a *new* id would mean it created something.
        assert outcome.landed is False

    def test_a_schema_update_mints_no_number_on_this_side(self):
        """The schema service picks the bump at publish, so the update reads no version."""
        outcome = classify_update(201, {"data": {"major": 2, "status": "draft"}}, SCHEMAS)
        assert outcome.minted_version == ""

    def test_a_destination_that_mints_nothing_reports_no_version(self):
        outcome = classify_update(200, {"data": {"version": "9"}}, PIPELINES)
        assert outcome.minted_version == ""

    def test_a_404_is_gone_not_transient(self):
        """The tenant deleted it. An update never resurrects that."""
        outcome = classify_update(404, {}, PIPELINES)
        assert outcome.kind == OutcomeKind.GONE.value
        assert outcome.retryable is False

    @pytest.mark.parametrize("status", [409, 412, 428])
    def test_a_precondition_failure_is_never_retryable(self, status: int):
        """**The most destructive available mistake, if it were retryable.**

        A precondition failure means an edit arrived between the preview and the
        run. Retrying would apply a diff computed against a base that no longer
        describes the resource — silently overwriting exactly that edit. The remedy
        is to re-preview.
        """
        outcome = classify_update(status, {}, PROMPTS)
        assert outcome.kind == OutcomeKind.PRECONDITION_FAILED.value
        assert outcome.retryable is False

    def test_a_conflict_on_update_is_not_ambiguous(self):
        """Unlike create, where a bare 409 is genuinely undecidable.

        On update the resource is addressed by id and exists, so a 409 says its
        *state* is not what the plan assumed — an open tenant draft (SCHEMA-021), a
        moved prompt draft. Same remedy as a stale ETag, so the same outcome.
        """
        outcome = classify_update(
            409, {"error": {"code": "SCHEMA-021", "message": "a draft already exists"}}, SCHEMAS
        )
        assert outcome.kind == OutcomeKind.PRECONDITION_FAILED.value
        assert outcome.code == "SCHEMA-021"
        assert "draft already exists" in outcome.message

    def test_a_503_is_still_transient(self):
        assert classify_update(503, {}, PIPELINES).retryable is True

    def test_no_response_is_transient(self):
        outcome = classify_update(0, None, PIPELINES, error="connection reset")
        assert outcome.retryable is True
        assert outcome.code == "network_error"

    def test_a_400_is_a_refusal(self):
        outcome = classify_update(400, {"message": "nodes[0] is invalid"}, PIPELINES)
        assert outcome.kind == OutcomeKind.REFUSED.value
        assert "nodes[0]" in outcome.message


class TestUpdateSpecs:
    """Which destinations can be updated, and by which verb."""

    def test_a_destination_with_no_update_route_is_not_updatable(self):
        # Nodes is the only destination with no update route now: the agents API gave
        # skills a republish update, so it joined the updatable set.
        assert DESTINATION_SPECS["nodes"].updatable is False
        assert DESTINATION_SPECS["skills"].updatable is True

    def test_the_four_planner_destinations_declare_an_update_route(self):
        for name in ("pipelines", "prompts", "schemas", "agents", "skills"):
            assert DESTINATION_SPECS[name].updatable, name

    def test_the_client_refuses_rather_than_improvising_an_update(self):
        """Fail closed. A destination whose update semantics nobody established
        never gets patched on the assumption that PATCH-the-item usually works.
        Nodes is that destination now — a catalog definition an import does not own."""
        client = DestinationClient(endpoint="https://example.invalid/v1")
        outcome = client.update(
            destination="nodes",
            runtime_resource_id="nd-1",
            body={"name": "x"},
            actor=Actor.for_user("t-1", "u-1"),
            job_id="j",
            resource_logical_id="r",
        )
        assert outcome.kind == OutcomeKind.REFUSED.value
        assert outcome.code == "update_unsupported"

    def test_schemas_update_through_the_draft_not_by_patching(self):
        """`PATCH /schemas/blocks/{id}` edits attributes and cannot carry fields; a published
        row is immutable. An update writes the block's one draft, then publishes it."""
        assert SCHEMAS.update_path == "/schemas/blocks/{runtime_id}/draft"
        assert SCHEMAS.update_method == "POST"
        assert SCHEMAS.discard_draft_path == "/schemas/blocks/{runtime_id}/draft"

    def test_a_schema_update_publishes_the_draft(self):
        """Create and update publish through the same route; the server picks the bump."""
        assert SCHEMAS.activate_path == "/schemas/blocks/{runtime_id}/draft/publish"
        assert SCHEMAS.route(SCHEMAS.activate_path, runtime_id="sc-1") == (
            "/schemas/blocks/sc-1/draft/publish"
        )

    def test_an_unchanged_body_is_already_current(self):
        """SCHEMA-072: the draft equals the live version, so there is nothing to publish."""
        from templates.infra.destinations import classify_activate

        outcome = classify_activate(
            422, {"error": {"code": "SCHEMA-072", "message": "no change"}}, SCHEMAS
        )
        assert outcome.kind == OutcomeKind.ACTIVATED.value
        assert outcome.code == "already_current"

    def test_prompts_reuse_the_publish_route_they_already_activate_through(self):
        assert PROMPTS.update_path == "/prompts/{runtime_id}/draft"
        assert PROMPTS.update_method == "PUT"
        assert PROMPTS.update_activate_path is None
        assert PROMPTS.post_update_activate is True

    def test_only_prompts_declare_a_precondition_header(self):
        """The only destination that closes the race itself.

        `put_draft` reads `If-Unmodified-Since-Version` and the service compares it
        against the draft's `updatedAt`. The other three enforce nothing, so their
        check is a non-atomic pre-flight `observe()` — and the table says which is
        which rather than levelling down to the weakest.
        """
        assert PROMPTS.update_precondition == "If-Unmodified-Since-Version"
        for name in ("pipelines", "schemas", "agents"):
            assert DESTINATION_SPECS[name].update_precondition is None, name

    def test_agents_republish_and_set_the_default_after_an_update(self):
        """An agent update publishes a new `AgentVersion` and makes it
        the default, so it needs the second (activate) call — the same shape as a
        pipeline's redeploy. This reverses the former in-place `PATCH` that needed
        none. The activation is the default-version pointer write.
        """
        assert PIPELINES.post_update_activate is True
        assert AGENTS.post_update_activate is True
        assert AGENTS.update_activate_path == "/agents/{runtime_id}/default-version"
        assert AGENTS.activate_method == "PUT"
        assert DESTINATION_SPECS["skills"].post_update_activate is True
        assert DESTINATION_SPECS["skills"].update_activate_path == "/agents/skills/{runtime_id}"
        assert DESTINATION_SPECS["skills"].activate_method == "PATCH"

    def test_a_precondition_is_only_sent_where_the_route_reads_one(self):
        """Sending it elsewhere would imply a guarantee the route does not offer."""
        sent: dict = {}

        class _Client(DestinationClient):
            def _send(self, method, path, *, actor, body, extra_headers=None):  # type: ignore[override]
                sent[path] = dict(extra_headers or {})
                return 200, {"data": {}}, ""

        client = _Client(endpoint="https://example.invalid/v1")
        client.update(
            destination="prompts",
            runtime_resource_id="p-1",
            body={},
            actor=Actor.for_user("t-1", "u-1"),
            job_id="j",
            resource_logical_id="r",
            precondition="2026-01-01T00:00:00Z",
        )
        client.update(
            destination="agents",
            runtime_resource_id="a-1",
            body={},
            actor=Actor.for_user("t-1", "u-1"),
            job_id="j",
            resource_logical_id="r",
            precondition="2026-01-01T00:00:00Z",
        )
        assert sent["/prompts/p-1/draft"]["If-Unmodified-Since-Version"] == "2026-01-01T00:00:00Z"
        assert "If-Unmodified-Since-Version" not in sent["/agents/a-1/versions"]

    def test_the_update_idempotency_key_is_distinct_from_the_create_key(self):
        """Both are derived from (job, logical id), so both are stable across retries.

        They must not be the *same* key: an update job that reused the import's
        create key would look to a destination like a replay of the creation.
        """
        assert idempotency_key("j-1", "r#update") != idempotency_key("j-1", "r")

    def test_post_update_activation_is_skipped_where_it_is_not_declared(self):
        # Nodes declares no update route and no post-update activation, so the hop is
        # a no-op success. (Agents and skills now DO activate after an update under the agents API.)
        client = DestinationClient(endpoint="https://example.invalid/v1")
        outcome = client.activate_after_update(
            destination="nodes",
            runtime_resource_id="a-1",
            actor=Actor.for_user("t-1", "u-1"),
            job_id="j",
            resource_logical_id="r",
        )
        assert outcome.kind == OutcomeKind.ACTIVATED.value
        assert outcome.code == "no_activation_required"


class TestUpdateBodyScope:
    """An update's body is not the create's body, and the difference is enforced.

    A schema update failed with
    ``400 name: Extra inputs are not permitted``, because the rendered body is the
    *create* payload and nothing had declared which part of it an update may send.

    Prerequisite 2
    """

    _RENDERED = {
        "name": "sportsReviewOutput",
        "displayName": "Review Output Schema",
        "description": "…",
        "tags": ["review"],
        "fields": [{"name": "summary"}],
        "composes": [],
        "configuration": {"nodes": []},
        "templateId": "res-x",
        "templateVersion": "1.0.0",
    }

    def test_a_schema_version_carries_only_the_version_contract(self):
        """``CreateBlockVersionRequest`` is ``fields`` / ``relationship`` / ``keyPolicy`` /
        ``granularityPolicy`` and forbids extras. Metadata is not part of a version — it lives
        on the BLOCK, which ``PATCH /schemas/blocks/{id}`` owns.

        ``composes`` is gone: V1 composition was a schema listing other schemas, and V2
        composition is a PROFILE mounting blocks — a different record with its own routes, so
        it is not a key on a version at all.
        """
        assert SCHEMAS.update_body(self._RENDERED) == {"fields": [{"name": "summary"}]}

    def test_a_pipeline_patch_drops_create_only_lineage(self):
        """`templateId` is recorded once at creation and never re-sent: an upgrade does
        not change which template a pipeline came from. `templateVersion` IS sent, so the
        pipeline's `source_template_version` follows an in-place upgrade instead of naming
        the first-imported version forever. `name` is kept because a template that renames
        its pipeline means it, and PATCH leaves an omitted field unchanged."""
        assert set(PIPELINES.update_body(self._RENDERED)) == {
            "name",
            "description",
            "tags",
            "configuration",
            "templateVersion",
        }

    #: A prompt create body, in the shape the real one actually has: the editable
    #: content is **wrapped in ``draft``** and spelled in the destination's own
    #: camelCase, because the body is a snapshot authored against that contract and is
    #: never case-converted.
    #:
    #: The version of this fixture that put `category`/`modality_io`/`segments` at the
    #: top level in snake_case is why the prompt update shipped broken: the test agreed
    #: with itself and disagreed with production, which sent `{}` and earned
    #: `400 category: Field required` on the first real prompt update.
    _RENDERED_PROMPT = {
        "name": "Review System Prompt",
        "description": "…",
        "tags": ["review"],
        "draft": {
            "promptType": "standard",
            "body": '{{role "system"}}You are… {{media image}}',
            "variables": [{"name": "image", "type": "image"}],
            "produces": "json",
            "output": {"block": {"blockId": "blk-1", "major": 1}},
            "recommended": {"settings": {"temperature": 0.2}},
        },
    }

    def test_a_prompt_draft_carries_the_draft_half_not_the_catalog_metadata(self):
        """`name`/`description`/`tags` belong to `PATCH /prompts/{id}` and are refused
        on the draft route — and the draft content is sent UNWRAPPED."""
        body = PROMPTS.update_body(self._RENDERED_PROMPT)
        assert "name" not in body
        assert "draft" not in body
        assert set(body) == {
            "promptType",
            "body",
            "variables",
            "produces",
            "output",
            "recommended",
        }
        assert body["produces"] == "json"

    def test_a_prompt_body_with_no_draft_sends_nothing_rather_than_the_wrong_thing(self):
        """Falling back to the un-narrowed create payload would be a guess, and
        `extra=forbid` at the destination turns a guess into an opaque 400."""
        assert PROMPTS.update_body({"name": "x", "tags": []}) == {}

    def test_the_shipped_prompt_body_produces_a_complete_draft_update(self):
        """Pinned against the REAL shipped body, not a hand-written approximation.

        This is the assertion that would have caught the live failure: the fixture above
        can be wrong in the same direction as the code, but the file on disk is what the
        destination is actually sent.
        """
        from pathlib import Path as _Path

        root = _Path(__file__).resolve().parents[4]
        from templates.domain.manifests import decode_resource_body

        body_path = (
            root / "extensions/templates/resources/prompts/review-system-prompt/1.0.0/body.yaml"
        )
        rendered = decode_resource_body(body_path.read_bytes(), "application/yaml")
        body = PROMPTS.update_body(rendered)
        # The v3 draft: a body with typed variables.
        assert body["body"]
        assert body["variables"]
        assert "name" not in body and "draft" not in body

    def test_a_key_the_body_does_not_carry_is_not_invented(self):
        """An update that sent a fabricated default would overwrite a tenant value with
        a guess. Absent means not sent, which PATCH reads as "leave unchanged"."""
        assert AGENTS.update_body({"instructions": "x"}) == {"instructions": "x"}

    def test_a_destination_that_declares_no_narrowing_sends_the_whole_body(self):
        from templates.infra.destinations import DestinationSpec

        spec = DestinationSpec(
            name="whole",
            create_path="/x",
            activate_path=None,
            delete_path="/x/{runtime_id}",
            update_path="/x/{runtime_id}",
        )
        assert spec.update_body({"a": 1, "b": 2}) == {"a": 1, "b": 2}

    def test_every_updatable_destination_declares_its_update_scope(self):
        """Fail-closed in the other direction: a destination that can be updated but
        has not said what an update may carry is one whose first update discovers the
        answer from a 400 in production."""
        for name in ("pipelines", "prompts", "schemas", "agents"):
            spec = DESTINATION_SPECS[name]
            assert spec.update_body_fields, name


class TestCarryingExistingIdentities:
    """A template body is identity-free, and the destination diffs by identity.

    An author writes field *names*; a field id is minted by the Schema service. Its
    breaking-change detection matches by ``fieldId``, so an update that sends the
    authored fields verbatim looks like every field removed and every field added — and
    it correctly publishes a **MAJOR**. For example, adding one optional field to
    ``review-output-schema`` produced 2.0.0, not 1.1.0.

    The consequence is functional, not cosmetic: consumers pinned to the old major keep
    resolving the old contract and never receive the addition, so the update delivers
    nothing to the pipeline that reads the schema — while announcing a breaking change
    that did not happen.

    Prerequisite 2
    """

    def test_only_a_destination_that_needs_it_declares_it(self):
        assert SCHEMAS.update_identity is not None
        for name in ("pipelines", "prompts", "agents"):
            assert DESTINATION_SPECS[name].update_identity is None, name

    def test_it_reads_from_the_versions_route_not_the_item_route(self):
        """Measured: `GET /schemas/blocks/{id}` returns the block and its
        version pointers, and **no field list**. The ids live on the versions route."""
        route = (SCHEMAS.update_identity or ("",))[0]
        assert route.endswith("/versions")
        assert SCHEMAS.route(route, runtime_id="sc-1") == ("/schemas/blocks/sc-1/versions")

    def test_an_existing_field_keeps_the_id_the_destination_minted(self):
        body = carry_identities(
            {"fields": [{"name": "summary"}, {"name": "rating"}]},
            SCHEMAS,
            {"summary": "fld-1", "rating": "fld-2"},
        )
        assert body["fields"] == [
            {"name": "summary", "fieldId": "fld-1"},
            {"name": "rating", "fieldId": "fld-2"},
        ]

    def test_a_new_field_is_left_alone(self):
        """It has no id to preserve, and inventing one would claim it already existed —
        which is also what makes the addition read as an addition."""
        body = carry_identities(
            {"fields": [{"name": "summary"}, {"name": "confidence"}]},
            SCHEMAS,
            {"summary": "fld-1"},
        )
        assert body["fields"][1] == {"name": "confidence"}

    def test_an_id_the_body_already_carries_is_not_overwritten(self):
        """The authored body wins where it spoke. Overriding it would silently re-point
        a field the author deliberately identified."""
        body = carry_identities(
            {"fields": [{"name": "summary", "fieldId": "authored"}]}, SCHEMAS, {"summary": "fld-1"}
        )
        assert body["fields"][0]["fieldId"] == "authored"

    def test_nothing_to_carry_is_a_no_op(self):
        original = {"fields": [{"name": "summary"}]}
        assert carry_identities(original, SCHEMAS, {}) is original
        assert carry_identities(original, PIPELINES, {"summary": "x"}) is original

    def test_a_body_without_the_list_is_untouched(self):
        assert carry_identities({"composes": []}, SCHEMAS, {"summary": "x"}) == {"composes": []}

    def test_the_identity_map_reads_the_newest_generation(self):
        """A versions listing carries several generations of the same collection.

        The ids to preserve are the ones the *current* contract uses; stamping an older
        generation's ids would tell the destination that fields it already retired are
        back. The listing is newest-first by contract.
        """
        from templates.infra.destinations import _identity_map

        payload = {
            "data": {
                "items": [
                    {"version": "2.0.0", "fields": [{"name": "summary", "fieldId": "new"}]},
                    {"version": "1.0.0", "fields": [{"name": "summary", "fieldId": "old"}]},
                ]
            }
        }
        assert _identity_map(payload, "fields", "name", "fieldId") == {"summary": "new"}

    def test_a_generation_with_no_fields_is_skipped_rather_than_ending_the_walk(self):
        from templates.infra.destinations import _identity_map

        payload = {
            "data": {
                "items": [
                    {"version": "2.0.0", "fields": []},
                    {"version": "1.0.0", "fields": [{"name": "summary", "fieldId": "fld-1"}]},
                ]
            }
        }
        assert _identity_map(payload, "fields", "name", "fieldId") == {"summary": "fld-1"}

    def test_an_unreadable_response_yields_nothing_rather_than_guessing(self):
        from templates.infra.destinations import _identity_map

        assert _identity_map(None, "fields", "name", "fieldId") == {}
        assert _identity_map({"data": {}}, "fields", "name", "fieldId") == {}

    def test_a_failed_read_degrades_to_no_carry(self):
        """Safe in one direction only, and it is the direction that matters: without the
        ids the destination bumps a MAJOR, which is over-cautious but never destructive —
        the old major stays published and pinned consumers keep resolving it."""
        client = DestinationClient(endpoint="")  # unconfigured ⇒ every send fails
        assert (
            client.read_identities(
                destination="schemas",
                runtime_resource_id="sc-1",
                actor=Actor.for_user("t-1", "u-1"),
            )
            == {}
        )

    def test_a_destination_with_no_declaration_makes_no_read(self):
        sent: list[str] = []

        class _Client(DestinationClient):
            def _send(self, method, path, *, actor, body, extra_headers=None):  # type: ignore[override]
                sent.append(path)
                return 200, {}, ""

        client = _Client(endpoint="https://example.invalid/v1")
        assert (
            client.read_identities(
                destination="pipelines",
                runtime_resource_id="pl-1",
                actor=Actor.for_user("t-1", "u-1"),
            )
            == {}
        )
        assert sent == []


class TestThePreconditionIsReadFromWhatItGuards:
    """A destination may guard a *different record* than the one it serves.

    ``PUT /prompts/{id}/draft`` compares ``If-Unmodified-Since-Version`` against the
    **draft's** ``updatedAt``, not the prompt item's. For one
    untouched prompt: item ``…233293Z``, draft ``…233124Z`` — 169 microseconds apart, and
    never equal. Reading the value from the item made **every** prompt update fail
    ``CONFLICT / Draft was modified by another request`` on the first one that ever
    reached the destination.

    """

    def test_only_prompts_declare_a_separate_precondition_record(self) -> None:
        """A row, so which destinations are in this position is readable rather than
        discovered from a 409 in production."""
        declared = {
            name: spec.precondition_path
            for name, spec in DESTINATION_SPECS.items()
            if spec.precondition_path
        }
        assert declared == {"prompts": "/prompts/{runtime_id}/draft"}

    def test_a_destination_that_enforces_a_header_says_where_the_value_lives(self) -> None:
        """Fail-closed in the other direction: enforcing a header whose value is read
        from an unrelated record is worse than enforcing none, because it refuses
        every legitimate write while looking like a safety feature."""
        for name, spec in DESTINATION_SPECS.items():
            if not spec.update_precondition:
                continue
            # Either the item route carries the guarded value, or the spec names the
            # route that does. Silence is the failure mode this asserts against.
            assert spec.precondition_path or spec.item_path or spec.delete_path, name

    def test_the_planner_prefers_the_guarded_record_over_the_item(self) -> None:
        from templates.infra.update_planner import UpdatePlanner

        item = {"updatedAt": "2026-08-03T03:24:55.233293Z"}
        draft = {"updatedAt": "2026-08-03T03:24:55.233124Z"}
        frozen = UpdatePlanner._precondition(PROMPTS, item, draft)
        assert frozen["expected_updated_at"] == "2026-08-03T03:24:55.233124Z"
        assert frozen["header"] == "If-Unmodified-Since-Version"

    def test_it_falls_back_to_the_item_where_the_destination_guards_what_it_serves(
        self,
    ) -> None:
        from templates.infra.update_planner import UpdatePlanner

        item = {"updatedAt": "2026-08-03T03:24:55.233293Z", "editRevision": 3}
        frozen = UpdatePlanner._precondition(PIPELINES, item, None)
        assert frozen["revision"] == 3
        assert frozen["expected_updated_at"] == "2026-08-03T03:24:55.233293Z"


class TestActivationNeedsTheVersionItPublishes:
    """A route template naming the minted version cannot be addressed without one.

    Interpolating an empty string built ``/schemas/{v}/{id}/versions//publish`` — a path
    that resolves to nothing, or to a neighbouring route — and reported the result as an
    ordinary activation failure. Refused by name instead, because "the destination did not
    tell us what it minted" and "the destination declined to publish" have different
    remedies.
    """

    @staticmethod
    def _client():
        from templates.infra.destinations import DestinationClient

        return DestinationClient()

    def test_a_schema_activation_needs_no_minted_version(self, monkeypatch) -> None:
        from templates.infra.destinations import DestinationClient, OutcomeKind

        sent: list = []
        monkeypatch.setattr(
            DestinationClient,
            "_send",
            lambda self, *a, **k: sent.append(a) or (200, {}, None),
        )
        outcome = self._client().activate_after_update(
            destination="schemas",
            runtime_resource_id="sch-1",
            actor=Actor.for_user("t-1", "u-1"),
            job_id="j",
            resource_logical_id="schema.x",
            minted_version="",
        )
        assert outcome.kind == OutcomeKind.ACTIVATED.value
        assert sent == [("POST", "/schemas/blocks/sch-1/draft/publish")]

    def test_an_unchanged_update_discards_its_draft(self, monkeypatch) -> None:
        from templates.infra.destinations import DestinationClient, OutcomeKind

        sent: list = []

        def fake(self, method, path, **_k):
            sent.append((method, path))
            if method == "DELETE":
                return 204, {}, None
            return 422, {"error": {"code": "SCHEMA-072", "message": "no change"}}, None

        monkeypatch.setattr(DestinationClient, "_send", fake)
        outcome = self._client().activate_after_update(
            destination="schemas",
            runtime_resource_id="sch-1",
            actor=Actor.for_user("t-1", "u-1"),
            job_id="j",
            resource_logical_id="schema.x",
        )
        assert outcome.kind == OutcomeKind.ACTIVATED.value
        assert sent == [
            ("POST", "/schemas/blocks/sch-1/draft/publish"),
            ("DELETE", "/schemas/blocks/sch-1/draft"),
        ]

    def test_a_destination_whose_route_carries_no_version_is_unaffected(self, monkeypatch) -> None:
        """Prompts publish at `/prompts/{id}/versions` — no `{version}` to fill, so an
        empty minted version is not a problem there and must not be treated as one."""
        from templates.infra.destinations import DestinationClient, OutcomeKind

        monkeypatch.setattr(
            DestinationClient, "_send", lambda self, *a, **k: (201, {"version": 3}, None)
        )
        outcome = self._client().activate_after_update(
            destination="pipelines",
            runtime_resource_id="p-1",
            actor=Actor.for_user("t-1", "u-1"),
            job_id="j",
            resource_logical_id="pipeline.x",
            minted_version="",
        )
        assert outcome.kind == OutcomeKind.ACTIVATED.value

    def test_a_prompt_publishes_the_template_version(self, monkeypatch):
        """The activation body names the template's version twice — as the
        published `version` and as `sourceTemplateVersion`."""
        sent: dict = {}

        def _send(self, method, path, **kwargs):
            sent.update(method=method, path=path, body=kwargs.get("body"))
            return 201, {"version": "2.1.0"}, None

        monkeypatch.setattr(DestinationClient, "_send", _send)
        outcome = self._client().activate(
            destination="prompts",
            runtime_resource_id="p-1",
            actor=Actor.for_user("t-1", "u-1"),
            job_id="j",
            resource_logical_id="prompt.x",
            minted_version="2.1.0",
        )
        assert outcome.kind == OutcomeKind.ACTIVATED.value
        assert sent["body"] == {
            "release_notes": "Published by template import",
            "version": "2.1.0",
            "sourceTemplateVersion": "2.1.0",
        }
        assert PROMPTS.activate_version_source == "template"


class TestUpdateMetadata:
    """The metadata hop: block ATTRIBUTES that the version route cannot carry.

    `POST /schemas/blocks/{id}/versions` takes `fields`/`relationship`/`keyPolicy`/
    `granularityPolicy` and forbids extras, so `description` and `presentation` are
    `PATCH /schemas/blocks/{id}`'s to apply. Before this hop existed the narrowed update
    body simply dropped them and they reached no route at all, which is why a template
    whose presentation changed could never repair an existing install.

    Two no-op successes matter as much as the request itself: a destination with no
    metadata route, and a body carrying none of its keys, must both cost zero requests.
    """

    def _client(
        self,
        status: int,
        payload: dict | None = None,
        *,
        read_status: int = 200,
        read_headers: dict | None = None,
    ):
        client = DestinationClient(endpoint="https://api.invalid")
        calls: list[tuple[str, str, dict | None]] = []
        client.sent_headers = []  # type: ignore[attr-defined]
        client.reads = []  # type: ignore[attr-defined]
        etag_headers = {"ETag": '"etag-1"'} if read_headers is None else read_headers

        def fake_send(method, path, *, actor, body, extra_headers=None):
            calls.append((method, path, body))
            client.sent_headers.append(extra_headers or {})
            return status, (payload if payload is not None else {"data": {}}), ""

        def fake_exchange(method, path, *, actor, body, extra_headers=None):
            client.reads.append((method, path))
            return read_status, {"data": {}}, "", etag_headers

        client._send = fake_send  # noqa: SLF001 — the transport seam these tests exist to isolate
        client._exchange = fake_exchange  # noqa: SLF001
        return client, calls

    def _call(self, client, body):
        return client.update_metadata(
            destination="schemas",
            runtime_resource_id="blk-1",
            body=body,
            actor=Actor.for_user("t-1", "u-1"),
            job_id="j",
            resource_logical_id="r",
        )

    def test_it_patches_only_the_metadata_keys(self) -> None:
        client, calls = self._client(200)
        body = {
            "description": "d",
            "presentation": {"titleField": "name"},
            # Version keys must NOT ride along: the PATCH route forbids fields entirely.
            "fields": [{"fieldId": "fld-1", "name": "name"}],
            "keyPolicy": ["name"],
        }
        outcome = self._call(client, body)
        assert outcome.updated
        assert len(calls) == 1
        method, path, sent = calls[0]
        assert method == "PATCH"
        assert path == "/schemas/blocks/blk-1"
        assert set(sent) == {"description", "presentation"}

    def test_an_upgrade_sends_the_display_settings(self) -> None:
        client, calls = self._client(200)
        presentation = {
            "fieldDisplay": [{"name": "b", "show": "card"}, {"name": "a", "show": "hidden"}],
            "unnamedKeys": "hidden",
            "titleField": "b",
            "confidenceField": "a",
        }
        outcome = self._call(client, {"presentation": presentation})
        assert outcome.updated
        assert calls[0][2]["presentation"] == presentation

    def test_it_reads_the_current_etag_and_sends_it_as_if_match(self) -> None:
        client, calls = self._client(200)
        outcome = self._call(client, {"description": "d"})
        assert outcome.updated
        assert client.reads == [("GET", "/schemas/blocks/blk-1")]
        assert client.sent_headers[0]["If-Match"] == '"etag-1"'

    def test_a_failed_etag_read_sends_no_patch(self) -> None:
        client, calls = self._client(200, read_status=404)
        outcome = self._call(client, {"description": "d"})
        assert not outcome.updated
        assert outcome.kind == OutcomeKind.GONE.value
        assert calls == []

    def test_a_read_without_an_etag_sends_no_patch(self) -> None:
        client, calls = self._client(200, read_headers={})
        outcome = self._call(client, {"description": "d"})
        assert outcome.kind == OutcomeKind.REFUSED.value
        assert calls == []

    def test_a_stale_if_match_is_a_precondition_failure(self) -> None:
        client, _calls = self._client(412, {"error": {"code": "SCHEMA-060", "message": "stale"}})
        outcome = self._call(client, {"description": "d"})
        assert outcome.kind == OutcomeKind.PRECONDITION_FAILED.value

    def test_a_body_with_no_metadata_keys_makes_no_request(self) -> None:
        client, calls = self._client(200)
        outcome = self._call(client, {"fields": [{"fieldId": "fld-1", "name": "name"}]})
        assert outcome.updated, "no metadata to send is a success, not a refusal"
        assert outcome.code == "no_metadata_change"
        assert calls == []
        assert client.reads == []

    def test_a_destination_with_no_metadata_route_makes_no_request(self) -> None:
        client = DestinationClient(endpoint="https://api.invalid")
        calls: list = []
        client._send = lambda *a, **k: (calls.append(a), (200, {}, ""))[1]  # noqa: SLF001
        outcome = client.update_metadata(
            destination="pipelines",
            runtime_resource_id="p-1",
            body={"description": "d"},
            actor=Actor.for_user("t-1", "u-1"),
            job_id="j",
            resource_logical_id="r",
        )
        assert outcome.updated
        assert outcome.code == "no_metadata_route"
        assert calls == []

    def test_a_non_2xx_is_reported_as_not_updated(self) -> None:
        """The caller joins this into the row's error rather than retracting the update —
        the version half has already landed, so reporting "not updated" would be false."""
        client, _calls = self._client(
            400, {"error": {"code": "SCHEMA-026", "message": "scope rule"}}
        )
        outcome = self._call(client, {"presentation": {"titleField": "name"}})
        assert not outcome.updated

    def test_only_the_schemas_destination_declares_the_hop(self) -> None:
        """Narrow by construction: a second destination gaining it silently would start
        issuing an extra in-place write per update."""
        declaring = [name for name, spec in DESTINATION_SPECS.items() if spec.metadata_update_path]
        assert declaring == ["schemas"]


class TestRevive:
    """The restore a reinstall runs before republishing onto an archived resource."""

    @staticmethod
    def _client(monkeypatch, status=200):
        client = DestinationClient(endpoint="https://api.example")
        calls: list[tuple[str, str]] = []

        def fake_send(method, path, *, actor, body, extra_headers=None):
            calls.append((method, path))
            return status, {"data": {}}, ""

        monkeypatch.setattr(client, "_send", fake_send)
        return client, calls

    def _revive(self, client, destination):
        return client.revive(
            destination=destination,
            runtime_resource_id="rid-1",
            actor=Actor.for_user("t-1", "u-1"),
            job_id="j",
            resource_logical_id="r",
        )

    def test_a_prompt_is_restored_through_its_restore_route(self, monkeypatch):
        client, calls = self._client(monkeypatch)
        outcome = self._revive(client, "prompts")
        assert outcome.kind == OutcomeKind.ACTIVATED.value
        assert calls == [("POST", "/prompts/rid-1/restore")]

    def test_a_refused_restore_is_reported(self, monkeypatch):
        client, _ = self._client(monkeypatch, status=409)
        assert self._revive(client, "prompts").kind == OutcomeKind.REFUSED.value

    def test_a_destination_without_a_revive_route_makes_no_call(self, monkeypatch):
        client, calls = self._client(monkeypatch)
        outcome = self._revive(client, "schemas")
        assert outcome.code == "no_revive_required"
        assert calls == []
