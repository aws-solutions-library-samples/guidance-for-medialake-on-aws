"""The ``entity-view`` kind and its ``entity-views`` destination.

Four things this file holds that nothing else can:

1. **The ``?scope=platform`` selector survives the whole seam.** It has to pass
   ``spec.route()`` (a ``.format()`` over ``{runtime_id}``), reach
   ``AWSRequest(url=...)`` intact, and be signed as a query parameter. A silently
   dropped selector degrades to "publish the tenant copy", which is the one
   failure mode with no visible symptom at the seam: the call still returns 200,
   and the platform default every tenant resolves is simply never published.
2. **``name_field=""`` injects nothing.** A View Definition has no display-name
   field and is ``additionalProperties: false`` at the top level, so the generic
   ``{**resolved, name_field: display_name}`` would send an empty-string key and
   the destination would answer 400 naming its own schema rather than this line.
3. **``ENTITYVIEW-004`` is decidable.** An interrupted deploy (created the draft,
   died before publishing) leaves a draft the next deploy must ADOPT. Without a
   declared code that 409 is ``AMBIGUOUS``, which costs a reconciliation for a case
   we can name exactly.
The fourth piece of the same decision — that ``_INSTALLER_PERMISSIONS`` and the
``SERVICE#templates-service`` registry ceiling agree — lives in
``api/test_hydration_route.py`` instead, because only that package's conftest puts
``src/templates/api`` on ``sys.path`` and so only there can the real tuple be
imported rather than parsed.

"""

from __future__ import annotations

import json

import pytest
from domain.import_plan import DESTINATION_BY_KIND, destination_for_kind, kind_has_variants
from domain.manifests import ResourceKind
from infra.destinations import (
    DESTINATION_SPECS,
    Actor,
    DestinationClient,
    OutcomeKind,
    classify_create,
)


def _spec():
    return DESTINATION_SPECS["entity-views"]


class TestTheKindAndItsDestination:
    def test_the_kind_exists_and_maps_to_the_entity_views_destination(self) -> None:
        assert ResourceKind.ENTITY_VIEW.value == "entity-view"
        assert DESTINATION_BY_KIND["entity-view"] == "entity-views"
        assert destination_for_kind("entity-view") == "entity-views"

    def test_the_kind_takes_no_variant(self) -> None:
        """One create route, so a declared variant must be refused rather than
        routed somewhere. `resolve_variant` already enforces this; the assertion
        here is that no VARIANTS_BY_KIND entry was added by reflex."""
        assert kind_has_variants("entity-view") is False

    def test_every_kind_still_has_a_destination(self) -> None:
        """A kind without a destination is discovered after the job has started."""
        assert {k.value for k in ResourceKind} <= set(DESTINATION_BY_KIND)


class TestTheDestinationSpecRow:
    def test_create_yields_a_draft_and_activation_is_the_publish(self) -> None:
        spec = _spec()
        assert spec.create_path == "/entity-views"
        assert spec.activate_path is not None
        assert spec.activate_path.startswith("/entity-views/{runtime_id}/publish")

    def test_removal_is_the_archive_lifecycle_post_not_a_delete(self) -> None:
        """There is no DELETE for a published view (delete stays draft-only), so
        removal is the archive POST — a spec ROW difference, not a branch."""
        spec = _spec()
        assert spec.delete_method == "POST"
        assert spec.delete_path.startswith("/entity-views/{runtime_id}/archive")
        # The archive path is not GETtable, so observe needs its own item path.
        assert spec.item_path is not None
        assert spec.item_path != spec.delete_path

    def test_the_id_is_the_entity_type_id_in_both_spellings(self) -> None:
        assert _spec().id_fields == ("entityTypeId", "entity_type_id")

    def test_there_is_no_display_name_field(self) -> None:
        assert _spec().name_field == ""

    def test_it_supersedes_by_republishing(self) -> None:
        """A changed seed is version-bumped via publish-new-version, never
        delete/re-import. Only this destination declares it."""
        assert _spec().supersede_by_republish is True
        assert [
            name for name, spec in DESTINATION_SPECS.items() if spec.supersede_by_republish
        ] == ["entity-views"]

    def test_no_lifecycle_path_HARDCODES_a_partition(self) -> None:
        """The selector is per-CALL data, not per-destination data.

        publish/archive/get all derive their partition from the caller's tenant unless
        the selector overrides it — and this story ships **two** scope classes: five
        `scope: platform` seeds and four `scope: tenant` archetypes. A constant
        `?scope=platform` in the template was therefore wrong for half the content:
        a tenant-scope import could never activate (404 in SYSTEM → an unusable draft,
        the `prompts:publish` failure reintroduced one level down) and its rollback
        archived the platform default for every tenant on the deployment.

        So the templates must be partition-free, and the selector must arrive from the
        authored body's scope.
        """
        spec = _spec()
        for template in (spec.create_path, spec.activate_path, spec.delete_path, spec.item_path):
            assert template is not None
            assert "scope=" not in template, template
            assert "platform" not in template, template
        # The destination DECLARES that it takes a selector; the value is the caller's.
        assert spec.scope_query_param == "scope"

    def test_only_this_destination_declares_a_scope_selector(self) -> None:
        """Every other destination has one partition, so being handed a selector is a
        programming error there rather than a no-op — `route()` refuses it."""
        assert [name for name, spec in DESTINATION_SPECS.items() if spec.scope_query_param] == [
            "entity-views"
        ]


