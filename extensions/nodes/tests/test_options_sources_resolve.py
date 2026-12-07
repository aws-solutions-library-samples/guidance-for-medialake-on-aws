"""Every node manifest's ``api:`` options source names a route that exists.

A node parameter can populate its dropdown from the platform API by declaring
``"optionsSource": "api:<path>"``. The frontend's ``useApiFieldOptions`` fetches that path with
``throwOnError: false`` and ``retry: 1``, so a path the backend no longer serves produces an
**empty dropdown with an inline error** — not a crash, not an error boundary, just a parameter the
author cannot fill and a node they cannot configure.

**Nothing connected the two sides.** The path is a string inside a JSON manifest in
``extensions/``; the route lives in a Lambda under ``backend/src/<domain>/api/``. There is no
import between them, no shared type, and no build step that reads both — so a route rename in any
of the four domains these manifests reach (agents, nodes, pipelines, schema) silently breaks node
authoring, and the first report is a user saying a dropdown is empty.

**Matched against ``@app.<verb>`` decorators whose segments are entirely LITERAL**, and getting
there took two corrections worth recording, because both intermediate versions looked like guards
and were not:

1. *Against the authorizer table.* Its entries are deliberately coarse —
   ``("GET", "schemas/*/*")`` — because it is an edge gate that does not know which typed
   collection is which. So ``GET schemas/observations`` and even
   ``GET schemas/nonexistent-thing/deeper`` "resolved": both matched a wildcard. It could only
   ever have caught an arity change.
2. *Against all route decorators, honouring parameter segments.* Better, but
   ``GET /schemas/<typed_schema>`` matches **any** two-segment ``schemas`` path — so
   ``schemas/observations`` still resolved, and, worse, deleting the ``schemas/namespaces`` route
   would **not** have failed the guard, because ``namespaces`` would simply fall through to the
   parameter route.

The rule that actually discriminates: an options source must match a route whose every segment is
a literal. That is also the correct rule rather than a convenient one — an options source is a
*collection* endpoint, and the manifest format has no way to interpolate a path parameter, so a
source that needed one could not be written. All eight sources shipped today are literal paths.

Validates: the guard reasoning for option sources.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[3]
_NODES = _REPO / "extensions" / "nodes"
_API_SRC = _REPO / "backend" / "src"

#: ``"optionsSource": "api:<path>"``. Only ``api:`` sources are routes — any other scheme (or
#: none) is a static list the manifest carries itself.
_API_SOURCE = re.compile(r'"options_source"\s*:\s*"api:([^"]+)"')

#: ``@app.get("/nodes/field-options")`` and friends. Powertools spells path params ``<name>``.
_DECORATOR = re.compile(r'@app\.(get|post|patch|put|delete)\(\s*"([^"]+)"')

#: A path parameter, in either the Powertools or the OpenAPI spelling.
_PARAM = re.compile(r"^(<[^>]+>|\{[^}]+\})$")


def _registered_routes() -> set[tuple[str, tuple[str, ...]]]:
    """Every ``(verb, segments)`` any domain's API registers, parameters included.

    Scanned across **all** domains rather than just the Schema Service, because these manifests
    reach four of them and a guard covering one would pass while another broke. Read from the
    decorators because they *are* the routing behaviour — a table can drift from them, which is
    the drift story 9.6 exists to catch.
    """
    routes: set[tuple[str, tuple[str, ...]]] = set()
    for module in _API_SRC.rglob("*.py"):
        if "/api/" not in str(module):
            continue
        text = module.read_text(encoding="utf-8", errors="ignore")
        for verb, path in _DECORATOR.findall(text):
            segments = tuple(seg for seg in path.strip("/").split("/") if seg)
            if segments:
                routes.add((verb.upper(), segments))
    return routes


def _is_literal(segments: tuple[str, ...]) -> bool:
    """Whether a route addresses a fixed resource — no path parameters anywhere."""
    return not any(_PARAM.match(seg) for seg in segments)


def _normalise(source: str) -> tuple[str, ...]:
    """An ``api:`` source path reduced to its segments.

    The query string is dropped: ``?scope=asset&grain=whole&fields=…`` filters a collection, it
    does not identify a different route. The leading slash is optional in manifests — some write
    ``api:/pipelines`` and some ``api:schemas/namespaces`` — so it is stripped rather than treated
    as meaningful.
    """
    return tuple(seg for seg in source.split("?", 1)[0].strip("/").split("/") if seg)


def _matches(candidate: tuple[str, ...], route: tuple[str, ...]) -> bool:
    """Whether a concrete path matches a registered route, honouring parameter segments.

    Kept for the matcher tests below, which use it to demonstrate *why* parameter matching is too
    permissive to be the rule this guard applies.
    """
    if len(candidate) != len(route):
        return False
    return all(
        bool(_PARAM.match(expected)) or expected == actual
        for actual, expected in zip(candidate, route, strict=True)
    )


def _manifest_sources() -> list[tuple[str, str]]:
    """``(manifest-relative-path, api-source)`` for every ``api:`` options source shipped."""
    found: list[tuple[str, str]] = []
    for manifest in sorted(_NODES.glob("*/*/node-manifest.json")):
        text = manifest.read_text(encoding="utf-8")
        for match in _API_SOURCE.finditer(text):
            found.append((str(manifest.relative_to(_NODES)), match.group(1)))
    return found


_ROUTES = _registered_routes()
_GET_ROUTES = [segments for verb, segments in _ROUTES if verb == "GET"]

#: The set an options source must hit: ``GET`` routes with no path parameters at all.
_LITERAL_GET_ROUTES = {segments for segments in _GET_ROUTES if _is_literal(segments)}

_SOURCES = _manifest_sources()


class TestTheGuardIsWired:
    """Both inputs must be non-empty and the matcher must discriminate, or every assertion below
    passes vacuously — which is worse than having no guard, because it reads as coverage."""

    def test_routes_were_found_across_several_domains(self):
        assert len(_ROUTES) > 300, (
            f"only {len(_ROUTES)} routes parsed from backend/src/*/api; the decorator pattern or "
            "the layout has changed and this guard is comparing against almost nothing"
        )
        prefixes = {segments[0] for _verb, segments in _ROUTES}
        for domain in ("schemas", "nodes", "pipelines", "agents"):
            assert domain in prefixes, f"no {domain} routes parsed"

    def test_manifests_with_api_sources_were_found(self):
        assert _SOURCES, (
            "no api: options sources found in any node manifest. Either the manifests moved or "
            "the pattern changed — a guard over an empty list is not a guard"
        )

    def test_parameter_matching_would_be_too_permissive(self):
        """Why the literal rule exists, demonstrated rather than asserted in prose.

        A route with a parameter segment matches ANY path of the same arity under that
        prefix. So under parameter matching an invented collection name resolves — and,
        far worse, deleting a route a manifest actually depends on would not fail the
        guard, because its name would fall through to the parameter route.

        Demonstrated against **whatever parameterised route the codebase currently
        has**, not a named one. This assertion used to hardcode
        ``GET /schemas/<typed_schema>``; that route was later removed, and the test then
        failed for a reason that had nothing to do with the property it protects. The
        property is about the matcher, so it is shown with the matcher.
        """
        parameterised = [
            segments
            for segments in _GET_ROUTES
            if not _is_literal(segments) and _PARAM.match(segments[-1])
        ]
        assert parameterised, (
            "no GET route has a trailing path parameter, so the over-matching this "
            "guard defends against cannot be demonstrated — check the decorator scan"
        )

        route = parameterised[0]
        # A name nothing could plausibly serve, at the same arity as a real route.
        invented = (*route[:-1], "definitely-not-a-real-collection-name")
        assert _matches(invented, route), (
            f"{invented} should match {route} under parameter matching; the matcher no "
            "longer treats a parameter segment as a wildcard"
        )
        assert invented not in _LITERAL_GET_ROUTES, (
            f"{invented} is somehow a literal route; the fixture is not invented enough"
        )

    def test_the_literal_rule_discriminates(self):
        """The rule actually applied. A real collection resolves; an invented one does not."""
        assert _normalise("schemas/blocks") in _LITERAL_GET_ROUTES
        assert _normalise("schemas/observations") not in _LITERAL_GET_ROUTES
        assert _normalise("schemas/nonexistent-thing/deeper") not in _LITERAL_GET_ROUTES

    def test_literal_routes_were_actually_found(self):
        """The literal set is a strict subset, so it needs its own non-emptiness check."""
        assert len(_LITERAL_GET_ROUTES) > 50, (
            f"only {len(_LITERAL_GET_ROUTES)} literal GET routes; the parameter detection is "
            "probably classifying everything as parameterised"
        )

    def test_the_matcher_accepts_a_parameter_segment(self):
        """A route's parameter matches anything; that is what makes concrete ids resolvable."""
        assert _matches(("schemas", "asset-schemas"), ("schemas", "<typed_schema>"))
        assert _matches(("schemas", "asset-schemas"), ("schemas", "{typedSchema}"))
        assert not _matches(("schemas", "asset-schemas"), ("schemas", "blocks"))

    def test_arity_still_matters(self):
        assert not _matches(("schemas",), ("schemas", "<typed_schema>"))


