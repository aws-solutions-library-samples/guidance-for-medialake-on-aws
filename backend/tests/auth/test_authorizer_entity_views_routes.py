"""Direct route→permission pins for the Entity Views surface.

Why direct pins: unmapped routes resolve to the fail-closed NOT_FOUND sentinel
(403 for every caller), and the general completeness guardrail
(``test_route_table_covers_all_app_routes``) is RED on pre-existing gaps, so it
cannot be relied on to catch a new omission. The first entity-views change shipped its six routes
with ZERO table entries — the whole deployed ``/entity-views`` API 403'd — so
every route is pinned here by hand (segment-metadata precedent).

Mapping rationale pinned by these tests: writes use the ``entity-views``
capability vocabulary the handlers check (views_api/rbac.py) — DELETE gates on
``:delete``, matching the handler, not ``:update``. The GETs use
the sibling ``:list``/``:read`` split (templates/collections/uploads
precedent). The health route follows the platform convention: gated on
``platform.observability:read`` like every other per-domain self-test, and its
literal path must out-rank the ``entity-views/*`` id wildcard.

The table also covers the three lifecycle POST subresources (publish/archive/
rollback), all pinned to the dedicated ``entity-views:publish`` capability.

The table also covers the consumer resolution literal (``GET entity-views/resolve``)
pinned to ``entities:read`` — a deliberate subject crossover: consumers
resolving entity pages are entity readers, not view managers. The literal
must out-rank the ``entity-views/*`` id wildcard (same mechanism as health).

add the entity-page read-plane routes on the ENTITIES
surface (context summary + the two section-row reads), all pinned to
``entities:read`` — the edge is the ONLY permission gate for these reads
(the entities API has no in-Lambda check), so an unmapped entry would
fail-closed 403 the whole section surface.

add the management-surface reads (``entity-views/overview``,
``entity-views/{id}/versions``, ``entity-views/{id}/template-diff``) and the two
TEMPLATES routes the drift read calls over the signed seam
(``POST templates/update-availability``, ``GET templates/resources/*/releases/*/body``).
All five were added to the table with no pin at all: deleting any of them caused
zero test failures anywhere, and each one fail-closes to a 403 the drift gateway
swallows into a permanent "currency unknown" — the symptomless shape this file
exists to prevent. The Templates pair lives here rather than in a templates test
because it is THIS feature's dependency and this is the file that would notice.

"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

_AUTHORIZER_ROOT = str(Path(__file__).resolve().parents[2] / "src" / "auth" / "custom_authorizer")
if _AUTHORIZER_ROOT not in sys.path:
    sys.path.insert(0, _AUTHORIZER_ROOT)

from route_permissions import get_required_permission  # noqa: E402

#: The fail-closed sentinel for unmapped routes.
_NOT_FOUND = get_required_permission("GET", "no/such/route/anywhere")


class TestEntityViewsRoutePermissions:
    """Every original entity-views route maps to its capability."""

    @pytest.mark.parametrize(
        "method,path,expected",
        [
            ("GET", "entity-views", "entity-views:list"),
            ("POST", "entity-views", "entity-views:create"),
            ("GET", "entity-views/person", "entity-views:read"),
            ("PUT", "entity-views/person/draft", "entity-views:update"),
            # DELETE is :delete, not :update — the handler gates on PERM_DELETE.
            ("DELETE", "entity-views/person/draft", "entity-views:delete"),
            # Lifecycle verbs: all three gate on the dedicated
            # :publish capability the handlers check (PERM_PUBLISH) — an
            # update-only editor cannot ship, archive, or re-promote.
            ("POST", "entity-views/person/publish", "entity-views:publish"),
            ("POST", "entity-views/person/archive", "entity-views:publish"),
            ("POST", "entity-views/person/rollback", "entity-views:publish"),
            # Resolution: consumers = entity READERS — the gate is
            # entities:read (rbac.PERM_RESOLVE), never the management subject.
            ("GET", "entity-views/resolve", "entities:read"),
            # Context summary: the page-open aggregation read on
            # the ENTITIES surface — a read of the entity page, so the
            # entity-domain read capability (unmapped = fail-closed 403).
            ("GET", "entities/ent-123/context-summary", "entities:read"),
            # Section reads: the grouped one-hop rows and the
            # asset-section rows — same read-plane surface, same capability
            # as the summary whose counts they list (count=list).
            ("GET", "entities/ent-123/sections/relationships", "entities:read"),
            ("GET", "entities/ent-123/sections/assets", "entities:read"),
            # Management surface: the overview projection LISTS every
            # type's view state, so it takes ``:list`` rather than ``:read`` — and it is
            # a LITERAL that must out-rank the ``entity-views/*`` id wildcard, like
            # health and resolve, because "overview" is not an entity-type id.
            ("GET", "entity-views/overview", "entity-views:list"),
            ("GET", "entity-views/person/versions", "entity-views:read"),
            # Template drift: currency + diff + the re-adopt decision.
            ("GET", "entity-views/person/template-diff", "entity-views:read"),
            # The Templates read the drift route makes over the signed seam. Both are
            # ``templates:read`` — the same capability the release detail read requires,
            # and the same visibility gate applies inside the route.
            ("POST", "templates/update-availability", "templates:read"),
            ("GET", "templates/resources/person-entity-view/releases/1.1.0/body", "templates:read"),
            # The archetype ROOT read the wizard makes to discover the current release
            # version — the catalog has no "latest body" route, so the plan
            # path asks what current is before asking for the body.
            ("GET", "templates/resources/entity-view-archetype-event", "templates:read"),
            # The guided-creation wizard. All six on ``entity-views:create``,
            # including the DELETE: the WIZARD row is saved ANSWERS, not a view, so
            # abandoning one must not require a lifecycle-destructive capability.
            #
            # ``generate`` is :create because what it produces is a DRAFT. A
            # capability of its own would gate the TECHNIQUE rather than the outcome, and
            # would silently 403 every role already entitled to author views by hand.
            ("POST", "entity-views/wizard/plan", "entity-views:create"),
            ("POST", "entity-views/wizard/draft", "entity-views:create"),
            ("POST", "entity-views/wizard/generate", "entity-views:create"),
            ("GET", "entity-views/person/wizard", "entity-views:create"),
            ("PUT", "entity-views/person/wizard", "entity-views:create"),
            ("DELETE", "entity-views/person/wizard", "entity-views:create"),
            # Whole-draft regeneration. All four on :create — a candidate is
            # create-path scratch. `accept` re-checks :update in the handler when there is a
            # draft to overwrite, which a coarse route permission cannot see.
            ("POST", "entity-views/person/rebuild", "entity-views:create"),
            ("GET", "entity-views/person/rebuild", "entity-views:create"),
            ("DELETE", "entity-views/person/rebuild", "entity-views:create"),
            ("POST", "entity-views/person/rebuild/accept", "entity-views:create"),
            # Per-domain self-test convention (platform operator capability).
            ("GET", "entity-views/health", "platform.observability:read"),
        ],
    )
    def test_route_resolves_to_expected_permission(
        self, method: str, path: str, expected: str
    ) -> None:
        assert get_required_permission(method, path) == expected

    def test_no_entity_views_route_is_unmapped(self) -> None:
        """The actual failure mode: NOT_FOUND is a fail-closed 403 at the edge."""
        routes = [
            ("GET", "entity-views"),
            ("POST", "entity-views"),
            ("GET", "entity-views/person"),
            ("PUT", "entity-views/person/draft"),
            ("DELETE", "entity-views/person/draft"),
            ("POST", "entity-views/person/publish"),
            ("POST", "entity-views/person/archive"),
            ("POST", "entity-views/person/rollback"),
            ("GET", "entity-views/resolve"),
            ("GET", "entities/ent-123/context-summary"),
            ("GET", "entities/ent-123/sections/relationships"),
            ("GET", "entities/ent-123/sections/assets"),
            ("GET", "entity-views/overview"),
            ("GET", "entity-views/person/versions"),
            ("GET", "entity-views/person/template-diff"),
            ("POST", "templates/update-availability"),
            ("GET", "templates/resources/person-entity-view/releases/1.1.0/body"),
            ("GET", "templates/resources/entity-view-archetype-event"),
            ("POST", "entity-views/wizard/plan"),
            ("POST", "entity-views/wizard/draft"),
            ("POST", "entity-views/wizard/generate"),
            ("GET", "entity-views/person/wizard"),
            ("PUT", "entity-views/person/wizard"),
            ("DELETE", "entity-views/person/wizard"),
            ("POST", "entity-views/person/rebuild"),
            ("GET", "entity-views/person/rebuild"),
            ("DELETE", "entity-views/person/rebuild"),
            ("POST", "entity-views/person/rebuild/accept"),
            ("GET", "entity-views/health"),
        ]
        for method, path in routes:
            assert get_required_permission(method, path) != _NOT_FOUND, (
                f"{method} {path} is unmapped — fail-closed 403 at the edge"
            )

    def test_wizard_literals_outrank_the_id_wildcard(self) -> None:
        """``entity-views/wizard/plan`` is a wizard verb, not an entity type id.

        Two collisions to keep apart, and neither is theoretical. ``POST
        entity-views/wizard/plan`` has the same three-segment shape as ``POST
        entity-views/{id}/publish``, and a type id could legitimately be the string
        ``wizard`` — so the literal must win on specificity while a real id still rides
        the dynamic mapping. If the literal ever lost, the plan route would demand
        ``entity-views:publish`` and the wizard would 403 for every author who holds
        exactly the ``create`` capability gates it on.
        """
        assert get_required_permission("POST", "entity-views/wizard/plan") == (
            "entity-views:create"
        )
        assert get_required_permission("POST", "entity-views/wizard/draft") == (
            "entity-views:create"
        )
        assert get_required_permission("POST", "entity-views/wizard/generate") == (
            "entity-views:create"
        )
        # A real id in the same shape still resolves to its own verb's capability.
        assert get_required_permission("POST", "entity-views/person/publish") == (
            "entity-views:publish"
        )
        # And the dynamic wizard sub-resource is not shadowed by the id read.
        assert get_required_permission("GET", "entity-views/person/wizard") == (
            "entity-views:create"
        )
        assert get_required_permission("GET", "entity-views/person") == "entity-views:read"

    def test_the_rebuild_accept_literal_outranks_the_three_segment_verbs(self) -> None:
        """``POST entity-views/{id}/rebuild/accept`` is four segments, so it cannot be shadowed
        by the ``{id}/publish`` family — but the THREE-segment ``{id}/rebuild`` can be, and it
        shares its shape with every lifecycle verb. If it ever lost, a rebuild would demand
        ``entity-views:publish`` and refuse every author who holds exactly ``create``.
        """
        assert get_required_permission("POST", "entity-views/person/rebuild") == (
            "entity-views:create"
        )
        assert get_required_permission("POST", "entity-views/person/rebuild/accept") == (
            "entity-views:create"
        )
        # And the real lifecycle verbs are untouched by the addition.
        assert get_required_permission("POST", "entity-views/person/publish") == (
            "entity-views:publish"
        )
        # Archive rides on :publish — taking a view OUT of service is the same lifecycle
        # authority as putting one in. Asserted here so the addition above is shown not to have
        # disturbed the shape it shares.
        assert get_required_permission("POST", "entity-views/person/archive") == (
            "entity-views:publish"
        )

    def test_bare_resource_delete_stays_unmapped_fail_closed(self) -> None:
        """There is deliberately NO ``DELETE entity-views/{id}`` route —
        archive is the verb that takes an ACTIVE view out of service (delete
        stays draft-only). The invariant holds by construction: the bare
        resource delete must keep resolving to the fail-closed NOT_FOUND
        sentinel (edge 403 for every caller; the Lambda has no such route
        either, so anything past the edge 404s).
        """
        assert get_required_permission("DELETE", "entity-views/person") == _NOT_FOUND

    def test_health_literal_outranks_the_id_wildcard(self) -> None:
        """``entity-views/health`` is the operator self-test, not a type read.

        If the literal ever lost to ``entity-views/*`` the health route would
        gate on ``entity-views:read`` and the observability service identity
        (which holds exactly ``platform.observability:read``) would be 403'd.
        """
        assert get_required_permission("GET", "entity-views/health") == (
            "platform.observability:read"
        )
        # A real id still rides the wildcard read mapping.
        assert get_required_permission("GET", "entity-views/some-type-id") == "entity-views:read"

    def test_resolve_literal_outranks_the_id_wildcard(self) -> None:
        """``entity-views/resolve`` is the consumer resolution read.

        If the literal ever lost to ``entity-views/*`` the resolve endpoint
        would gate on ``entity-views:read`` — a management capability entity
        VIEWERS do not hold — and every entity page open would 403 at the
        edge. The crossover is deliberate: consumers hold ``entities:read``
        (mirrored in-Lambda by ``rbac.PERM_RESOLVE``).
        """
        assert get_required_permission("GET", "entity-views/resolve") == "entities:read"
        # A real id still rides the wildcard read mapping — the literal only
        # captures the exact resolve path.
        assert get_required_permission("GET", "entity-views/some-type-id") == "entity-views:read"


class TestWorkflowLaunchIsGatedTheWayTheOfferIsSpelled:
    """The OFFER and the GATE must name the same capability.

    The entity plane decides whether to OFFER a workflow action
    (``summary.actionSlots``, ``domain/action_slots.py``); the pipelines plane decides
    whether to RUN it. The two live in different domains and are wired by nothing but a
    capability STRING, so if they ever spell it differently the failure is silent in the
    worst direction: every reader is offered an action the edge then 403s.

    Neither side can catch that alone. ``action_slots`` cannot import the authorizer's
    table (different Lambda, different sys.path), and the route table has no idea anyone
    is offering anything. This is the only file that sees both.
    """

    def test_the_launch_route_is_gated_on_the_capability_the_offer_requires(self) -> None:
        import ast

        source = (
            Path(__file__).resolve().parents[2] / "src" / "entities" / "domain" / "action_slots.py"
        ).read_text(encoding="utf-8")

        # AST-read, not imported. In a `tests/auth` session `domain` resolves to the
        # AUTHORIZER's package root, so `from domain.action_slots import ...` would fail or
        # silently bind a different module; and `spec_from_file_location` + `exec_module`
        # trips over the entities package's own module graph. Reading the literal has no
        # import machinery at all — the precedent is
        # `infra/tests/stacks/test_service_registry_ceilings.py`, which AST-reads the service
        # registry for the same reason.
        offered = next(
            node.value.value
            for node in ast.parse(source).body
            if isinstance(node, ast.Assign)
            and isinstance(node.value, ast.Constant)
            and any(
                isinstance(target, ast.Name) and target.id == "EXECUTE_PERMISSION"
                for target in node.targets
            )
        )

        assert offered == "pipelines:execute", (
            "the offer's capability constant moved; check the route table below still agrees"
        )
        assert get_required_permission("POST", "pipelines/some-pipeline-id/executions") == offered

    def test_the_launch_route_is_mapped_at_all(self) -> None:
        """An unmapped route resolves to the fail-closed sentinel, so every launch would
        403 for every caller while the action still rendered."""
        assert (
            get_required_permission("POST", "pipelines/some-pipeline-id/executions") != _NOT_FOUND
        )

    def test_launching_is_a_stronger_claim_than_listing_runs(self) -> None:
        """Reading a run's status and starting one are different capabilities.

        The launch confirmation deep-links the executions surface, so a reader who can
        launch will land on a route gated on ``pipelines.executions:list``. Pinned so a
        future consolidation of the two cannot quietly let a run-viewer start pipelines.
        """
        launch = get_required_permission("POST", "pipelines/p1/executions")
        read = get_required_permission("GET", "pipelines/p1/executions")
        assert launch != read