class TestTheSelectorSurvivesRoutingAndSigning:
    def test_route_appends_the_supplied_scope(self) -> None:
        spec = _spec()
        assert (
            spec.route(spec.activate_path, runtime_id="person", scope="platform")
            == "/entity-views/person/publish?scope=platform"
        )
        assert (
            spec.route(spec.item_path, runtime_id="location", scope="tenant")
            == "/entity-views/location?scope=tenant"
        )

    def test_no_scope_supplied_leaves_the_path_alone(self) -> None:
        """Absent means "the caller's own partition", which is what the routes already
        default to — so the selector is genuinely optional rather than defaulted here."""
        spec = _spec()
        assert spec.route(spec.activate_path, runtime_id="person") == "/entity-views/person/publish"
        assert spec.route(spec.item_path, runtime_id="person", scope="  ") == "/entity-views/person"

    def test_a_destination_with_one_partition_refuses_a_selector(self) -> None:
        """A silently ignored partition selector is the failure mode with no symptom,
        so it raises instead."""
        prompts = DESTINATION_SPECS["prompts"]
        with pytest.raises(ValueError, match="takes no scope selector"):
            prompts.route(prompts.activate_path, runtime_id="p-1", scope="platform")

    def test_the_real_signer_covers_the_selector_in_its_canonical_query(self) -> None:
        """The row below stubs ``SigV4Auth`` and then asserts
        ``signed["url"] == sent["url"]`` — both read the same local, so the equality is
        true by construction and the *signing* claim is the one thing the stub removed.

        This row uses the real botocore signer, so the claim is earned: a
        ``scope=platform`` that were appended AFTER signing would be absent from the
        canonical query string, the gateway would compute a different signature, and
        the call would be rejected rather than silently publishing the tenant copy.
        """
        from botocore.auth import SigV4Auth  # noqa: PLC0415
        from botocore.awsrequest import AWSRequest  # noqa: PLC0415
        from botocore.credentials import Credentials  # noqa: PLC0415

        spec = _spec()
        path = spec.route(spec.activate_path, runtime_id="person", scope="platform")
        request = AWSRequest(method="POST", url=f"https://api.example.test/v1{path}", data=b"{}")
        signer = SigV4Auth(
            Credentials("AKIDEXAMPLE", "secret", "token"), "execute-api", "us-east-1"
        )
        # The canonical query string is what the signature is computed over.
        assert signer.canonical_query_string(request) == "scope=platform"
        signer.add_auth(request)
        authorization = request.headers["Authorization"]
        assert authorization.startswith("AWS4-HMAC-SHA256")

        # And the signature genuinely DEPENDS on it: signing the same route without the
        # selector must produce a different Authorization header. Without this the row
        # would pass even if the signer ignored the query string entirely.
        bare = AWSRequest(
            method="POST",
            url="https://api.example.test/v1/entity-views/person/publish",
            data=b"{}",
        )
        assert signer.canonical_query_string(bare) == ""
        signer.add_auth(bare)
        assert bare.headers["Authorization"] != authorization

    @pytest.mark.parametrize("method", ["activate", "delete", "observe"])
    def test_the_selector_reaches_the_wire(self, monkeypatch, method) -> None:
        """The whole point: a dropped selector still returns 200 and addresses the
        WRONG partition. So this asserts the sent URL carries it, and that the signer
        was handed the same URL the request went out with — the parameter is inside
        the signed request rather than appended afterwards. That the signature
        genuinely covers it is proved by the real-signer row above."""
        sent: dict = {}

        class _Response:
            status_code = 200
            headers: dict = {}  # noqa: RUF012 — a read-only stand-in for the response headers
            text = json.dumps({"data": {"entityTypeId": "person"}})

        def _fake_request(verb, url, *, headers, data, timeout):  # noqa: ARG001
            sent["verb"] = verb
            sent["url"] = url
            sent["authorization"] = headers.get("Authorization", "")
            return _Response()

        import infra.destinations as destinations_module

        monkeypatch.setattr(destinations_module.requests, "request", _fake_request)
        # A signer that records what it was handed, so the assertion is about the
        # request botocore signs rather than about botocore.
        signed: dict = {}

        def _fake_sign(request, *, credentials=None, region=None):  # noqa: ARG001
            signed["url"] = request.url
            request.headers["Authorization"] = "AWS4-HMAC-SHA256 Credential=test"
            return request

        monkeypatch.setattr(destinations_module, "sign_platform_request", _fake_sign)

        client = DestinationClient(endpoint="https://api.example.test/v1")
        actor = Actor(tenant_id="t-1", user_id="system-installer")
        if method == "activate":
            client.activate(
                destination="entity-views",
                runtime_resource_id="person",
                actor=actor,
                job_id="job-1",
                resource_logical_id="person-entity-view",
                scope="platform",
            )
        elif method == "delete":
            client.delete(
                destination="entity-views",
                runtime_resource_id="person",
                actor=actor,
                job_id="job-1",
                resource_logical_id="person-entity-view",
                scope="platform",
            )
        else:
            client.observe(
                destination="entity-views",
                runtime_resource_id="person",
                actor=actor,
                scope="platform",
            )

        assert "?scope=platform" in sent["url"], sent
        # The signer saw the same URL the request went out with — the parameter is
        # inside the signature, not appended afterwards.
        assert signed["url"] == sent["url"]
        assert sent["authorization"].startswith("AWS4-HMAC-SHA256")

    def test_the_partition_is_never_addressable_through_the_tenant_channel(self) -> None:
        """The selector is the ONLY way this destination reaches SYSTEM.

        The previous version of this row asserted that the literal ``"t-1"`` is not
        ``"system"`` — a tautology about its own input that could not fail for any
        reason connected to its subject. The authorizer's
        ``RESERVED_TENANT_IDS`` fence is real but it is not this suite's to test, and
        it already has proper casing coverage in
        ``backend/tests/tenants/test_reserved_tenant_ids.py``; importing the
        authorizer from here would need a second ``domain`` package on ``sys.path``,
        which is the cross-suite aliasing this repo already suffers from.

        What this suite *does* own is the destination's own shape, and the property
        that matters is separation of channels: the tenant travels in
        ``X-Tenant-ID`` and the partition travels in the scope selector, so no route
        template can smuggle a partition into the tenant channel. Assert that.
        """
        spec = DESTINATION_SPECS["entity-views"]
        templates = [spec.create_path, spec.activate_path, spec.delete_path, spec.item_path]
        for template in templates:
            if template is None:
                continue
            # No tenant/partition substitution exists in a destination path at all —
            # the only placeholders are the runtime id and the variant. If one is ever
            # added, the partition acquires a second channel and this fails.
            assert "{tenant" not in template, template
            assert "SYSTEM" not in template, template
            assert "{partition" not in template, template

        # The tenant channel carries the actor's tenant verbatim, and the installer's
        # tenant is an ordinary one — the deploy's hydration tenant, not a partition.
        headers = Actor(tenant_id="default", user_id="system-installer").headers()
        assert headers["X-Tenant-ID"] == "default"
        # …and the scope never rides that header.
        assert "scope" not in {key.lower() for key in headers}


