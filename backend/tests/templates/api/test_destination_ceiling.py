"""Every destination call the import engine makes must be inside its ceiling.

The engine reaches other domains through their **public routes**, so each
call is gated twice: by the shared authorizer's route table
(``route_permissions.py``) and by the ``templates-service`` capability ceiling
seeded in the service registry. Nothing checked that those three artifacts —
the destination specs, the route table, and the ceiling — agree.

They did not, three times, and every failure was silent until a real import ran:

* ``pipelines:execute`` was missing, so activation (``POST /pipelines/{id}/deploy``)
  was refused and **every** imported pipeline landed ``created_inactive``;
* ``schemas:create`` was missing, so every schema-kind import failed FORBIDDEN —
  which is every package carrying a schema, including the shipped Sports Review
  Suite;
* ``agents:delete`` was missing, so a rollback could never remove an imported
  agent (recorded as a refusal, leaving the resource orphaned).

This test is the structural version of that check: it walks the real
``DESTINATION_SPECS``, resolves each path through the real route table, and
asserts the resulting permission is granted by the ceiling — using the platform's
own matcher, so ``pipelines:*`` would satisfy ``pipelines:create``.

The ceiling is asserted against ``_INSTALLER_PERMISSIONS`` (the hydration
installer's frozen set), which mirrors the CDK registry entry by design; the
existing infra test holds the two identical.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

_src = str(Path(__file__).resolve().parents[3] / "src")
if _src not in sys.path:
    sys.path.insert(0, _src)


def _route_table() -> dict:
    from auth.custom_authorizer.route_permissions import ROUTE_PERMISSIONS

    return ROUTE_PERMISSIONS


def _required_permission(method: str, path: str) -> str | None:
    """Resolve a concrete path through the real route table, or None if absent."""
    from auth.custom_authorizer.route_permissions import get_required_permission

    result = get_required_permission(method, path)
    return None if result in (None, "NOT_FOUND") else result


def _ceiling() -> tuple[str, ...]:
    from templates.api.routes.hydration import _INSTALLER_PERMISSIONS

    return _INSTALLER_PERMISSIONS


def _specs() -> dict:
    from templates.infra.destinations import DESTINATION_SPECS

    return DESTINATION_SPECS


def _concrete(path_template: str, variant: str = "") -> str:
    """Fill a spec path template with placeholder values and drop the leading slash.

    ``version`` is filled too: a schema's ``update_activate_path`` carries the version
    the update just minted, and the route table matches on path *shape*, so any concrete
    value resolves the same entry.
    """
    return path_template.format(runtime_id="rid", variant=variant, version="1.0.0").lstrip("/")


def _route_path(concrete: str) -> str:
    """The part of a concrete destination path the ROUTE TABLE matches on.

    A spec path may carry a query string — ``entity-views`` appends
    ``?scope=platform`` to its bodyless lifecycle routes, because
    publish/archive/get take no definition and so derive their partition from the
    selector. API Gateway routes on the resource path and hands the authorizer
    ``resource``/``path`` with no query string, so the table is keyed on the path
    alone and looking a query up in it would report every such route as unmapped —
    i.e. "denied for every caller", which is exactly the false alarm this split
    prevents.

    The query is not thereby unverified: that the selector survives ``spec.route()``
    and reaches the SIGNED request is asserted in
    ``tests/templates/test_entity_view_destination.py``, which is where it belongs —
    a dropped selector is a wire-level defect, not a permissions one.
    """
    return concrete.split("?", 1)[0]


def _variants_for(kind_variants: dict, spec) -> list[str]:
    """Every variant a destination's routes can be addressed with, or [""] if none.

    A destination that takes a variant is only as reachable as its LEAST reachable
    variant, so the ceiling has to be checked against all of them — a route table
    entry that happened to cover `segment-schemas` and not `entity-types` would
    otherwise pass here and 403 in production for six of seven schema types.
    """
    if not spec.requires_variant:
        return [""]
    return sorted({v for variants in kind_variants.values() for v in variants})


def _calls() -> list[tuple[str, str, str]]:
    """Every (destination, method, concrete_path) the engine can issue."""
    from templates.domain.import_plan import VARIANTS_BY_KIND

    out: list[tuple[str, str, str]] = []
    for name, spec in _specs().items():
        for variant in _variants_for(dict(VARIANTS_BY_KIND), spec):
            label = f"{name}[{variant}]" if variant else name
            out.append((label, "POST", _concrete(spec.create_path, variant)))
            if spec.activate_path:
                # Activation travels as the spec's declared verb — a lifecycle POST
                # for a publish, a PUT/PATCH for a default-version pointer write
                # (agents/skills under the agents API). Hardcoding POST here reported those two as
                # unmapped, because the route table keys default-version on PUT.
                out.append((label, spec.activate_method, _concrete(spec.activate_path, variant)))
            if spec.delete_path:
                # Removal travels as the spec's declared method — a literal DELETE
                # everywhere except schemas, whose removal is the deprecate POST.
                out.append((label, spec.delete_method, _concrete(spec.delete_path, variant)))
            # Removal that lists versions first (schemas), and the restore a reinstall
            # runs on an archived resource before republishing onto it (prompts).
            if spec.delete_versions_path:
                out.append((label, "GET", _concrete(spec.delete_versions_path, variant)))
            if spec.revive_path:
                out.append((label, "POST", _concrete(spec.revive_path, variant)))
            # The UPDATE write, and its own activation where the destination has one.
            #
            # Omitted when this test was written, because the update planner did not
            # exist — and that omission is precisely why the same class of bug the
            # docstring above lists three times happened a fourth: `prompts:update` was
            # missing from the ceiling, so every prompt update failed
            # `FORBIDDEN / Access denied` at the destination, and no test here caught it.
            #
            # `agents:edit` was missing for the same reason and had not been observed at
            # all: every agent in the shipped catalog has so far reconciled `unchanged`,
            # so nothing had ever tried to PATCH one.
            if spec.update_path:
                out.append((label, spec.update_method, _concrete(spec.update_path, variant)))
            if spec.post_update_activate:
                # `None` reuses `activate_path` — the same fallback `activate_after_update`
                # applies, so checking only the explicit override would leave the reused
                # case unverified. The verb is the spec's `activate_method`, because an
                # update's activation is the same pointer write as the create's.
                update_activate = spec.update_activate_path or spec.activate_path
                if update_activate:
                    out.append((label, spec.activate_method, _concrete(update_activate, variant)))
            # The observe() read that gates the modification check and records the
            # import's modification baseline. **The path choice must mirror `observe()`**:
            # it GETs `item_path or delete_path`, so checking only the explicit
            # `item_path` left five of six destinations' reads unverified — and an
            # ungranted read does not fail loudly, it returns None, which the gate reads
            # as "no signal" and silently retains everything.
            read_path = spec.item_path or spec.delete_path
            if read_path:
                out.append((label, "GET", _concrete(read_path, variant)))
    return out


class TestEveryDestinationCallIsGatedAndCeilinged:
    def test_the_ceiling_grants_every_call_the_engine_makes(self) -> None:
        from shared_utilities.permissions import permission_granted

        ceiling = set(_ceiling())
        missing: list[str] = []
        for destination, method, path in _calls():
            required = _required_permission(method, _route_path(path))
            if required is None:
                continue  # covered by its own test below
            if not permission_granted(ceiling, required):
                missing.append(f"{destination}: {method} /{path} needs {required}")

        assert missing == [], (
            "the templates-service ceiling does not grant these destination calls — "
            "each one fails FORBIDDEN at runtime, not at build: " + "; ".join(missing)
        )

    def test_the_ceiling_grants_the_agents_domain_owner_check(self) -> None:
        """Creating a tenant agent needs agents:manage inside the agents domain.

        The route only asks for agents:create, so the route-table check above
        passes without it; the registry's owner check then refuses the import
        with "tenant agent needs agents:manage".
        """
        from shared_utilities.permissions import permission_granted

        assert permission_granted(set(_ceiling()), "agents:manage")

    def test_every_call_resolves_to_a_route_the_table_knows(self) -> None:
        """An unmapped route is DENIED for everyone (fail-closed), so a spec path
        the table does not know is unreachable by anybody — including its owner."""
        unmapped = [
            f"{destination}: {method} /{path}"
            for destination, method, path in _calls()
            if _required_permission(method, _route_path(path)) is None
        ]
        assert unmapped == [], (
            "these destination paths have no route-permission mapping and are "
            "therefore denied for every caller: " + "; ".join(unmapped)
        )

    @pytest.mark.parametrize(
        ("method", "path", "expected"),
        [
            ("POST", "pipelines", "pipelines:create"),
            # The activation call whose absence from the ceiling left every
            # imported pipeline created_inactive.
            ("POST", "pipelines/rid/deploy", "pipelines:execute"),
            ("DELETE", "pipelines/rid", "pipelines:delete"),
            ("POST", "schemas/blocks", "schemas:create"),
            # The SEED hop — a block is a container, so its fields land in a second create call
            # and that call needs its own grant. Under V1 this route did not exist and the
            # ceiling had nothing to cover here.
            ("POST", "schemas/blocks/rid/versions", "schemas:create"),
            # Activation publishes the seeded first major. Removal is deprecate — the Schema
            # service has no DELETE. These now map to their OWN actions
            # rather than both to `schemas:update`: V1 covered them with a
            # `schemas/*/*/...` wildcard, and deleting it revealed that publish and deprecate
            # are distinct lifecycle transitions the table already named separately.
            ("POST", "schemas/blocks/rid/versions/1/publish", "schemas:publish"),
            ("POST", "schemas/blocks/rid/versions/1/deprecate", "schemas:deprecate"),
            ("POST", "schemas/blocks/rid/versions/2/deprecate", "schemas:deprecate"),
            ("GET", "schemas/blocks/rid", "schemas:read"),
            # Removal lists the block's majors to deprecate every active one.
            ("GET", "schemas/blocks/rid/versions", "schemas:read"),
            ("POST", "agents", "agents:create"),
            ("DELETE", "agents/rid", "agents:delete"),
            # The agent create→publish→activate sequence and its republish
            # update. Publish and set-default both map to agents:edit.
            ("POST", "agents/rid/versions", "agents:edit"),
            ("PUT", "agents/rid/default-version", "agents:edit"),
            ("POST", "agents/skills", "skills:create"),
            # The skill create→publish→set-default sequence. Publish and the default
            # PATCH both map to skills:edit.
            ("POST", "agents/skills/rid/versions", "skills:edit"),
            ("PATCH", "agents/skills/rid", "skills:edit"),
            ("DELETE", "agents/skills/rid", "skills:delete"),
        ],
    )
    def test_the_route_table_maps_the_spellings_this_ceiling_assumes(
        self, method: str, path: str, expected: str
    ) -> None:
        """Pins the exact spellings. A rename on either side is a silent
        production authorization gap otherwise — the `agents:create` vs
        `skills:create` mix-up once was exactly this."""
        assert _required_permission(method, path) == expected

    def test_the_schema_removal_rides_the_deprecate_lifecycle_not_a_delete(self) -> None:
        """The Schema service still has no DELETE route ( — no
        destructive deletes); the engine's removal is the deprecate POST. If a
        DELETE route ever appears, revisit the schemas spec: a literal DELETE
        may then be the more faithful removal."""
        from templates.infra.destinations import DESTINATION_SPECS

        assert _required_permission("DELETE", "schemas/blocks/rid/versions/1") is None, (
            "the Schema service now maps a DELETE route — consider moving the "
            "schemas spec's removal from the deprecate POST to the literal DELETE"
        )
        spec = DESTINATION_SPECS["schemas"]
        assert spec.delete_method == "POST"
        assert spec.delete_path.endswith("/deprecate")
        # **No body.** V1 sent `gracePeriodDays: 0` to mean "archive now". V2 deprecation is
        # immediate by construction and its request forbids extras, so the old body is a 400 —
        # every removal would fail while looking like a destination error.
        assert spec.delete_body is None

    def test_the_schema_activate_path_publishes_the_major_the_service_mints(self) -> None:
        """The activation path hardcodes the block's first MAJOR into a URL.

        Sound, because a V2 block's first major is derived and not caller-influenceable: the
        create-version route computes ``block.latest_major + 1`` and a freshly created block has
        ``latest_major = 0``. But it is an assumption about another domain baked into a string,
        so the value is read from that domain's own record rather than restated here — if the
        counter ever starts somewhere else this fails instead of every schema activation
        404-ing in production.

        The retired schema model read an initial-version constant and checked that schema
        creation used it rather than a literal. Blocks need no such pairing: there is no
        constant to drift from, because the major is DERIVED from the counter — so
        what is asserted instead is that the derivation's starting point is what the URL assumes.

        Read via AST rather than imported because this suite aliases bare ``domain`` to
        ``templates.domain``, so the schema package cannot be imported here.
        """
        import ast

        from templates.infra.destinations import DESTINATION_SPECS

        records = (
            Path(__file__).resolve().parents[3] / "src" / "schema" / "domain" / "records.py"
        ).read_text(encoding="utf-8")

        initial_major = None
        for node in ast.walk(ast.parse(records)):
            if isinstance(node, ast.AnnAssign):
                target = node.target
                if (
                    isinstance(target, ast.Name)
                    and target.id == "latest_major"
                    and isinstance(node.value, ast.Constant)
                ):
                    initial_major = node.value.value
                    break

        assert initial_major is not None, (
            "could not read `latest_major`'s initial value from the Block record"
        )
        first_major = initial_major + 1
        assert f"/versions/{first_major}/publish" in (
            DESTINATION_SPECS["schemas"].activate_path or ""
        ), (
            f"a new block starts at latest_major={initial_major}, so its first major is "
            f"{first_major}, but the schemas activate_path publishes a different one — every "
            "imported schema would 404 on activation"
        )
        assert "1.0.0" not in (DESTINATION_SPECS["schemas"].activate_path or ""), (
            "the activate path carries a DOTTED version. V2 majors are integers; a dotted one "
            "implies a resolution step that does not exist and the route 404s."
        )
