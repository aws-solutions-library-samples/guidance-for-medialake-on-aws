"""Regression: literal collection sub-paths must NOT be treated as instance ids.

``_parse_method_arn`` returns ``resource_id`` as everything after the resource
noun, so ``GET /pipelines/executions`` yields ``resource_id = "executions"``.
That is a cross-pipeline execution LIST (a literal collection), not
``GET /pipelines/{id}``. Before the fix the resolver tried to point-read a row
keyed by ``PIPELINE#executions``, missed, and FAILED CLOSED (DENY) — breaking
the whole workflow-executions page with a 403 retry-loop.

These tests pin the ``_FetchSpec.collection_literals`` behavior so the regression
cannot silently return: a literal sub-collection skips the fetch (NO_FETCH — the
route's coarse ``pipelines:read`` capability is the gate), while a genuine
instance/sub-resource path still resolves.
"""

from __future__ import annotations

import resource_attributes as ra
from resource_attributes import FetchStatus


def _resolver() -> ra.ResourceAttributeResolver:
    return ra.ResourceAttributeResolver()


def test_pipelines_executions_literal_is_no_fetch() -> None:
    """``GET /pipelines/executions`` skips the fetch (literal collection)."""
    outcome = _resolver().resolve("pipelines", "executions", claim_tenant_id="default")
    assert outcome.status == FetchStatus.NO_FETCH


def test_pipeline_singular_executions_literal_is_no_fetch() -> None:
    """The singular ``pipeline`` type noun behaves identically."""
    outcome = _resolver().resolve("pipeline", "executions", claim_tenant_id="default")
    assert outcome.status == FetchStatus.NO_FETCH


def test_genuine_pipeline_instance_still_attempts_fetch() -> None:
    """A real ``pipelines/{id}`` (or sub-resource) is NOT skipped as a literal.

    Without a configured table env var the fetch fails closed — the point is
    that it is NOT short-circuited to NO_FETCH by the literal guard, i.e. the
    resolver still tries to authorize against the concrete instance row.
    """
    outcome = _resolver().resolve("pipelines", "p-123/execute", claim_tenant_id="default")
    assert outcome.status != FetchStatus.NO_FETCH


def test_list_route_star_is_no_fetch() -> None:
    """Sanity: the plain list route (``resource_id == '*'``) is still NO_FETCH."""
    outcome = _resolver().resolve("pipelines", "*", claim_tenant_id="default")
    assert outcome.status == FetchStatus.NO_FETCH


# ---------------------------------------------------------------------------
# The universal literals — the same bug, found again on a real deployment
# ---------------------------------------------------------------------------


def test_health_is_no_fetch_for_every_registered_type() -> None:
    """``GET /{domain}/health`` is a fixed sub-path, never an instance id.

    The second occurrence of this bug class, and the one that showed how easy it is
    to miss: on a live deployment 20 of 22 domains answered their health route and
    ``assets`` and ``pipelines`` returned 403 — precisely the domains with a
    registered fetch spec, because only those reach the point-read. Every other
    domain is unmodelled, returns NO_FETCH earlier, and worked. It read as a
    per-domain problem rather than as the resolver.
    """
    resolver = _resolver()
    for resource_type in ra._FETCH_SPECS:
        outcome = resolver.resolve(resource_type, "health", claim_tenant_id="default")
        assert outcome.status == FetchStatus.NO_FETCH, resource_type


def test_the_universal_literals_apply_without_being_listed_per_spec() -> None:
    """The point of the universal set: a new ``_FetchSpec`` cannot forget ``health``.

    Asserted by checking the specs do NOT carry it themselves — if someone later
    copies it into each spec and drops the universal set, this fails and says why.
    """
    assert "health" in ra._UNIVERSAL_COLLECTION_LITERALS
    for resource_type, spec in ra._FETCH_SPECS.items():
        assert "health" not in spec.collection_literals, (
            f"{resource_type} duplicates a universal literal; keep it in one place"
        )


def test_every_health_route_in_the_table_is_covered() -> None:
    """Ties the resolver to the route table rather than to a hand-kept list.

    Every ``("GET", "{noun}/health")`` entry the edge authorizer knows about must
    resolve to NO_FETCH, whatever noun it uses. This is the assertion that would have
    caught the live 403 before the deploy.
    """
    from route_permissions import ROUTE_PERMISSIONS

    resolver = _resolver()
    health_nouns = [
        path.split("/", 1)[0]
        for (method, path) in ROUTE_PERMISSIONS
        if method == "GET" and path.count("/") == 1 and path.endswith("/health")
    ]
    assert health_nouns, "no {domain}/health routes found — has the table moved?"

    for noun in health_nouns:
        outcome = resolver.resolve(noun, "health", claim_tenant_id="default")
        assert outcome.status == FetchStatus.NO_FETCH, noun


