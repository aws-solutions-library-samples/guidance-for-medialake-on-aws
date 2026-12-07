"""The profile routes and their repository must agree on the function surface.

This exists because a real 502 shipped: the config repository was trimmed to
authoring-only functions while validate/publish/dependencies still called
``latest_binding_projection``. Nothing failed at import time or in any unit test —
the AttributeError only surfaced when a request hit the route in the deployed
environment.

An attribute the routes call but the repository does not define is exactly the
kind of break that unit tests around each half will never catch, so it gets its
own contract test.
"""

from __future__ import annotations

import ast
import pathlib
import re

import pytest

_ROOT = pathlib.Path(__file__).resolve().parents[3]
_ROUTES = _ROOT / "src" / "config" / "api" / "routes" / "search_profiles.py"
_REPO = _ROOT / "src" / "config" / "infra" / "search_profile_repository.py"


def _module_level_functions(path: pathlib.Path) -> set[str]:
    tree = ast.parse(path.read_text())
    return {
        node.name for node in tree.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    }


def _attributes_called_on(path: pathlib.Path, alias: str) -> set[str]:
    """Every ``alias.<attr>`` referenced in the module."""
    tree = ast.parse(path.read_text())
    found: set[str] = set()
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Attribute)
            and isinstance(node.value, ast.Name)
            and node.value.id == alias
        ):
            found.add(node.attr)
    return found


class TestRepositoryContract:
    def test_every_repository_attribute_the_routes_use_exists(self):
        """The exact failure that produced a 502 on GET .../dependencies."""
        used = _attributes_called_on(_ROUTES, "profile_store")
        defined = _module_level_functions(_REPO)
        missing = sorted(used - defined)
        assert not missing, (
            f"search_profiles.py calls {missing} on the repository, but "
            f"search_profile_repository.py does not define them. This raises "
            f"AttributeError at REQUEST time, not import time — a 502 with no "
            f"failing unit test."
        )

    @pytest.mark.parametrize(
        "name",
        [
            "get_profile",
            "require_profile",
            "list_profiles",
            "put_profile",
            "delete_profile",
            "set_default_profile",
            "get_default_profile_id",
            # Config READS bindings to run the publish gate; it never writes them.
            "get_binding_projection",
            "latest_binding_projection",
        ],
    )
    def test_expected_function_is_present(self, name):
        assert name in _module_level_functions(_REPO), f"{name} missing from the repository"

    def test_the_publish_gate_validates_against_the_live_projection(self):
        """Config's projection ids must equal the ones Search resolves against.

        They did not. The history ran both ways, which is why this is asserted
        rather than reviewed: Config once named ``asset-search`` while the unified
        ``content-search`` projection was live, and then ``content-search`` was
        itself retired in favour of three per-kind projections — ``asset-search``,
        ``segment-search``, ``entity-search`` — so the once-wrong name became the
        right one again. In either direction the seed deletes the binding row the
        stale name points at, so the lookup returns nothing, ``EMPTY_PROJECTION``
        reports every field as unbound, and publishing ANY profile — including a
        correct one — comes back ``blocked`` with ``projectionBindingMissing`` per
        field.

        There is nothing to raise here: an absent projection is legitimate for a
        tenant whose bindings are not activated yet, so the wrong name cannot fail
        loudly. It can only be caught by asserting the two services agree, which is
        what this does — against whatever ``content_kinds`` currently declares, so
        the next rename is caught too. Compared as source text because Config is
        forbidden from importing the Search domain.
        """
        content_kinds = (_ROOT / "src" / "search" / "infra" / "content_kinds.py").read_text()
        authoritative = re.findall(
            r'^PROJECTION_(?:ASSET|SEGMENT|ENTITY)\s*=\s*"([^"]+)"', content_kinds, re.M
        )
        assert len(authoritative) == 3, (
            f"expected three per-kind channels in content_kinds, found "
            f"{authoritative} — did the projection set change?"
        )

        routes = _ROUTES.read_text()
        used = set(re.findall(r'"(asset|segment|entity)"', routes))
        assert used == set(authoritative), (
            f"the publish gate knows projections {sorted(used)}, but Search resolves "
            f"bindings against {sorted(authoritative)} — a profile validated against a "
            f"projection nobody queries blocks on every field"
        )

        # And it must pick the same ONE the query path searches, or the gate validates
        # a profile against bindings that will never serve it.
        assert "_PROJECTION_ORDER: tuple[str, ...] = (" in routes
        order = re.search(r"_PROJECTION_ORDER: tuple\[str, \.\.\.\] = \(([^)]*)\)", routes)
        assert order
        assert re.findall(r'"([^"]+)"', order.group(1)) == authoritative, (
            "Config resolves targets in a different order than Search, so the two can "
            "pick different projections for one profile"
        )

    def test_config_never_mints_a_binding_revision(self):
        """Config may PROJECT a revision it received; it must never invent one.

        This test previously forbade `put_binding_projection` outright, on the reasoning that
        "a writer here would make Config a second source of truth". The narrower invariant is
        the one that actually protects that: **Config must not decide what revision exists.**

        Two facts make the outright ban untenable. Config's table already holds a projected
        binding copy — the deploy-time seed custom resource writes BOTH stores — and Config's
        own field catalog and publish gate read that copy. With no writer, the copy is frozen at
        whatever the seeder wrote, so a field bound after deploy is invisible to authoring: the
        picker cannot offer it, and had an author typed the id by hand the gate would have had
        no capability entry to check it against.

        So a projection consumer is allowed (it writes only what `ProjectionRevisionActivated`
        carries, exactly as Search's own projector does), and minting is not. Enforced by
        asserting Config never derives a revision number: no `revision + 1`, and no read of the
        latest revision feeding a write.
        """
        source = _REPO.read_text()
        assert "put_binding_projection" in _module_level_functions(_REPO), (
            "Config needs a projection writer or its authoring copy is frozen at deploy"
        )
        for minting in ("revision + 1", "revision+1", "max(revision", "revision = revision"):
            assert minting not in source, (
                f"{minting!r} in Config's repository means Config is deciding which revision "
                "exists, which is what makes it a second source of truth"
            )


