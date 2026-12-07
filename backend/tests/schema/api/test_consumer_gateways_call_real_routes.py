"""The consumer gateways call routes that exist.

Seven backend domains reach the Schema Service over **HTTP + SigV4**, deliberately: no domain
imports the `schema` package, because a cross-domain import is an `ImportError` at cold start
in a Lambda that unpacks each function at `/var/task` with no package nesting.

That isolation has a cost, and this file is what pays it. A Python caller of a renamed function
fails at import. An HTTP caller of a renamed **route** gets a **404 at runtime**, from inside a
gateway that already has a degradation path for "the service did not answer" — so the failure
looks like a transient outage, is logged as one, and the picker or validator quietly serves its
fallback. An earlier guard covers the service's own spec-vs-handler agreement; nothing
covered consumer→service agreement, which is the seam with no compile-time signal at all.

**Compared on method and path ARITY, not on literal strings.** The gateways build their paths
with f-strings — `f"/schemas/{self._typed_schema}/{schema_id}/resolve"`, `"/schemas/{variant}"` —
so the placeholder *names* are the caller's local variables and carry no meaning to the service.
What must agree is the shape: a two-segment `POST /schemas/<x>` and a four-segment
`GET /schemas/<x>/<y>/resolve`. This is the same reasoning applied to the authorizer,
for the same reason — comparing names would fail on a by-design difference.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

_BACKEND = Path(__file__).resolve().parents[3]
_SRC = _BACKEND / "src"
_PERMISSIONS = _SRC / "schema" / "api" / "permissions.py"
_ROUTES_DIR = _SRC / "schema" / "api" / "routes"

#: Every module that speaks HTTP to the Schema Service, and the domain it belongs to.
#:
#: Enumerated rather than discovered, so a NEW gateway is a deliberate addition to this list
#: rather than something the guard silently starts or stops covering. A discovery rule keyed on
#: "files containing `/schemas/`" would also sweep up prose.
_GATEWAYS: dict[str, tuple[str, ...]] = {
    "assets": (
        "assets/infra/schema_validator_adapter.py",
        "assets/infra/namespace_catalog_resolver.py",
        "assets/infra/namespace_config_resolver.py",
    ),
    "entities": (
        "entities/infra/entity_type_authority.py",
        "entities/infra/semantic_resolution.py",
        "entities/infra/namespace_config_resolver.py",
        "entities/infra/schema_validator_adapter.py",
    ),
    "config": ("config/infra/schema_gateway.py",),
    "prompts": ("prompts/infra/schema_gateway.py",),
    "templates": ("templates/infra/destinations.py",),
}

#: A path literal in a gateway, normalised to `<verb> <arity-shape>`.
#:
#: The query string is dropped: `?scope=asset&grain=segment` is a filter on a collection route,
#: not part of its identity, and the service's route table does not carry one.
_PATH_LITERAL = re.compile(r'"(/schemas/[^"?]*)(\?[^"]*)?"')

#: `{anything}` — an f-string placeholder or a literal template segment. Both become `*`.
_PLACEHOLDER = re.compile(r"\{[^}]*\}")


def _shape(path: str) -> str:
    """A path reduced to its arity shape: every parameter segment becomes ``*``.

    ``/schemas/{variant}/{runtime_id}/versions/1.0.0/publish`` becomes
    ``schemas/*/*/versions/*/publish`` — note the **literal** ``1.0.0`` also becomes ``*``.
    That is deliberate: from the service's side it is a path parameter whatever the caller
    hardcodes, and treating a hardcoded value as a distinct route would report a mismatch for a
    call that works.
    """
    normalised = _PLACEHOLDER.sub("*", path).strip("/")
    segments = [
        "*" if (seg in {"*"} or _looks_like_a_value(seg)) else seg
        for seg in normalised.split("/")
        if seg
    ]
    return "/".join(segments)


def _looks_like_a_value(segment: str) -> bool:
    """Whether a segment is a hardcoded parameter value rather than a route literal.

    A version (``1.0.0``) or an id-shaped token is a value. Route literals in this service are
    lowercase words and hyphens — ``namespaces``, ``asset-schemas``, ``resolve``, ``publish`` —
    so anything containing a digit or an underscore is a value.
    """
    return bool(re.search(r"[0-9_]", segment))


def _service_route_shapes() -> set[str]:
    """Every route the service registers, as ``<VERB> <shape>``.

    Read from ``ROUTE_PERMISSIONS`` rather than from the route modules, because the existing
    guard already holds that table and the handlers equal in both directions — so using it here
    means this test cannot disagree with that guard about what exists.
    """
    text = _PERMISSIONS.read_text(encoding="utf-8")
    shapes: set[str] = set()
    for verb, path in re.findall(r'"((?:GET|POST|PATCH|PUT|DELETE)) (/v1/schemas[^"]*)"', text):
        shapes.add(f"{verb} {_shape(path.removeprefix('/v1'))}")
    return shapes


def _gateway_calls() -> dict[str, set[str]]:
    """Path shapes each gateway module references, keyed by ``domain/module``.

    The VERB is not recoverable from a path literal — the gateways build the path and pass the
    method separately — so a shape is checked against **any** verb the service exposes for it.
    That is weaker than a full method check and it is the honest limit of a static read: a
    gateway calling ``DELETE`` on a path that only serves ``GET`` would pass here. What this
    catches is the failure that actually happens — a path that no longer exists at all.
    """
    calls: dict[str, set[str]] = {}
    for domain, modules in _GATEWAYS.items():
        for relative in modules:
            path = _SRC / relative
            if not path.is_file():
                continue
            found = {
                _shape(match.group(1))
                for match in _PATH_LITERAL.finditer(path.read_text(encoding="utf-8"))
            }
            if found:
                calls[f"{domain}/{Path(relative).name}"] = found
    return calls


_SERVICE_SHAPES = _service_route_shapes()
_SERVICE_PATHS = {shape.split(" ", 1)[1] for shape in _SERVICE_SHAPES}
_GATEWAY_CALLS = _gateway_calls()


class TestTheGuardItselfIsWired:
    """A guard whose inputs are empty passes vacuously, which is worse than not having it."""

    def test_the_service_route_table_was_read(self):
        assert len(_SERVICE_SHAPES) >= 33, (
            f"only {len(_SERVICE_SHAPES)} service routes parsed; the V2 contract alone has 33, "
            "so the regex or the table's format has changed"
        )

    def test_at_least_one_gateway_module_was_found(self):
        assert _GATEWAY_CALLS, (
            "no gateway modules matched; the enumerated paths in _GATEWAYS have moved and this "
            "guard is now checking nothing"
        )

    def test_every_enumerated_gateway_module_still_exists(self):
        """A module renamed out from under the list would silently drop from coverage."""
        missing = [
            relative
            for modules in _GATEWAYS.values()
            for relative in modules
            if not (_SRC / relative).is_file()
        ]
        assert missing == [], (
            f"enumerated gateway modules that no longer exist: {missing}. Update _GATEWAYS "
            "deliberately rather than leaving the guard pointed at nothing."
        )

    def test_the_shape_normaliser_does_what_it_claims(self):
        """Pinned because every comparison below depends on it."""
        assert _shape("/schemas/{variant}") == "schemas/*"
        assert _shape("/schemas/{v}/{id}/resolve") == "schemas/*/*/resolve"
        # A hardcoded version is a path PARAMETER from the service's side.
        assert (
            _shape("/schemas/{variant}/{id}/versions/1.0.0/publish")
            == "schemas/*/*/versions/*/publish"
        )
        # A route literal survives.
        assert _shape("/schemas/namespaces/{ns}/config") == "schemas/namespaces/*/config"


