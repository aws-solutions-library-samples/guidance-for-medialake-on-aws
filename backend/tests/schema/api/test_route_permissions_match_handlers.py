"""`ROUTE_PERMISSIONS` matches the handlers it claims to.

The table's own comment says *"Routes match the actual handlers registered in
api/routes/*.py"*, and it had drifted in **both directions**:

* an entry for `GET /v1/schemas/segment-schemas/resolve-by-layer`, whose `segments.py`
  module no longer exists;
* **no** entry for `GET /v1/schemas/{typedSchema}`, a shipped route whose `POST` twin
  *was* listed.

**Neither was a live 403**, and that is the point rather than a mitigation. Edge
enforcement runs off the authorizer's own coarse wildcard table
(`("GET", "schemas/*")` covers the list route), and this table's lookup is an *exact*
match on a path containing `{typedSchema}` — a literal no request can produce. So it is a
reference table, read by humans and by a handful of tests, with nothing checking its
central claim. That is precisely why it drifted, and why the fix is this guard rather than
the two edits alone.

Matching is done by **AST** over the route modules, so a renamed or deleted module cannot
leave a stale row behind: the row's disappearance is what the test detects.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

from permissions import ROUTE_PERMISSIONS

_ROUTES_DIR = Path(__file__).resolve().parents[3] / "src/schema/api/routes"

_VERBS = {"get", "post", "patch", "put", "delete"}

#: Powertools declares path params as `<name>`; the table spells them `{camelCase}`.
#: The two vocabularies are mapped explicitly rather than transformed, because a
#: mechanical snake→camel rule would silently accept `{schemaId}` where the table says
#: `{id}` and make the comparison agree with itself.
_PARAM_NAMES: dict[str, str] = {
    "typed_schema": "typedSchema",
    "schema_id": "id",
    "version": "v",
    "migration_id": "migId",
    "namespace": "ns",
    # V2 field registry. Spelled `{fieldId}` in the table because that is
    # what the frozen contract spells it — the V2 paths name their own resource
    # (`{fieldId}`, `{blockId}`, `{profileId}`) rather than reusing the bare `{id}` the
    # V1 typed-collection paths use, since a V2 route can carry two record ids at once
    # (`/blocks/{blockId}/versions/{major}`) and `{id}` would be ambiguous the moment it
    # did.
    "field_id": "fieldId",
    "block_id": "blockId",
    # The V2 paths spell it `{major}` where the V1 version paths spell theirs `{v}` — a
    # V1 "version" is a SemVer string ("1.0.0") and a V2 major is an integer, so one
    # name for both would hide a real difference in what the segment accepts.
    "major": "major",
    "axis_id": "axisId",
    "profile_id": "profileId",
    "mount_id": "mountId",
}


def _registered_routes() -> set[str]:
    """Every `@app.<verb>("<path>")` in the route modules, in table spelling."""
    found: set[str] = set()
    for path in sorted(_ROUTES_DIR.glob("*.py")):
        if path.name == "__init__.py":
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            for decorator in node.decorator_list:
                if not isinstance(decorator, ast.Call):
                    continue
                func = decorator.func
                if not isinstance(func, ast.Attribute) or func.attr not in _VERBS:
                    continue
                if not decorator.args or not isinstance(decorator.args[0], ast.Constant):
                    continue
                raw = decorator.args[0].value
                if not isinstance(raw, str):
                    continue
                found.add(f"{func.attr.upper()} /v1{_to_table_spelling(raw)}")
    return found


def _to_table_spelling(route: str) -> str:
    def replace(match: re.Match[str]) -> str:
        name = match.group(1)
        return "{" + _PARAM_NAMES.get(name, name) + "}"

    return re.sub(r"<([a-z_]+)>", replace, route)


@pytest.fixture(scope="module")
def registered() -> set[str]:
    return _registered_routes()


class TestTheGuardIsReadingRealCode:
    """A comparison against an empty set passes and proves nothing."""

    def test_it_finds_a_plausible_number_of_routes(self, registered: set[str]) -> None:
        assert len(registered) >= 15, f"parser drifted; found {sorted(registered)}"

    def test_it_finds_a_known_route(self, registered: set[str]) -> None:
        assert "GET /v1/schemas/capabilities" in registered

    def test_the_param_vocabularies_are_mapped_not_transformed(self) -> None:
        """A mechanical snake→camel rule would accept `{schemaId}` where the table says
        `{id}`, making the comparison agree with itself."""
        assert _PARAM_NAMES["block_id"] == "blockId"
        assert _to_table_spelling("/schemas/blocks/<block_id>/versions/<major>") == (
            "/schemas/blocks/{blockId}/versions/{major}"
        )


class TestNoStaleEntries:
    def test_every_table_entry_names_a_registered_handler(self, registered: set[str]) -> None:
        stale = sorted(set(ROUTE_PERMISSIONS) - registered)
        assert not stale, (
            "ROUTE_PERMISSIONS names routes that no handler registers: "
            f"{stale}. The table's own comment claims it matches the real handlers, so a "
            "stale row makes a reader believe in an endpoint that 404s."
        )

    def test_the_deleted_segment_route_is_gone(self) -> None:
        """The specific stale row that was found. Its module `segments.py` does not
        exist."""
        assert "GET /v1/schemas/segment-schemas/resolve-by-layer" not in ROUTE_PERMISSIONS
        assert not (_ROUTES_DIR / "segments.py").exists()


class TestNoMissingEntries:
    def test_every_registered_handler_has_an_entry(self, registered: set[str]) -> None:
        missing = sorted(registered - set(ROUTE_PERMISSIONS))
        assert not missing, (
            f"handlers with no ROUTE_PERMISSIONS entry: {missing}. The gap is not a live "
            "403 — the authorizer matches its own wildcard table — which is exactly why "
            "it goes unnoticed and needs a test rather than review attention."
        )

    def test_the_block_list_route_is_mapped_alongside_its_post_twin(self) -> None:
        """The shape of the gap that was found, kept on the route that now has it.

        The original pair was `GET`/`POST /v1/schemas/{typedSchema}` — the list route was
        absent while its POST twin was present, which is invisible because the authorizer
        matches its own wildcard table rather than this one. `{typedSchema}` is gone with V1,
        so the same asymmetry is pinned on the collection that replaced it.
        """
        assert ROUTE_PERMISSIONS["GET /v1/schemas/blocks"] == "schemas:read"
        assert ROUTE_PERMISSIONS["POST /v1/schemas/blocks"] == "schemas:create"

    def test_a_read_route_never_maps_to_a_write_permission(self) -> None:
        """The asymmetry that made the gap easy to miss is worth pinning: `GET` and
        `POST` on one path are different permissions, so neither can stand in for the
        other."""
        for route, permission in ROUTE_PERMISSIONS.items():
            if route.startswith("GET "):
                assert permission.endswith(":read"), (route, permission)


class TestEdgeEnforcementIsSeparate:
    """Recorded so the two tables are not later merged on the assumption they agree."""

    def test_the_authorizer_has_its_own_table(self) -> None:
        authorizer = (
            Path(__file__).resolve().parents[3] / "src/auth/custom_authorizer/route_permissions.py"
        )
        assert authorizer.is_file()

    def test_this_tables_lookup_could_never_match_a_real_request(self) -> None:
        """It keys on literals containing `{param}` braces. No request path produces those, so
        this table cannot be the enforcing control however it is written — the authorizer's
        wildcard table is. Demonstrated on a V2 route now that `{typedSchema}` is gone.
        """
        from permissions import get_permission_for_route

        # A real, concrete path: no entry, because every key is the braced template.
        assert get_permission_for_route("GET", "/v1/schemas/blocks/blk-123/config") is None
        # The braced template itself: present, and unreachable by any request.
        assert (
            get_permission_for_route("GET", "/v1/schemas/blocks/{blockId}/config") == "schemas:read"
        )