class TestDomainBoundary:
    def test_config_routes_never_import_the_search_domain(self):
        """A cross-domain import is forbidden; the contract between the services
        is the event payload, not a shared Python module."""
        source = _ROUTES.read_text()
        for forbidden in ("from domain.profile import", "from domain.field_binding import"):
            assert forbidden not in source, (
                f"{forbidden} is a search-domain module; config must use its own "
                "domain.search_profile / domain.search_binding copies"
            )

    def test_config_repository_uses_the_config_table(self):
        source = _REPO.read_text()
        assert 'CONFIG_TABLE_ENV_VAR = "CONFIG_TABLE_NAME"' in source
        # Reaching into the search-owned table would cross the domain boundary.
        assert '"SEARCH_CONFIG_TABLE_NAME"' not in source


class TestEventPublishing:
    """`publish_event` takes an event DATACLASS, not kwargs.

    Calling it with `source=`/`detail_type=`/`detail=` raises TypeError at request
    time — a 502 with no import error and no failing unit test. That shipped once.
    """

    def test_publish_event_is_called_with_a_dataclass(self):
        source = _ROUTES.read_text()
        for forbidden in ("source=EventSources", "detail_type=EventTypes"):
            assert forbidden not in source, (
                f"publish_event({forbidden}...) is the kwargs form; it takes an "
                "event dataclass and raises TypeError at request time"
            )

    def test_every_profile_event_dataclass_exists(self):
        events_module = _ROOT / "src" / "config" / "domain" / "events.py"
        defined = {
            node.name
            for node in ast.parse(events_module.read_text()).body
            if isinstance(node, ast.ClassDef)
        }
        for name in (
            "SearchProfilePublished",
            "SearchProfileDegraded",
            "SearchProfileBlocked",
            "SearchProfileArchived",
            "SearchProfileDeleted",
            "SearchDefaultProfileChanged",
        ):
            assert name in defined, f"{name} missing from the config domain events"

    def test_event_detail_types_match_the_shared_registry(self):
        """A drift makes the EventBridge rule match nothing — silently."""
        import re

        events_module = (_ROOT / "src" / "config" / "domain" / "events.py").read_text()
        registry = (
            _ROOT.parent
            / "layers"
            / "shared-utilities"
            / "python"
            / "shared_utilities"
            / "event_constants.py"
        ).read_text()
        published = re.findall(r'detail_type: str = field\(default="(Search[^"]+)"', events_module)
        assert published, "no Search* detail-types found to check"
        for detail_type in published:
            assert f'"{detail_type}"' in registry, (
                f"{detail_type} is published but absent from the shared registry"
            )