class TestTheInterruptedDeployReplay:
    """The replay moved to the destination, and the classification that used to carry
    it is gone — because it also carried a data-loss defect.

    ``ENTITYVIEW-004`` is "a draft already exists". Adopting it meant the activate step
    that follows published WHATEVER draft was there — including a tenant's own
    unpublished work, filed under the release's lineage. Nothing on a draft row says who
    wrote it, so the engine could not tell a replay from a collision. The replay is now
    answered by ``POST /entity-views`` itself: a SERVICE principal sending an IDENTICAL
    document gets 200 with the existing draft, so there is no 409 left to reclassify.
    """

    def test_a_draft_collision_is_no_longer_adopted(self) -> None:
        payload = {
            "error": {
                "code": "ENTITYVIEW-004",
                "message": "A draft already exists for this entity type (last edited by a.reyes)",
            }
        }
        outcome = classify_create(409, payload, _spec(), body_id="person")
        # Not `already_created`, and specifically not `landed`: landing is what sends the
        # engine on to activate, and activate is what published the wrong document.
        assert outcome.kind == OutcomeKind.AMBIGUOUS.value
        assert outcome.landed is False

    def test_the_entity_views_destination_declares_no_already_exists_code(self) -> None:
        """The declaration is the defect. Re-adding a code here re-adds the adoption."""
        assert DESTINATION_SPECS["entity-views"].already_exists_codes == frozenset()

    def test_the_replay_now_arrives_as_a_success(self) -> None:
        """What the destination sends instead: 200 with the existing draft. Classified as
        created, with the id read from the body the same way a 201 is."""
        payload = {"data": {"entityTypeId": "person", "scope": "tenant", "revision": 1}}
        outcome = classify_create(200, payload, _spec(), body_id="person")
        assert outcome.kind == OutcomeKind.CREATED.value
        assert outcome.runtime_resource_id == "person"

    def test_an_undeclared_409_is_still_ambiguous(self) -> None:
        outcome = classify_create(
            409, {"error": {"code": "ENTITYVIEW-999"}}, _spec(), body_id="person"
        )
        assert outcome.kind == OutcomeKind.AMBIGUOUS.value

    def test_no_destination_declares_an_already_exists_code(self) -> None:
        """The parameter still exists and is exercised by its own unit tests; what is
        asserted here is that nothing in the shipped table opts into it, so a bare 409
        classifies for every destination exactly as it did before it existed."""
        for name, spec in DESTINATION_SPECS.items():
            assert spec.already_exists_codes == frozenset(), name
            outcome = classify_create(409, {"error": {"code": "X-1"}}, spec, body_id="anything")
            assert outcome.kind in {
                OutcomeKind.AMBIGUOUS.value,
                OutcomeKind.IDENTITY_TAKEN.value,
            }, name

    def test_the_client_reads_the_body_id_through_the_same_id_fields(self, monkeypatch) -> None:
        """One statement per destination of where its id lives — the body read
        reuses the response declaration rather than adding a second field.

        Driven through a 200 replay rather than a 409 collision (the 409 adoption was removed; the
        409 adoption). The id is read through the destination's declared `id_fields`,
        which are the same two spellings on the way out as on the way in — the
        entity-views id is AUTHORED, so there is no service-minted id to learn.
        """

        class _Response:
            status_code = 200
            headers: dict = {}  # noqa: RUF012 — a read-only stand-in for the response headers
            text = json.dumps(
                {"data": {"entityTypeId": "location", "scope": "platform", "revision": 1}}
            )

        import infra.destinations as destinations_module

        monkeypatch.setattr(
            destinations_module.requests,
            "request",
            lambda *a, **k: _Response(),  # noqa: ARG005
        )
        monkeypatch.setattr(
            destinations_module,
            "sign_platform_request",
            lambda request, **_kw: request,
        )
        outcome = DestinationClient(endpoint="https://api.example.test/v1").create(
            destination="entity-views",
            body={"schemaVersion": "1", "entityTypeId": "location", "scope": "platform"},
            actor=Actor(tenant_id="t-1", user_id="system-installer"),
            job_id="job-1",
            resource_logical_id="location-entity-view",
        )
        assert outcome.kind == OutcomeKind.CREATED.value
        assert outcome.runtime_resource_id == "location"