@pytest.mark.parametrize(
    ("module", "shape"),
    sorted((module, shape) for module, shapes in _GATEWAY_CALLS.items() for shape in shapes),
)
def test_every_gateway_path_exists_in_the_service(module, shape):
    """The whole point.

    A gateway calling a path the service no longer serves gets a 404 at runtime, from inside a
    module that already treats "the service did not answer" as a degradation — so the call fails
    into a fallback and is logged as an outage. The rename that caused it may be in a different
    domain, in a different pull request, and correct on its own terms.
    """
    assert shape in _SERVICE_PATHS, (
        f"{module} calls `{shape}`, which the Schema Service does not serve.\n"
        f"  service paths: {sorted(_SERVICE_PATHS)}\n"
        "A consumer/service mismatch here is a runtime 404 inside a gateway that degrades "
        "quietly, so it reads as a transient outage rather than a contract break."
    )


def test_the_retired_resolve_by_layer_route_is_not_called():
    """`GET /schemas/segment-schemas/resolve-by-layer` was removed when the `segments`
    module went. Asserted by name because it is the one route that has actually been deleted, and
    a caller of it would be the exact failure this guard exists for."""
    for domain, modules in _GATEWAYS.items():
        for relative in modules:
            path = _SRC / relative
            if not path.is_file():
                continue
            text = path.read_text(encoding="utf-8")
            assert "resolve-by-layer" not in text, (
                f"{domain}/{Path(relative).name} still calls the retired resolve-by-layer "
                "route; segment namespaces resolve through the ordinary namespace routes"
            )