class TestBindableFieldCatalog:
    """The editor's option source must be the PROJECTION, not a profile.

    Sourcing the pickers from `dependencies` was circular: that route iterates a
    profile's OWN `keyword_fields` / `facets` / `sorts` / `suggest_field_ids`, so a
    new profile yields an empty picker and an existing one can only re-offer what
    it already binds. The failure is invisible when editing a populated profile.
    """

    def test_the_catalog_route_exists(self):
        source = _ROUTES.read_text()
        assert '@app.get("/config/settings/search/fields")' in source

    def test_the_catalog_iterates_the_projection_not_a_profile(self):
        """The whole point: options come from every activated binding.

        This assertion used to require the literal string ``bindings.bindings.items()``,
        which PINNED A BUG: `_bindings_for` returns a `BindingSet`, which has no
        `bindings` attribute, so that exact read raised `AttributeError` and this route
        500'd on every call. The intent was always "iterate every activated binding" —
        it is now expressed as iterating the SET's projections, which is what that means
        now.
        """
        source = _ROUTES.read_text()
        start = source.index("def list_bindable_fields")
        end = source.index("def list_search_profiles")
        body = source[start:end]
        # Reads every projection's activated bindings, through the SET's own method...
        #
        # `all_bindings()` and not `bindings.bindings` — the latter is an attribute
        # `BindingSet` has never had (it replaced a single `BindingProjection`), so this
        # route and the publish gate's capability ceiling both answered 500. Four call
        # sites made that mistake independently, which is why the merge rule now lives on
        # the type instead of being re-derived per caller. The intent this test pins is
        # unchanged: options come from every activated binding, across projections.
        assert "all_bindings()" in body
        # ...never off the set itself.
        assert "bindings.bindings" not in body
        # ...and never narrows to one profile's own field lists.
        for circular in ("profile.keyword_fields", "profile.facets", "profile.sorts"):
            assert circular not in body, (
                f"{circular} makes the catalog circular — it would only ever offer "
                "fields the profile already binds"
            )

    def test_the_catalog_reports_per_operation_physical_fields(self):
        """A single physical value would mislabel at least one picker: `title`
        serves keyword while `title.keyword` serves sort."""
        source = _ROUTES.read_text()
        start = source.index("def list_bindable_fields")
        end = source.index("def list_search_profiles")
        body = source[start:end]
        assert '"physicalFields"' in body
        for flag in (
            '"keywordEligible"',
            '"facetEligible"',
            '"sortable"',
            '"suggestEligible"',
            '"filterEligible"',
        ):
            assert flag in body, f"{flag} missing — the editor scopes pickers by it"

    def test_the_catalog_route_is_permissioned(self):
        """A read of projection metadata still needs search:read."""
        import pathlib

        perms = (
            _ROOT.parent / "backend" / "src" / "auth" / "custom_authorizer" / "route_permissions.py"
        )
        if not perms.exists():  # layout guard — the file moved
            perms = pathlib.Path(
                _ROOT / "src" / "auth" / "custom_authorizer" / "route_permissions.py"
            )
        text = perms.read_text()
        assert '("GET", "config/settings/search/fields"): "search:read"' in text


class TestSchemaSourcedCatalog:
    """The catalog must offer Schema's DECLARED fields, not just bound ones.

    On a freshly seeded tenant the projection binds 6 fields while Schema declares
    33. Offering only the bound 6 means an author can
    never reach `Duration`, `Codec`, `Camera Make` or any other declared field —
    the editor can only re-describe the seed.
    """

    def test_the_catalog_resolves_schema_declared_fields(self):
        source = _ROUTES.read_text()
        start = source.index("def list_bindable_fields")
        end = source.index("def list_search_profiles")
        body = source[start:end]
        assert "schema_gateway.declared_fields" in body
        # Declared-but-unbound fields must be APPENDED, not dropped.
        assert 'if d["fieldId"] not in bound_ids' in body

    def test_eligibility_is_the_intersection_of_declared_and_bound(self):
        """A field Schema declares facetable but no revision bound cannot
        aggregate yet — presenting it as usable reproduces the empty-facet bug."""
        source = _ROUTES.read_text()
        start = source.index("def list_bindable_fields")
        end = source.index("def list_search_profiles")
        body = source[start:end]
        for line in (
            "declared_keyword and Operation.KEYWORD in ops",
            "declared_facet and Operation.FACET in ops",
            "declared_sort and Operation.SORT in ops",
        ):
            assert line in body, f"missing intersection: {line}"
        # And the declared ceiling is reported separately, so the UI can say
        # "declared but not bound" instead of hiding the field.
        assert '"declaredCeiling"' in body

    def test_schema_unavailability_is_surfaced_not_silent(self):
        """A short catalog must not look complete when Schema simply did not
        answer."""
        source = _ROUTES.read_text()
        assert '"schemaAvailable": schema_available' in source

    def test_index_native_fields_take_their_ceiling_from_the_binding(self):
        """assetType/status/format/createdAt have no Schema entry, so for them the
        BINDING is the authority — not an all-permissive default.

        Defaulting them to all-true put `Asset Type` and `Format` in the KEYWORD
        picker (visibility follows the declared ceiling) even though both are bare
        keywords with no keyword binding, so an author could select a "searchable"
        field that can never match text.
        """
        source = _ROUTES.read_text()
        start = source.index("def list_bindable_fields")
        end = source.index("def list_search_profiles")
        body = source[start:end]
        assert "declared_keyword = declared_facet = True" not in body, (
            "an all-permissive default resurfaces the keyword-picker bug"
        )
        assert "declared_keyword = Operation.KEYWORD in ops" in body