def test_a_resource_actually_named_health_is_not_a_concern() -> None:
    """The trade this makes, stated so it is a decision and not an oversight.

    An asset whose id is literally ``health`` would skip attribute resolution and be
    authorized on its coarse capability alone. Ids in this platform are generated
    (``asset-<uuid>``, ``p-<uuid>``), so no real row can collide — and the route table
    maps ``{noun}/health`` to ``platform.observability:read`` regardless, so such a
    request was never going to reach the resource's own handler as an instance read.
    """
    outcome = _resolver().resolve("assets", "health/versions", claim_tenant_id="default")
    assert outcome.status == FetchStatus.NO_FETCH


def test_node_run_verification_is_no_fetch() -> None:
    """``GET /pipelines/node-runs/{id}/verification`` skips the fetch.

    The scope owners (asset/entity metadata write paths) verify run provenance
    through this public, ``pipelines:read``-gated route. Without the literal the
    resolver point-read ``PIPELINE#node-runs``, missed, and fail-close DENIED —
    every pipeline metadata write lost its provenance verification and fell to
    the manual-grant path (403 for service principals with no grants).
    """
    outcome = _resolver().resolve(
        "pipelines", "node-runs/nr-123/verification", claim_tenant_id="default"
    )
    assert outcome.status == FetchStatus.NO_FETCH


def test_prompt_references_lookup_is_no_fetch() -> None:
    """``GET /pipelines/prompt-references/{promptId}`` skips the fetch.

    The Prompt Service's archive guard. Same failure mode as node-runs without
    the literal: ``PIPELINE#prompt-references`` is fetched, misses, and the
    archive check fails closed — every prompt DELETE a 503.
    """
    outcome = _resolver().resolve(
        "pipelines", "prompt-references/01HXYZ", claim_tenant_id="default"
    )
    assert outcome.status == FetchStatus.NO_FETCH


# ---------------------------------------------------------------------------
# Every literal sub-path in the route table — the class, not the instances
# ---------------------------------------------------------------------------

#: Route-table entries whose literal sub-path no backend route serves: only
#: ``backend/src/_examples/README.md`` declares them, so the resolver's answer for
#: them is never reached. Named here, with the reason, rather than excused by
#: weakening the rule below.
_LITERALS_NO_HANDLER_SERVES = frozenset(
    {
        ("POST", "assets/batch/delete"),
        ("POST", "assets/search"),
    }
)


def _literal_sub_path_routes() -> list[tuple[str, str, str, str]]:
    """``(method, path, noun, rest)`` for every route-table entry under a fetched noun
    whose first segment after the noun is a literal word rather than an id (``*``)."""
    from route_permissions import ROUTE_PERMISSIONS

    out = []
    for method, path in sorted(ROUTE_PERMISSIONS):
        noun, _, rest = path.partition("/")
        if noun in ra._FETCH_SPECS and rest and "*" not in rest.split("/", 1)[0]:
            out.append((method, path, noun, rest))
    return out


def test_every_literal_sub_path_in_the_table_skips_the_fetch() -> None:
    """A route whose path names a word where an id would go must not be point-read.

    The bug this class keeps producing, each time found only on a live deployment:
    ``by-location``, ``comments``, ``provenance-declarations`` and then
    ``identifiers`` (``POST /assets/identifiers/lookup`` answered 403 for every caller
    live, because the resolver read ``ASSET#identifiers``, missed and DENIED).
    Each fix listed one literal; this ties the literal sets to the route table, so the
    next route of this shape fails here instead of after a deploy.
    """
    resolver = _resolver()
    fetched = [
        (method, path)
        for method, path, noun, rest in _literal_sub_path_routes()
        if (method, path) not in _LITERALS_NO_HANDLER_SERVES
        and resolver.resolve(noun, rest, claim_tenant_id="default").status != FetchStatus.NO_FETCH
    ]
    assert fetched == [], (
        f"{fetched}: a literal sub-path the resolver would point-read as an instance id "
        "and fail closed on. Add the word to the noun's `collection_literals`."
    )


def test_the_no_handler_exemptions_are_still_exactly_what_they_claim() -> None:
    """Both ways, so the list cannot rot: each exempt entry is still in the table and
    still resolves to a fetch (once it is covered or removed, drop it from the list)."""
    resolver = _resolver()
    routes = {(m, p): (n, r) for m, p, n, r in _literal_sub_path_routes()}
    for key in sorted(_LITERALS_NO_HANDLER_SERVES):
        assert key in routes, f"{key} left the route table; remove its exemption"
        noun, rest = routes[key]
        assert resolver.resolve(noun, rest, claim_tenant_id="default").status != (
            FetchStatus.NO_FETCH
        ), f"{key} is now covered by a literal; remove its exemption"


def test_identifier_lookup_skips_the_fetch_and_an_asset_s_identifiers_do_not() -> None:
    """The literal is the collection route only: ``/assets/{id}/identifiers`` still
    resolves its asset (and so still answers not-found as DENY for a foreign id)."""
    resolver = _resolver()
    assert (
        resolver.resolve("assets", "identifiers/lookup", claim_tenant_id="default").status
        == FetchStatus.NO_FETCH
    )
    assert (
        resolver.resolve("assets", "a-123/identifiers", claim_tenant_id="default").status
        != FetchStatus.NO_FETCH
    )