def test_no_gateway_imports_the_schema_package():
    """The reason all of this is HTTP in the first place.

    A Lambda unpacks each function at `/var/task` with no package nesting, so `from schema...`
    or a bare `from domain...` in another domain's gateway is an `ImportError` at **cold
    start** — the worst possible time, because it takes out the whole function rather than one
    call.
    """
    offenders: list[str] = []
    for domain, modules in _GATEWAYS.items():
        for relative in modules:
            path = _SRC / relative
            if not path.is_file():
                continue
            for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                stripped = line.strip()
                if re.match(r"^(from|import)\s+schema\b", stripped):
                    offenders.append(f"{domain}/{Path(relative).name}:{number}")
    assert offenders == [], (
        f"these gateways import the schema package: {offenders}. Cross-domain imports are an "
        "ImportError at cold start; the contract between domains is HTTP."
    )


# ---------------------------------------------------------------------------
# A named hazard: a consumer holding a hardcoded copy of catalog data
# ---------------------------------------------------------------------------


class TestTheHardcodedSeededIdListMatchesTheCatalog:
    """``config/infra/schema_gateway.py`` holds a hardcoded tuple of seeded BLOCK ids.

    This is the catalog-copy hazard in its consumer form: a literal copy of
    catalog data in a different domain, with no mechanism holding the two equal. It has two
    deliberate jobs — pinning **resolve order** (``declared_fields`` dedupes first-wins, so
    whichever block resolves first decides a composed field's displayName, and a DynamoDB index
    must not get to decide that) and acting as a **fallback** when the listing call fails.

    Both jobs make a *stale* list worse than an absent one: the fallback would resolve ids that
    no longer exist — 404s, then the blank picker it was meant to prevent — and the ordering
    claim would silently stop applying.

    **No block id is mirrored any more**: the gateway's
    degraded path resolves each namespace through ``GET /schemas/blocks/by-namespace/{ns}``,
    so the only value to pin is that every namespace named is one the catalog seeds, plus the
    ORDERING claim, which no set comparison can see.
    """

    def test_every_fallback_namespace_is_a_seeded_asset_block(self):
        from domain.catalog import SYSTEM_BLOCKS

        gateway = (_SRC / "config" / "infra" / "schema_gateway.py").read_text(encoding="utf-8")
        match = re.search(
            r"_SEEDED_ASSET_NAMESPACES:\s*tuple\[str, \.\.\.\]\s*=\s*\((.*?)\)",
            gateway,
            re.DOTALL,
        )
        assert match
        declared = set(re.findall(r'"([^"]+)"', match.group(1)))
        seeded = {b.namespace for b in SYSTEM_BLOCKS if str(b.scope) == "asset"}
        assert declared <= seeded, sorted(declared - seeded)

    def test_base_is_resolved_first(self):
        """``descriptive.base`` carries the fields every asset composition includes, so resolving
        it first is what makes its displayName and declared ceiling win the first-wins dedupe.
        Any other order lets a media-specific block define a shared field.
        """
        gateway = (_SRC / "config" / "infra" / "schema_gateway.py").read_text(encoding="utf-8")
        match = re.search(
            r"_SEEDED_ASSET_NAMESPACES:\s*tuple\[str, \.\.\.\]\s*=\s*\((.*?)\)",
            gateway,
            re.DOTALL,
        )
        assert match, "_SEEDED_ASSET_NAMESPACES not found in config/infra/schema_gateway.py"
        declared = tuple(re.findall(r'"([^"]+)"', match.group(1)))
        assert declared[0] == "descriptive.base", (
            f"the first resolved namespace is {declared[0]!r}; `descriptive.base` must be first "
            "or a media-specific block decides a shared field's declaration"
        )

    def test_the_withdrawn_lanes_are_not_in_the_list(self):
        """The other direction. Six segment kinds were withdrawn from the seeded catalog and now
        ship as importable templates; one named here would be resolved on every fallback and 404
        every time. Checked by LANE NAME rather than by V1 id spelling, because the V2 fallback
        holds namespaces and opaque ids — neither of which contains `sch-system-asset-`.
        """
        gateway = (_SRC / "config" / "infra" / "schema_gateway.py").read_text(encoding="utf-8")
        match = re.search(
            r"_SEEDED_ASSET_NAMESPACES:\s*tuple\[str, \.\.\.\]\s*=\s*\((.*?)\)",
            gateway,
            re.DOTALL,
        )
        assert match
        declared = set(re.findall(r'"([^"]+)"', match.group(1)))
        for withdrawn in (
            "structure.shots",
            "structure.scenes",
            "structure.chapters",
            "editorial.highlights",
            "editorial.stories",
            "audio.music.lyrics",
        ):
            assert withdrawn not in declared, (
                f"the gateway names {withdrawn}, which is a withdrawn segment lane shipping as a "
                "tenant-importable template — and a segment lane's fields belong to "
                "segment-search, not the asset projection"
            )