def _shape(destination: str, resolved, display_name: str):
    """Drive production's shaping for one destination.

    The shaping moved from the import task's own `shape_generic_create_body` into
    `domain.body_render.shape_for_destination` when the update planner needed the same
    function for base reconstruction — one implementation, so a reconstructed base cannot
    disagree with the create. `name_field` comes off the SPEC, which is the whole point of
    these rows: entity-views declares it EMPTY.
    """
    from templates.domain.body_render import RenderInputs, shape_for_destination

    return shape_for_destination(
        resolved,
        RenderInputs(
            resource_logical_id="",
            destination=destination,
            source_resource_id="",
            resolved_version="",
            name_field=DESTINATION_SPECS[destination].name_field,
        ),
        display_name=display_name,
    )


class TestTheCreateBodyInjectsNothing:
    def test_an_empty_name_field_injects_no_key(self) -> None:
        """The mutation that proves this is real: with the branch removed, the
        payload gains a ``""`` key and the destination answers 400 naming its own
        schema — the definition document is ``additionalProperties: false`` at the
        top level."""
        authored = {
            "schemaVersion": "1",
            "entityTypeId": "person",
            "scope": "platform",
            "sections": [],
        }
        sent = _shape("entity-views", authored, "Person Entity View")
        assert sent == authored
        assert "" not in sent

    def test_a_text_body_still_travels_under_body(self) -> None:
        assert _shape("entity-views", "# not a definition", "N") == {"body": "# not a definition"}

    def test_the_generic_branch_still_injects_for_every_other_destination(self) -> None:
        """The no-injection branch must be reachable ONLY through an empty
        `name_field` — every other destination keeps the display-name channel."""
        assert [name for name, spec in DESTINATION_SPECS.items() if not spec.name_field] == [
            "entity-views"
        ]
        assert _shape("prompts", {"draft": {}}, "N")["name"] == "N"
        assert _shape("schemas", {"name": "m"}, "N")["displayName"] == "N"