@pytest.mark.parametrize(
    ("manifest", "source"), sorted(set(_SOURCES)), ids=lambda v: v.replace("/", ":")
)
def test_every_api_options_source_resolves_to_a_route(manifest, source):
    """A dropdown that cannot populate is a node that cannot be configured.

    The frontend failure is quiet by design — ``throwOnError: false`` renders an inline error
    rather than escalating — so without this test the first signal is a user reporting an empty
    parameter, and the cause is a route rename in a domain nobody was thinking about.
    """
    segments = _normalise(source)
    assert segments, f"{manifest} declares an api: source with no path: {source!r}"
    assert segments in _LITERAL_GET_ROUTES, (
        f"{manifest} sources options from `GET {'/'.join(segments)}`, which no backend route "
        "serves as a fixed collection.\n"
        "The frontend fetches this path and renders an inline error on failure, so the symptom is "
        "an empty dropdown and an unconfigurable node — not an exception anyone traces back to a "
        "route rename."
    )


def test_the_two_schema_sources_must_move_together():
    """The pair story 12.5 names, pinned as a pair — now on V2.

    They read ``schemas/blocks?plane=asset`` and ``…?plane=segment``. The platform completed the
    migration this guard was written to wait for: V1's ``schemas/namespaces?scope=…&grain=…`` is
    gone, and ``plane`` is what a block carries. ``scope`` has no V2 counterpart **by design** —
    a block like ``descriptive.base`` is mountable on an asset AND an entity, so filtering by it
    would re-impose the partition V2 removed.

    What is pinned is unchanged: the two move **together**. They are the node's ``asset`` and
    ``segments`` selectors, so repointing one without the other leaves a node whose two branches
    read from two different models — and each branch would look correct in isolation.
    """
    planes = {
        match.group(1)
        for _manifest, source in _SOURCES
        if "schemas/" in source
        for match in [re.search(r"plane=([a-z]+)", source)]
        if match
    }
    assert planes == {"asset", "segment"}, (
        f"the schema options sources request planes {sorted(planes)}. The two are the node's "
        "`asset` and `segments` selectors and must move together."
    )