class TestSchemaGatewayIsConfigTimeOnly:
    """No synchronous cross-domain call on the SEARCH path.

    Config may call Schema while authoring a profile. The search query path must
    resolve from Search's own event-fed projection, so a Schema outage degrades
    authoring and never search.
    """

    def test_the_search_domain_never_imports_a_schema_gateway(self):
        search_src = _ROOT / "src" / "search"
        offenders = []
        for path in search_src.rglob("*.py"):
            if "__pycache__" in str(path):
                continue
            text = path.read_text()
            if "schema_gateway" in text or "SCHEMA_SERVICE_ENDPOINT" in text:
                offenders.append(str(path.relative_to(search_src)))
        assert not offenders, f"the search domain must not call Schema synchronously: {offenders}"

    def test_the_gateway_degrades_instead_of_raising(self):
        gateway = _ROOT / "src" / "config" / "infra" / "schema_gateway.py"
        text = gateway.read_text()
        # A dependency failure returns None so the catalog falls back to bound
        # fields; raising would 500 the whole editor.
        assert "return None" in text
        assert "except Exception" in text

    def test_the_gateway_bounds_its_cache(self):
        """Compiled schemas change on a new MINOR under the same major, so an
        infinite cache serves stale field sets until the sandbox recycles."""
        text = (_ROOT / "src" / "config" / "infra" / "schema_gateway.py").read_text()
        assert "_CACHE_TTL_SECONDS" in text


class TestBindingSetContract:
    """Every attribute the routes read off a `_bindings_for(...)` result must exist on it.

    The same shape of break has shipped THREE times: `_bindings_for` returns a
    `BindingSet` (every projection), while the per-projection `BindingProjection` has
    `.resolve`, `.get` and `.bindings`. Calling those on the set is an AttributeError at
    request time — a 502 on GET .../dependencies, then on validate/publish — that no
    unit test around either half catches.
    """

    @staticmethod
    def _attrs_used_on_binding_sets() -> dict[str, set[str]]:
        tree = ast.parse(_ROUTES.read_text())
        used: dict[str, set[str]] = {}
        for fn in ast.walk(tree):
            if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            names = {
                target.id
                for node in ast.walk(fn)
                if isinstance(node, ast.Assign)
                and isinstance(node.value, ast.Call)
                and isinstance(node.value.func, ast.Name)
                and node.value.func.id == "_bindings_for"
                for target in node.targets
                if isinstance(target, ast.Name)
            }
            for node in ast.walk(fn):
                if (
                    isinstance(node, ast.Attribute)
                    and isinstance(node.value, ast.Name)
                    and node.value.id in names
                ):
                    used.setdefault(fn.name, set()).add(node.attr)
        return used

    def test_the_guard_sees_the_routes_that_use_binding_sets(self):
        # A guard that matched nothing would pass forever.
        assert "profile_dependencies" in self._attrs_used_on_binding_sets()

    def test_every_attribute_exists_on_binding_set(self):
        import dataclasses

        from domain.search_binding import BindingSet

        # Instance fields (`by_projection`) are members too; `hasattr` on the class misses them.
        fields = (
            {f.name for f in dataclasses.fields(BindingSet)}
            if dataclasses.is_dataclass(BindingSet)
            else set()
        )
        missing = {
            fn: sorted(a for a in attrs if not hasattr(BindingSet, a) and a not in fields)
            for fn, attrs in self._attrs_used_on_binding_sets().items()
        }
        missing = {fn: attrs for fn, attrs in missing.items() if attrs}
        assert not missing, (
            f"routes call {missing} on a BindingSet, which does not define them — an "
            f"AttributeError (502) at request time. Use resolve_any / binding_for / "
            f"all_bindings / of(projection)."
        )
