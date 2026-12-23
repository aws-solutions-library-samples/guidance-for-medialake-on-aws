"""A write to a seeded record emits a SYSTEM-scoped event (catalog consistency).

System records live in the shared ``SYSTEM#SCHEMAS`` partition and their content
is embedded in EVERY tenant's capabilities projection. Scoping their events to
the acting admin's tenant rebuilt only that admin's document, so the catalog and
every other tenant diverged silently — and because the SYSTEM projection never
moved, the catalog stamp the stored projection carried
could not detect the drift either.

Observed live: a platform-plane presentation edit left tenant ``default``
serving the edited value while the definition had already been restored, with
matching stamps on both sides.

The invariant these tests pin: the event's tenancy follows the RECORD, not the
caller. Authority to make the write is a separate concern (still
``require_platform_schema_authority``).
"""

from __future__ import annotations

import ast
import json
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from domain.records import Block, BlockFieldReference, BlockVersion, Capability, Field
from domain.vocabulary import BlockStatus, Origin, Plane, VersionStatus

from schema.api.permissions import read_tenant_for_record

SYSTEM = "SYSTEM"
CALLER = "default"
_BLOCK = "blk-3f2504e0-4f89-41d3-9a0c-0305e82c3301"
_FIELD = "fld-9f2504e0-4f89-41d3-9a0c-0305e82c3302"


class _Definition:
    def __init__(self, origin: str) -> None:
        self.origin = origin


class TestReadTenantForRecord:
    def test_a_seeded_record_is_system_scoped(self):
        assert read_tenant_for_record(_Definition("system"), CALLER) == SYSTEM

    def test_a_tenant_record_keeps_the_caller_tenancy(self):
        assert read_tenant_for_record(_Definition("tenant"), CALLER) == CALLER

    def test_an_absent_origin_is_treated_as_tenant_owned(self):
        """Deny-by-default would be wrong here: mis-scoping a tenant record to
        SYSTEM would leak it into the shared catalog partition's projection."""

        class NoOrigin:
            pass

        assert read_tenant_for_record(NoOrigin(), CALLER) == CALLER
        assert read_tenant_for_record(None, CALLER) == CALLER


_ROUTES = Path(__file__).resolve().parents[3] / "src" / "schema" / "api" / "routes"

#: Every lifecycle event the V2 block routes emit. The old guard grepped for V1 names
#: (`SchemaDeprecated(`, ...) that no route constructs any more, so it passed vacuously.
_BLOCK_EVENTS = {
    "BlockVersionPublished",
    "BlockVersionDeprecated",
    "BlockVersionArchived",
    "BlockDeprecated",
    "BlockArchived",
    "BlockPresentationUpdated",
}


def _emissions(module: str) -> list[tuple[str, ast.expr | None]]:
    """``(constructor, tenant_id expression)`` for every Block* event built in ``module``.

    ``event_cls(...)`` is the status-transition announcer's dynamic constructor
    (BlockDeprecated / BlockArchived) and is included under that name.
    """
    tree = ast.parse((_ROUTES / f"{module}.py").read_text(encoding="utf-8"))
    found: list[tuple[str, ast.expr | None]] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Name):
            continue
        if node.func.id in _BLOCK_EVENTS or node.func.id == "event_cls":
            tenant = next((k.value for k in node.keywords if k.arg == "tenant_id"), None)
            found.append((node.func.id, tenant))
    return found


def _published_event_tenants(module: str) -> list[ast.expr]:
    tree = ast.parse((_ROUTES / f"{module}.py").read_text(encoding="utf-8"))
    return [
        node.args[0]
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "_published_event"
        and node.args
    ]


class TestEveryBlockEventCarriesTheWriteTenant:
    """A lifecycle event names the partition the write LANDED in, never the caller's.

    A platform admin editing a seeded block writes to SYSTEM; an event naming the admin's own
    tenant points every consumer (type catalog, search mapping fan-out, templates lineage) at
    a partition that holds no such block.
    """

    def test_the_guard_sees_every_emitter(self):
        """Non-vacuous: the scan must actually find the constructors it is checking."""
        names = {name for module in ("blocks", "block_versions") for name, _ in _emissions(module)}
        assert {
            "BlockVersionPublished",
            "BlockVersionDeprecated",
            "BlockVersionArchived",
            "BlockPresentationUpdated",
            "event_cls",
        } <= names

    @pytest.mark.parametrize("module", ["blocks", "block_versions"])
    def test_no_block_event_is_built_with_the_callers_tenant(self, module):
        offenders = [
            name
            for name, tenant in _emissions(module)
            if tenant is None or ast.unparse(tenant) == "context.tenant_id"
        ]
        assert offenders == [], (
            f"{module}.py builds {offenders} with the caller's tenant (or none); pass the "
            "tenant the write landed in (_write_tenant)"
        )

    def test_the_publish_event_is_never_built_with_the_callers_tenant(self):
        tenants = [ast.unparse(t) for t in _published_event_tenants("block_versions")]
        assert tenants, "the publish event is built somewhere"
        assert "context.tenant_id" not in tenants


def _platform_context(module: str):
    ctx = MagicMock()
    ctx.tenant_id = CALLER
    ctx.user_id = "u-platform"
    ctx.has_permission.return_value = True
    return patch(f"api.routes.{module}.get_current_context", return_value=ctx)