def test_no_schema_options_source_still_asks_for_a_grain():
    """``grain`` is the retired spelling; ``scope`` is NOT.

    A block carries both a ``scope`` (which family: asset, entity, collection, relationship)
    and a ``plane`` (where its rows live: asset or segment), and ``GET /schemas/blocks``
    filters on each. V1 collapsed the two into ``scope``+``grain`` with three grain values,
    and only ``grain`` has no counterpart.

    Worth asserting rather than trusting the plane check, because an unknown query parameter
    is **ignored** rather than rejected: a manifest left on ``grain=`` returns the unfiltered
    block list, so the asset branch would offer segment lanes and look populated.
    """
    offenders = [
        f"{manifest}: {source}"
        for manifest, source in _SOURCES
        if "schemas/" in source and "grain=" in source
    ]
    assert offenders == [], (
        f"these still use V1's `grain` filter: {offenders}. `GET /schemas/blocks` ignores "
        "unknown parameters, so the dropdown silently loses its filter instead of erroring."
    )


def test_the_schema_options_sources_name_their_family():
    """Both selectors are ASSET-family, and say so.

    Without ``scope=asset`` the dropdowns would also list entity, collection and relationship
    blocks — which are now creatable, so this stopped being hypothetical the moment scope was
    wired. A node writing asset metadata cannot target any of them.
    """
    families = [
        source for _manifest, source in _SOURCES if "schemas/" in source and "scope=asset" in source
    ]
    assert len(families) == len([s for _m, s in _SOURCES if "schemas/" in s]), (
        "every schema options source must pin `scope=asset`; these node fields write asset "
        "metadata and the other three families are now listable."
    )


def test_no_options_source_requests_the_retired_observation_grain():
    """``observation`` was retired as a grain and ``VALID_GRAINS`` rejects it.

    Worse than the 404 case: the namespace route *filters* on grain, and a filter matching nothing
    returns an empty list rather than an error — so the dropdown would be empty with **no
    diagnostic at all**, not even an inline one.
    """
    offenders = [
        f"{manifest}: {source}" for manifest, source in _SOURCES if "observation" in source
    ]
    assert offenders == [], (
        f"these request the retired `observation` grain: {offenders}. The route filters rather "
        "than erroring, so the dropdown is silently empty."
    )


def test_every_manifest_is_valid_json():
    """The precondition for everything above: a manifest that does not parse contributes no
    sources and would silently reduce coverage rather than failing."""
    for manifest in sorted(_NODES.glob("*/*/node-manifest.json")):
        try:
            json.loads(manifest.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:  # pragma: no cover
            pytest.fail(f"{manifest.relative_to(_NODES)} is not valid JSON: {exc}")