def _system_block(status: BlockStatus = BlockStatus.ACTIVE) -> Block:
    return Block(
        block_id=_BLOCK,
        namespace="technical.video",
        plane=Plane.ASSET,
        origin=Origin.SYSTEM,
        owner_tenant_id=None,
        status=status,
        latest_major=1,
    )


def _resolve(method: str, path: str, body: dict | None = None) -> int:
    from api.app import app

    event = {
        "httpMethod": method,
        "path": path,
        "resource": path,
        # `If-Match: *` satisfies the required precondition on the block PATCH; these tests
        # are about which partition the announcement names, not about the precondition.
        "headers": {"Content-Type": "application/json", "If-Match": "*"},
        "queryStringParameters": {},
        "pathParameters": None,
        "body": json.dumps(body) if body is not None else None,
        "isBase64Encoded": False,
        "requestContext": {
            "stage": "test",
            "requestId": "req-1",
            "identity": {"sourceIp": "127.0.0.1"},
            "httpMethod": method,
            "path": path,
            "resourcePath": path,
        },
        "stageVariables": None,
    }
    return app.resolve(event, MagicMock()).get("statusCode", 200)


class TestAPlatformEditOfASystemBlockAnnouncesSystem:
    """Behavioural half: drive the routes as a platform admin of tenant `default` against a
    SYSTEM-origin block and read the tenant off the published event."""

    def _version(self, status: VersionStatus) -> BlockVersion:
        return BlockVersion(
            block_id=_BLOCK,
            major=1,
            status=status,
            fields=[BlockFieldReference(field_id=_FIELD, name="title")],
        )

    def test_deprecating_a_major(self):
        with (
            _platform_context("block_versions"),
            patch("api.routes.block_versions._repository.get_block", return_value=_system_block()),
            patch(
                "api.routes.block_versions._repository.get_block_version",
                return_value=self._version(VersionStatus.ACTIVE),
            ),
            patch(
                "api.routes.block_versions._repository.put_block_version",
                side_effect=lambda t, v, **_k: v,
            ) as put,
            patch("api.routes.block_versions.record_event") as publish,
        ):
            status = _resolve("POST", f"/schemas/blocks/{_BLOCK}/versions/1/deprecate")
        assert status == 200
        assert put.call_args.args[0] == SYSTEM
        assert publish.call_args.args[0].tenant_id == SYSTEM

    def test_archiving_a_major(self):
        with (
            _platform_context("block_versions"),
            patch("api.routes.block_versions._repository.get_block", return_value=_system_block()),
            patch(
                "api.routes.block_versions._repository.get_block_version",
                return_value=self._version(VersionStatus.DEPRECATED),
            ),
            patch(
                "api.routes.block_versions._repository.list_block_versions",
                return_value=[
                    self._version(VersionStatus.DEPRECATED),
                    self._version(VersionStatus.ACTIVE).model_copy(update={"major": 2}),
                ],
            ),
            patch(
                "api.routes.block_versions._repository.put_block_version",
                side_effect=lambda t, v, **_k: v,
            ),
            patch("api.routes.block_versions.record_event") as publish,
        ):
            status = _resolve("POST", f"/schemas/blocks/{_BLOCK}/versions/1/archive")
        assert status == 200
        assert publish.call_args.args[0].tenant_id == SYSTEM

    def test_publishing_a_major(self):
        field = Field(
            field_id=_FIELD,
            type="string",
            origin=Origin.SYSTEM,
            capability_floor=Capability(searchable=True),
        )
        with (
            _platform_context("block_versions"),
            patch("api.routes.block_versions._repository.get_block", return_value=_system_block()),
            patch(
                "api.routes.block_versions._repository.get_draft",
                return_value=self._version(VersionStatus.DRAFT),
            ),
            patch("api.routes.block_versions._repository.get_field", return_value=field),
            patch(
                "api.routes.block_versions._repository.publish_version",
                side_effect=lambda t, b, v, **_k: v,
            ),
            # SCHEMA-065 compares against the block's other majors; there are none here.
            patch("api.routes.block_versions._repository.list_block_versions", return_value=[]),
            patch("api.routes.block_versions._repository.list_blocks", return_value=[]),
            patch("api.routes.block_versions._repository.get_block_config", return_value=None),
            patch("api.routes.block_versions._repository.list_block_configs", return_value={}),
            patch("api.routes.block_versions.record_event") as publish,
        ):
            status = _resolve("POST", f"/schemas/blocks/{_BLOCK}/draft/publish")
        assert status == 200
        event = publish.call_args.args[0]
        assert event.detail_type == "BlockVersionPublished"
        assert event.tenant_id == SYSTEM

    def test_deprecating_the_block(self):
        with (
            _platform_context("blocks"),
            patch("api.routes.blocks._repository.get_block", return_value=_system_block()),
            patch("api.routes.blocks._repository.put_block", side_effect=lambda t, b, **_k: b),
            patch("api.routes.blocks.record_event") as publish,
        ):
            status = _resolve("PATCH", f"/schemas/blocks/{_BLOCK}", {"status": "deprecated"})
        assert status == 200
        event = publish.call_args.args[0]
        assert event.detail_type == "BlockDeprecated"
        assert event.tenant_id == SYSTEM
