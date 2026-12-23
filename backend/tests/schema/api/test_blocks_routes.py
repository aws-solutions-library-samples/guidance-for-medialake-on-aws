"""The V2 block routes, and the first use of the two foundations.

Six operations. The reason this family came second is that it is where
`domain.lifecycle` and `api.preconditions` stop being unused: the block's
`active -> deprecated -> archived` progression is driven from the frozen contract, and the
config PATCH enforces `If-Match`. Both were built before any route existed precisely so
they would not be re-derived per handler — these tests are what confirm the routes actually
delegate rather than reimplementing.

**Three immutability boundaries, different in kind**, and each refused rather than ignored:

* `namespace` **is** the identity — the `_block` stamp, the grant vocabulary,
  storage keys and mapping paths all derive from it. A 200 that silently dropped a submitted
  `namespace` reads as a successful rename, and the caller would then address the block by a
  name nothing knows.
* `plane` is intrinsic: it decides storage shape, index, whether a
  `granularityPolicy` is required and which `document_kind` is emitted.
* `status` **is** mutable — but only along the contract's edges. The handler separates "is
  this attribute editable" from "is this transition legal", because conflating them lets an
  editable attribute carry an illegal value.

**One thing that looks like a detail and is not.** A block with no stored config returns a
**200 with defaults**, not a 404,
because the config resolver is fail-closed: 404 means ungoverned, so returning 404 for "no
row" would make a missing *block* read as ungoverned.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

# Registration order is owned by ``tests/schema/conftest.py`` — see the note in
# ``test_fields_routes.py`` for why relying on incidental import order reproduces the
# production shadowing bug inside a test.
from api.app import app
from api.preconditions import compute_etag
from domain.presentation import FieldDisplayEntry, FieldJob
from domain.records import Block, BlockConfig, Presentation, PromotionPolicy
from domain.vocabulary import (
    ONTOLOGY_NAMESPACE_PATTERN,
    BlockStatus,
    Origin,
    Plane,
    Scope,
    WriteMode,
)

_BLOCK = "blk-3f2504e0-4f89-41d3-9a0c-0305e82c3301"


def _event(
    method: str,
    path: str,
    body: dict | None = None,
    headers: dict | None = None,
    query: dict | None = None,
) -> dict[str, Any]:
    hdrs = {"Content-Type": "application/json"}
    if method.upper() == "PATCH" and path.count("/") == 3 and path.startswith("/schemas/blocks/"):
        # `If-Match` is required on PATCH block. `*` satisfies it, so the tests below stay about
        # what they name; the 428 and 412 cases live in test_list_filters_and_conditional_patches.
        hdrs["If-Match"] = "*"
    if headers:
        hdrs.update(headers)
    return {
        "httpMethod": method.upper(),
        "path": path,
        "resource": path,
        "headers": hdrs,
        "queryStringParameters": query or {},
        "pathParameters": None,
        "body": json.dumps(body) if body is not None else None,
        "isBase64Encoded": False,
        "requestContext": {
            "stage": "test",
            "requestId": "req-1",
            "identity": {"sourceIp": "127.0.0.1"},
            "httpMethod": method.upper(),
            "path": path,
            "resourcePath": path,
        },
        "stageVariables": None,
    }


def _resolve(event: dict) -> tuple[int, dict, dict]:
    """Resolve and return ``(status, body, headers)``.

    Powertools emits ``multiValueHeaders`` (each value a list), not ``headers`` — reading
    the latter yields ``None`` and every header assertion then passes vacuously against an
    empty dict, which is how the first draft of this file "passed" the ETag tests while the
    route emitted none.
    """
    result = app.resolve(event, MagicMock())
    raw = result.get("body") or "{}"
    multi = result.get("multiValueHeaders") or {}
    headers = {key: values[0] for key, values in multi.items() if values}
    headers.update(result.get("headers") or {})
    return result.get("statusCode", 200), (json.loads(raw) if raw else {}), headers


def _executable(source: str) -> str:
    """Source with every docstring and comment removed.

    Structural assertions about what a module *does* have to exclude what it *says*. Two
    earlier versions of the tests below scanned the whole file and flagged the module's own
    explanation of the rule they were checking.
    """
    import ast

    tree = ast.parse(source)
    for node in ast.walk(tree):
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant):
            if isinstance(node.value.value, str):
                node.value.value = ""
    return ast.unparse(tree)


@pytest.fixture(autouse=True)
def _no_majors_by_default():
    """`GET /schemas/blocks[/{id}]` now derive `resolvableMajor` from the block's majors.

    Defaulted to "no majors" so a test about something else does not reach DynamoDB;
    `TestListFiltersAndSort` overrides it to assert the derivation.

    The draft has its own row and its own read (`get_draft`). The double answers it from
    whatever rows a test hands `list_block_versions`, so a test states "this block has a
    draft" once, the way it reads.
    """
    from api.routes import blocks as blocks_module
    from domain.vocabulary import VersionStatus

    def _draft(tenant_id, block_id):
        rows = blocks_module._repository.list_block_versions(tenant_id, block_id)
        return next((row for row in rows if row.status is VersionStatus.DRAFT), None)

    with (
        patch("api.routes.blocks._repository.list_block_versions", return_value=[]),
        patch("api.routes.blocks._repository.list_block_version_statuses", return_value={}),
        patch("api.routes.blocks._repository.get_draft", side_effect=_draft),
        # A PATCH that submits a job reads a draft reference's field record for its type; no
        # record means "type unknown", which the PATCH check skips and publish re-checks.
        patch("api.routes.blocks._repository.get_field", return_value=None),
    ):
        yield


@pytest.fixture
def context():
    ctx = MagicMock()
    ctx.tenant_id = "t-acme"
    ctx.user_id = "u-1"
    # Explicit rather than left to MagicMock's truthy default: the config PATCH gates
    # versioningEnabled/writeMode *transitions* on tenant-plane `schemas:admin`, and an
    # auto-truthy `has_permission` would satisfy that guard without any test saying so —
    # the guard could then be deleted and every test here would still pass. The default
    # context is an admin so the non-authority tests keep testing what they name; the
    # denial cases build a real RequestContext (see TestConfigTransitionAuthority).
    ctx.has_permission.return_value = True
    with patch("api.routes.blocks.get_current_context", return_value=ctx):
        yield ctx


def _block(
    *,
    status: BlockStatus = BlockStatus.ACTIVE,
    plane: Plane = Plane.ASSET,
    origin: Origin = Origin.TENANT,
    is_output_contract: bool = False,
    presentation: Presentation | None = None,
    namespace: str = "acme.editorial",
    scope: Scope = Scope.ASSET,
) -> Block:
    return Block(
        block_id=_BLOCK,
        namespace=namespace,
        scope=scope,
        plane=plane,
        origin=origin,
        owner_tenant_id="t-acme" if origin is Origin.TENANT else None,
        status=status,
        display_name="Editorial",
        is_output_contract=is_output_contract,
        presentation=presentation or Presentation(icon="pen", color="blue", group="Content"),
    )


def _no_platform_authority():
    return patch(
        "api.routes.blocks.has_platform_schema_authority",
        return_value=False,
    )


# ---------------------------------------------------------------------------
# Create
# ---------------------------------------------------------------------------


class TestCreate:
    def test_a_block_starts_active_not_draft(self, context):
        """From the contract's `initial`, not a literal. A block is a container, not a
        contract — there is nothing about it to publish; its MAJORS are what get published.
        """
        with (
            patch(
                "api.routes.blocks._repository.create_block_with_claim",
                side_effect=lambda ct, t, b, **_k: b,
            ),
        ):
            status, body, _ = _resolve(
                _event("POST", "/schemas/blocks", {"namespace": "acme.x", "plane": "asset"})
            )
        assert status == 201
        assert body["data"]["status"] == "active"
        assert body["data"]["latestMajor"] == 0

    def test_the_claim_and_the_block_are_one_write(self, context):
        """The claim row's primary key IS the uniqueness constraint — DynamoDB has no unique
        secondary key. The claim, the block and an extension's config are one transaction, so a
        lost claim leaves no orphan block and a failed config leaves no claim."""
        calls: list[tuple[str, str]] = []
        with patch(
            "api.routes.blocks._repository.create_block_with_claim",
            side_effect=lambda ct, bt, b, **_k: calls.append((ct, b.namespace)) or b,
        ):
            _resolve(_event("POST", "/schemas/blocks", {"namespace": "acme.x", "plane": "asset"}))
        assert calls == [("t-acme", "acme.x")]

    def test_a_namespace_collision_is_surfaced(self, context):
        """`SCHEMA-043`. Raised by the conditional put, so two concurrent creates cannot both
        succeed."""
        from domain.errors import BlockNamespaceCollisionError

        with patch(
            "api.routes.blocks._repository.create_block_with_claim",
            side_effect=BlockNamespaceCollisionError("taken"),
        ):
            status, body, _ = _resolve(
                _event("POST", "/schemas/blocks", {"namespace": "acme.x", "plane": "asset"})
            )
        assert status == 409
        assert "SCHEMA-043" in json.dumps(body)

    @pytest.mark.parametrize("plane", ["whole", "representation", "moment", ""])
    def test_a_position_is_not_a_plane(self, context, plane):
        """`segment` was never a peer of `whole`/`representation`. Accepting one here would
        recreate the conflation the split of the old `grain` enum removed."""
        status, body, _ = _resolve(
            _event("POST", "/schemas/blocks", {"namespace": "acme.x", "plane": plane})
        )
        assert status in (400, 422)
        assert "not planes" in json.dumps(body)

    @pytest.mark.parametrize("namespace", ["", "   "])
    def test_an_empty_namespace_is_refused(self, context, namespace):
        status, _, _ = _resolve(
            _event("POST", "/schemas/blocks", {"namespace": namespace, "plane": "asset"})
        )
        assert status in (400, 422)


class TestABlockHasNoExtensionSlot:
    def test_the_create_response_carries_no_slot(self, context):
        with (
            patch(
                "api.routes.blocks._repository.create_block_with_claim",
                side_effect=lambda ct, t, b, **_k: b,
            ),
        ):
            _status, body, _ = _resolve(
                _event("POST", "/schemas/blocks", {"namespace": "acme.x", "plane": "asset"})
            )
        assert "extensionSlot" not in body["data"]

    def test_a_request_that_names_a_slot_is_refused(self, context):
        status, _, _ = _resolve(
            _event(
                "POST",
                "/schemas/blocks",
                {"namespace": "acme.x", "plane": "asset", "extensionSlot": "custom"},
            )
        )
        assert status in (400, 422)


# ---------------------------------------------------------------------------
# Update — attribute editability vs transition legality
# ---------------------------------------------------------------------------


class TestImmutableAttributes:
    @pytest.mark.parametrize(
        "attribute",
        ["namespace", "plane", "blockId", "origin", "ownerTenantId", "isOutputContract"],
    )
    def test_each_is_refused_with_schema_044(self, context, attribute):
        with patch("api.routes.blocks._repository.get_block", return_value=_block()):
            status, body, _ = _resolve(
                _event("PATCH", f"/schemas/blocks/{_BLOCK}", {attribute: "anything"})
            )
        assert status == 422
        assert "SCHEMA-044" in json.dumps(body)

    def test_a_submitted_namespace_is_refused_not_ignored(self, context):
        """The important half. A 200 that dropped it reads as a successful rename, and the
        caller would then address the block by a name nothing knows."""
        with (
            patch("api.routes.blocks._repository.get_block", return_value=_block()),
            patch("api.routes.blocks._repository.put_block") as put,
        ):
            status, _, _ = _resolve(
                _event("PATCH", f"/schemas/blocks/{_BLOCK}", {"namespace": "acme.other"})
            )
        assert status == 422
        put.assert_not_called()

    def test_the_message_says_what_is_mutable(self, context):
        with patch("api.routes.blocks._repository.get_block", return_value=_block()):
            _status, body, _ = _resolve(
                _event("PATCH", f"/schemas/blocks/{_BLOCK}", {"plane": "segment"})
            )
        message = json.dumps(body)
        assert "displayName" in message and "status" in message


class TestMutableAttributes:
    def test_display_name_and_description_are_editable(self, context):
        """A display-name change goes through rename_block (history row in the same
        transaction); a description-only change is a plain put."""

        def _rename(tenant, block, new_name, *, changed_by, **_kw):
            return block.model_copy(update={"display_name": new_name, "name_revision": 2})

        with (
            patch("api.routes.blocks._repository.get_block", return_value=_block()),
            patch("api.routes.blocks._repository.rename_block", side_effect=_rename) as rename,
            patch(
                "api.routes.blocks._repository.put_block", side_effect=lambda t, b, **_k: b
            ) as put,
        ):
            status, body, _ = _resolve(
                _event("PATCH", f"/schemas/blocks/{_BLOCK}", {"displayName": "Newsroom"})
            )
        assert status == 200
        assert body["data"]["displayName"] == "Newsroom"
        assert body["data"]["nameRevision"] == 2
        assert rename.call_count == 1 and put.call_count == 0

        with (
            patch("api.routes.blocks._repository.get_block", return_value=_block()),
            patch("api.routes.blocks._repository.rename_block") as rename,
            patch(
                "api.routes.blocks._repository.put_block", side_effect=lambda t, b, **_k: b
            ) as put,
        ):
            status, body, _ = _resolve(
                _event("PATCH", f"/schemas/blocks/{_BLOCK}", {"description": "edited"})
            )
        assert status == 200
        assert body["data"]["description"] == "edited"
        assert rename.call_count == 0 and put.call_count == 1

    def test_a_partial_presentation_patch_does_not_clear_the_rest(self, context):
        """A PATCH sending only `icon` must not drop `group`, `order` or `levels` — those
        drive the marker-bar and tree renderers, and a partial update that
        silently destroyed them would look like a mis-configured UI rather than a lost
        write."""
        stored = _block(
            presentation=Presentation(icon="pen", color="blue", group="Content", order=3)
        )
        with (
            patch("api.routes.blocks._repository.get_block", return_value=stored),
            patch("api.routes.blocks._repository.put_block", side_effect=lambda t, b, **_k: b),
        ):
            _status, body, _ = _resolve(
                _event("PATCH", f"/schemas/blocks/{_BLOCK}", {"presentation": {"icon": "news"}})
            )
        presentation = body["data"]["presentation"]
        assert presentation["icon"] == "news"
        assert presentation["group"] == "Content"
        assert presentation["order"] == 3

    def test_the_whole_presentation_record_is_returned(self, context):
        with (
            patch("api.routes.blocks._repository.get_block", return_value=_block()),
            patch("api.routes.blocks._repository.list_block_versions", return_value=[]),
        ):
            _status, body, _ = _resolve(_event("GET", f"/schemas/blocks/{_BLOCK}"))
        assert {"group", "order", "levels", "icon", "color"} <= set(body["data"]["presentation"])


class TestStatusTransitionsComeFromTheContract:
    @pytest.mark.parametrize(
        ("current", "target"),
        [(BlockStatus.ACTIVE, "deprecated"), (BlockStatus.DEPRECATED, "archived")],
    )
    def test_the_contract_path_is_allowed(self, context, current, target):
        with (
            patch("api.routes.blocks._repository.get_block", return_value=_block(status=current)),
            patch("api.routes.blocks._repository.put_block", side_effect=lambda t, b, **_k: b),
        ):
            status, body, _ = _resolve(
                _event("PATCH", f"/schemas/blocks/{_BLOCK}", {"status": target})
            )
        assert status == 200, body
        assert body["data"]["status"] == target

    @pytest.mark.parametrize(
        ("current", "target", "detail_type"),
        [
            (BlockStatus.ACTIVE, "deprecated", "BlockDeprecated"),
            (BlockStatus.DEPRECATED, "archived", "BlockArchived"),
        ],
    )
    def test_a_transition_is_announced_on_the_bus(self, context, current, target, detail_type):
        """lifecycle.json: every transition emits. `BlockArchived` is more than
        observability — it is the removal signal the Templates lineage consumer keys on,
        and while it went unemitted a tenant-archived imported block stayed badged
        "imported" forever (the orphaned-schema-imports bug)."""
        with (
            patch("api.routes.blocks._repository.get_block", return_value=_block(status=current)),
            patch("api.routes.blocks._repository.put_block", side_effect=lambda t, b, **_k: b),
            patch("api.routes.blocks.record_event") as publish,
        ):
            status, _, _ = _resolve(
                _event("PATCH", f"/schemas/blocks/{_BLOCK}", {"status": target})
            )
        assert status == 200
        event = publish.call_args.args[0]
        assert event.detail_type == detail_type
        assert event.block_id == _BLOCK
        assert event.tenant_id == context.tenant_id

    def test_a_patch_without_a_transition_announces_nothing(self, context):
        """Neither an attribute edit nor an idempotent same-status re-send is a lifecycle
        event — a `BlockArchived` fired on a retry would mark a live import removed."""
        with (
            patch(
                "api.routes.blocks._repository.get_block",
                return_value=_block(status=BlockStatus.ACTIVE),
            ),
            patch("api.routes.blocks._repository.put_block", side_effect=lambda t, b, **_k: b),
            patch("api.routes.blocks.record_event") as publish,
        ):
            _resolve(_event("PATCH", f"/schemas/blocks/{_BLOCK}", {"displayName": "Renamed"}))
            _resolve(_event("PATCH", f"/schemas/blocks/{_BLOCK}", {"status": "active"}))
        publish.assert_not_called()

    @pytest.mark.parametrize(
        ("current", "target"),
        [
            (BlockStatus.ACTIVE, "archived"),  # skipping deprecation
            (BlockStatus.DEPRECATED, "active"),  # un-deprecating
            (BlockStatus.ARCHIVED, "active"),  # resurrecting a terminal state
            (BlockStatus.ARCHIVED, "deprecated"),
        ],
    )
    def test_an_illegal_transition_is_schema_059(self, context, current, target):
        with (
            patch("api.routes.blocks._repository.get_block", return_value=_block(status=current)),
            patch("api.routes.blocks._repository.put_block") as put,
        ):
            status, body, _ = _resolve(
                _event("PATCH", f"/schemas/blocks/{_BLOCK}", {"status": target})
            )
        assert status == 422
        assert "SCHEMA-059" in json.dumps(body)
        put.assert_not_called()

    def test_the_refusal_names_the_legal_targets(self, context):
        with patch(
            "api.routes.blocks._repository.get_block",
            return_value=_block(status=BlockStatus.ACTIVE),
        ):
            _status, body, _ = _resolve(
                _event("PATCH", f"/schemas/blocks/{_BLOCK}", {"status": "archived"})
            )
        assert "deprecated" in json.dumps(body)

    def test_setting_the_same_status_is_a_no_op_not_a_refusal(self, context):
        """`active -> active` is not in the contract's transition table, but a PATCH that
        restates the current status is an idempotent retry, not an illegal move. Refusing it
        would make a client's re-send of a successful request fail."""
        with (
            patch(
                "api.routes.blocks._repository.get_block",
                return_value=_block(status=BlockStatus.ACTIVE),
            ),
            patch("api.routes.blocks._repository.put_block", side_effect=lambda t, b, **_k: b),
        ):
            status, _, _ = _resolve(
                _event("PATCH", f"/schemas/blocks/{_BLOCK}", {"status": "active"})
            )
        assert status == 200

    def test_the_route_delegates_rather_than_carrying_its_own_table(self):
        """The whole point of `domain.lifecycle`. A transition table inlined here would
        be a second source that the 0.8 contract suite does not gate."""
        module = (
            Path(__file__).resolve().parents[3] / "src" / "schema" / "api" / "routes" / "blocks.py"
        ).read_text(encoding="utf-8")
        assert "assert_transition_legal" in module

        # Scanned over EXECUTABLE code only. The module's prose necessarily names the
        # progression it delegates — that explanation is the point, not the offence — and a
        # whole-file substring ban flags the documentation instead of the duplication.
        code = _executable(module)
        for literal in ('"deprecated"', "'deprecated'", '"archived"', "'archived'"):
            assert literal not in code, (
                f"blocks.py hardcodes the status literal {literal}; the legal edges belong "
                "to the frozen contract, and a second table here is one the 0.8 suite does "
                "not gate"
            )


# ---------------------------------------------------------------------------
# Config — If-Match, and fail-closed defaults
# ---------------------------------------------------------------------------


class TestConfigReads:
    def test_an_unconfigured_block_returns_defaults_with_200(self, context):
        """NOT 404. The config resolver is fail-closed and treats an authoritative 404 as
        `writeMode: direct` (ungoverned), so returning 404 for "no row" would make a missing
        BLOCK read as ungoverned — the strictest thing becoming the loosest."""
        with (
            patch("api.routes.blocks._repository.get_block", return_value=_block()),
            patch("api.routes.blocks._repository.get_block_config", return_value=None),
        ):
            status, body, headers = _resolve(_event("GET", f"/schemas/blocks/{_BLOCK}/config"))
        assert status == 200
        assert body["data"]["versioningEnabled"] is True
        assert "ETag" in headers

    def test_a_missing_block_is_404(self, context):
        with patch("api.routes.blocks._repository.get_block", return_value=None):
            status, _, _ = _resolve(_event("GET", f"/schemas/blocks/{_BLOCK}/config"))
        assert status == 404

    def test_a_config_read_failure_is_503_by_id(self, context):
        with (
            patch("api.routes.blocks._repository.get_block", return_value=_block()),
            patch(
                "api.routes.blocks._repository.get_block_config",
                side_effect=RuntimeError("dynamo is having a day"),
            ),
        ):
            status, _, _ = _resolve(_event("GET", f"/schemas/blocks/{_BLOCK}/config"))
        assert status == 503

    def test_if_none_match_returns_304(self, context):
        from api.routes.blocks import _serialize_config

        config = BlockConfig()
        # The real serializer, not a hand-built copy of it. A duplicate here drifts the
        # moment the config grows a field — which it did, silently turning this into a
        # 200-vs-304 failure that said nothing about the actual change.
        etag = compute_etag(_serialize_config(config))
        with (
            patch("api.routes.blocks._repository.get_block", return_value=_block()),
            patch("api.routes.blocks._repository.get_block_config", return_value=config),
        ):
            status, _, _ = _resolve(
                _event(
                    "GET",
                    f"/schemas/blocks/{_BLOCK}/config",
                    headers={"If-None-Match": etag},
                )
            )
        assert status == 304


class TestConfigWritesRequireIfMatch:
    def _current_etag(self, config: BlockConfig) -> str:
        from api.routes.blocks import _serialize_config

        return compute_etag(_serialize_config(config))

    def test_a_missing_if_match_is_428(self, context):
        with (
            patch("api.routes.blocks._repository.get_block", return_value=_block()),
            patch("api.routes.blocks._repository.get_block_config", return_value=BlockConfig()),
            patch("api.routes.blocks._repository.put_block_config") as put,
        ):
            status, body, _ = _resolve(
                _event("PATCH", f"/schemas/blocks/{_BLOCK}/config", {"versioningEnabled": False})
            )
        assert status == 428
        assert "SCHEMA-061" in json.dumps(body)
        put.assert_not_called()

    def test_a_stale_if_match_is_412(self, context):
        with (
            patch("api.routes.blocks._repository.get_block", return_value=_block()),
            patch("api.routes.blocks._repository.get_block_config", return_value=BlockConfig()),
            patch("api.routes.blocks._repository.put_block_config") as put,
        ):
            status, body, _ = _resolve(
                _event(
                    "PATCH",
                    f"/schemas/blocks/{_BLOCK}/config",
                    {"versioningEnabled": False},
                    headers={"If-Match": '"stale00000000000000000000000000"'},
                )
            )
        assert status == 412
        assert "SCHEMA-060" in json.dumps(body)
        put.assert_not_called()

    def test_a_matching_if_match_succeeds_and_returns_a_new_etag(self, context):
        config = BlockConfig()
        with (
            patch("api.routes.blocks._repository.get_block", return_value=_block()),
            patch("api.routes.blocks._repository.get_block_config", return_value=config),
            patch(
                "api.routes.blocks._repository.put_block_config",
                side_effect=lambda t, b, c, **_kw: c,
            ),
        ):
            status, body, headers = _resolve(
                _event(
                    "PATCH",
                    f"/schemas/blocks/{_BLOCK}/config",
                    {"versioningEnabled": False},
                    headers={"If-Match": self._current_etag(config)},
                )
            )
        assert status == 200
        assert body["data"]["versioningEnabled"] is False
        # The ETag must MOVE, or a client would re-submit against a validator that no longer
        # describes the resource and get a spurious 412 on its next legitimate edit.
        assert headers["ETag"] != self._current_etag(config)

    def test_a_partial_promotion_policy_patch_keeps_the_rest(self, context):
        """Governance is the thing being edited, so a dropped field is a silently loosened
        gate — `requireCompliant` reverting to its default is exactly the change nobody
        would notice until an uncompliant write landed in production."""
        config = BlockConfig(
            promotion_policy=PromotionPolicy(
                write_mode=WriteMode.GATED, confidence_threshold=0.9, require_compliant=True
            )
        )
        with (
            patch("api.routes.blocks._repository.get_block", return_value=_block()),
            patch("api.routes.blocks._repository.get_block_config", return_value=config),
            patch(
                "api.routes.blocks._repository.put_block_config",
                side_effect=lambda t, b, c, **_kw: c,
            ),
        ):
            _status, body, _ = _resolve(
                _event(
                    "PATCH",
                    f"/schemas/blocks/{_BLOCK}/config",
                    {"promotionPolicy": {"confidenceThreshold": 0.5}},
                    headers={"If-Match": self._current_etag(config)},
                )
            )
        policy = body["data"]["promotionPolicy"]
        assert policy["confidenceThreshold"] == 0.5
        assert policy["requireCompliant"] is True
        assert policy["writeMode"] == "gated"

    def test_an_unknown_config_key_is_refused(self, context):
        """`extra="forbid"`. A misspelled policy key would otherwise be a 200 that changed
        nothing — governance silently not applying is the failure this resource exists to
        prevent."""
        config = BlockConfig()
        with (
            patch("api.routes.blocks._repository.get_block", return_value=_block()),
            patch("api.routes.blocks._repository.get_block_config", return_value=config),
        ):
            status, _, _ = _resolve(
                _event(
                    "PATCH",
                    f"/schemas/blocks/{_BLOCK}/config",
                    {"versionningEnabled": False},
                    headers={"If-Match": self._current_etag(config)},
                )
            )
        assert status in (400, 422)

    def test_the_route_delegates_the_precondition(self):
        """One place decides 428-vs-412. A hand-rolled check here would be a second, and the
        two would eventually disagree about which is which — which is the distinction that
        livelocks a retrying client."""
        module = (
            Path(__file__).resolve().parents[3] / "src" / "schema" / "api" / "routes" / "blocks.py"
        ).read_text(encoding="utf-8")
        assert "assert_if_match(" in module

        # Executable code only, for the same reason as above: the docstring documents which
        # status each precondition failure produces, which is exactly what a reader needs.
        code = _executable(module)
        for status in ("428", "412"):
            assert status not in code, (
                f"blocks.py names HTTP {status} in code; the 428-vs-412 decision lives in "
                "api.preconditions so the two cannot disagree about which is which"
            )


# ---------------------------------------------------------------------------
# Tenant-admin authority over governance transitions
# ---------------------------------------------------------------------------


class TestConfigTransitionAuthority:
    """`versioningEnabled` / `writeMode` transitions need tenant-plane `schemas:admin`.

    The route's grant is `schemas:update`, and for most of the config that is right. But
    these two shape governance rather than describe a schema: flipping `writeMode` from
    `review` to `direct` disables the metadata approval gate for the namespace, so every
    subsequent write lands as authoritative instead of parking as a candidate. The
    write-mode rule puts that behind tenant-admin, and because the same PATCH also carries attributes that
    must stay on `schemas:update`, the check cannot be a route grant — it is in-handler and
    keyed on *which attribute changed*.

    These build a real `RequestContext` rather than a `MagicMock`, so `has_permission` runs
    the shared matcher: a mock returns truthy for any scope and would pass the guard while
    proving nothing about it.
    """

    def _etag(self, config: BlockConfig) -> str:
        from api.routes.blocks import _serialize_config

        return compute_etag(_serialize_config(config))

    def _ctx(self, permissions: list[str]):
        from shared_utilities.request_context import RequestContext

        return RequestContext(tenant_id="t-acme", user_id="u-1", permissions=permissions)

    def _patch(self, permissions: list[str], body: dict, stored: BlockConfig):
        with (
            patch(
                "api.routes.blocks.get_current_context",
                return_value=self._ctx(permissions),
            ),
            patch("api.routes.blocks._repository.get_block", return_value=_block()),
            patch("api.routes.blocks._repository.get_block_config", return_value=stored),
            patch(
                "api.routes.blocks._repository.put_block_config",
                side_effect=lambda t, b, c, **_kw: c,
            ) as put,
        ):
            status, payload, _ = _resolve(
                _event(
                    "PATCH",
                    f"/schemas/blocks/{_BLOCK}/config",
                    body,
                    headers={"If-Match": self._etag(stored)},
                )
            )
        return status, payload, put

    @pytest.mark.parametrize(
        "body",
        [
            pytest.param({"versioningEnabled": False}, id="versioning-off"),
            pytest.param({"promotionPolicy": {"writeMode": "direct"}}, id="review-to-direct"),
        ],
    )
    def test_a_bare_schemas_update_holder_cannot_transition(self, body):
        """403, and nothing stored. `schemas:update` is the route's grant, so this is the
        case that a missing in-handler check turns into a silent privilege escalation —
        the caller is already authorised for the route."""
        stored = BlockConfig(
            versioning_enabled=True, promotion_policy=PromotionPolicy(write_mode=WriteMode.REVIEW)
        )
        status, payload, put = self._patch(["schemas:update"], body, stored)
        assert status == 403
        assert "SCHEMA-007" in json.dumps(payload)
        put.assert_not_called()

    @pytest.mark.parametrize(
        "permissions",
        [
            pytest.param(["schemas:update", "schemas:admin"], id="explicit-admin"),
            pytest.param(["*:*"], id="tenant-super-admin"),
        ],
    )
    def test_tenant_admin_authority_may_transition(self, permissions):
        stored = BlockConfig(promotion_policy=PromotionPolicy(write_mode=WriteMode.REVIEW))
        status, payload, put = self._patch(
            permissions, {"promotionPolicy": {"writeMode": "direct"}}, stored
        )
        assert status == 200
        assert payload["data"]["promotionPolicy"]["writeMode"] == "direct"
        put.assert_called_once()

    @pytest.mark.parametrize(
        "body",
        [
            pytest.param({"aliasPolicy": "latest"}, id="aliasPolicy"),
            pytest.param({"promotionPolicy": {"confidenceThreshold": 0.5}}, id="threshold"),
            pytest.param({"promotionPolicy": {"requireCompliant": True}}, id="requireCompliant"),
            pytest.param(
                {"promotionPolicy": {"requireDistinctPromoter": True}}, id="distinctPromoter"
            ),
        ],
    )
    def test_the_routine_config_attributes_stay_on_schemas_update(self, body):
        """The gate is on two attributes, not on the resource. Tightening it to the whole
        config would mean an operator needs tenant-admin to adjust a confidence threshold,
        and the predictable response to that is granting admin broadly — which costs more
        governance than the check buys."""
        stored = BlockConfig(promotion_policy=PromotionPolicy(write_mode=WriteMode.REVIEW))
        status, _, put = self._patch(["schemas:update"], body, stored)
        assert status == 200
        put.assert_called_once()

    @pytest.mark.parametrize(
        "body",
        [
            pytest.param({"versioningEnabled": True}, id="same-versioning"),
            pytest.param({"promotionPolicy": {"writeMode": "review"}}, id="same-write-mode"),
        ],
    )
    def test_restating_the_current_value_is_not_a_transition(self, body):
        """Gating the field's *presence* rather than its *change* would make a client that
        PATCHes the whole config object back (the normal read-modify-write shape, and what
        the ETag flow encourages) need tenant-admin to edit any part of it."""
        stored = BlockConfig(
            versioning_enabled=True, promotion_policy=PromotionPolicy(write_mode=WriteMode.REVIEW)
        )
        status, _, put = self._patch(["schemas:update"], body, stored)
        assert status == 200
        put.assert_called_once()

    def test_versioning_off_with_review_write_mode_is_refused(self):
        """A non-versioned block has no candidate slot, so `review` can never be satisfied.
        Checked on the MERGED result: either half can arrive alone in a partial PATCH and
        contradict what is already stored, so validating only the submitted body would let
        the pair be assembled across two legal-looking requests."""
        stored = BlockConfig(
            versioning_enabled=True, promotion_policy=PromotionPolicy(write_mode=WriteMode.REVIEW)
        )
        status, payload, put = self._patch(["*:*"], {"versioningEnabled": False}, stored)
        assert status in (400, 422)
        assert "SCHEMA-026" in json.dumps(payload)
        put.assert_not_called()

    def test_the_handler_gates_the_transition_not_the_route(self):
        """`schemas:admin` appears in no route table on purpose — it is the documented
        exception to one-grant-per-route. If it were added to ROUTE_PERMISSIONS the routine
        attributes above would start requiring admin too, so this pins where it lives."""
        from api.permissions import ROUTE_PERMISSIONS, TENANT_SCHEMA_ADMIN_SCOPE

        assert ROUTE_PERMISSIONS["PATCH /v1/schemas/blocks/{blockId}/config"] == "schemas:update"
        assert TENANT_SCHEMA_ADMIN_SCOPE not in ROUTE_PERMISSIONS.values()

        module = (
            Path(__file__).resolve().parents[3] / "src" / "schema" / "api" / "routes" / "blocks.py"
        ).read_text(encoding="utf-8")
        assert "require_tenant_schema_admin_authority(" in _executable(module), (
            "the config PATCH must enforce the authority check in-handler; its route grant is "
            "schemas:update, so without this call a bare schemas:update holder can "
            "disable a namespace's metadata approval gate"
        )


# ---------------------------------------------------------------------------
# Reads and the shared invariants
# ---------------------------------------------------------------------------


class TestReads:
    def test_get_returns_the_contract_shape(self, context):
        with patch("api.routes.blocks._repository.get_block", return_value=_block()):
            status, body, _ = _resolve(_event("GET", f"/schemas/blocks/{_BLOCK}"))
        assert status == 200
        assert {
            "blockId",
            "namespace",
            "displayName",
            "plane",
            "origin",
            "status",
            "isOutputContract",
            "latestMajor",
            "presentation",
        } <= set(body["data"])

    def test_list_filters_by_plane_and_origin(self, context):
        blocks = [
            _block(),
            _block(plane=Plane.SEGMENT),
            _block(origin=Origin.SYSTEM),
        ]
        with patch("api.routes.blocks._repository.list_blocks", return_value=blocks):
            _status, body, _ = _resolve(
                _event("GET", "/schemas/blocks", query={"plane": "segment"})
            )
        assert [i["plane"] for i in body["data"]["items"]] == ["segment"]

    def test_the_status_filter_is_pushed_into_the_repository(self, context):
        """It has a GSI1 listing key on status, so this one filter is a query rather than a
        read-everything-and-drop. Asserted because pushing it down is invisible from the
        response."""
        captured: dict[str, Any] = {}

        def _capture(tenant_id, **kwargs):
            captured.update(kwargs)
            return []

        with patch("api.routes.blocks._repository.list_blocks", side_effect=_capture):
            _resolve(_event("GET", "/schemas/blocks", query={"status": "deprecated"}))
        assert captured.get("status") == "deprecated"

    def test_search_matches_the_namespace_not_only_the_label(self, context):
        """The namespace is what a query is written against, so searching only the display
        name would hide the thing most callers are looking for."""
        match = _block()
        other = _block().model_copy(
            update={"namespace": "acme.other", "display_name": "Something Else"}
        )
        with patch("api.routes.blocks._repository.list_blocks", return_value=[match, other]):
            _status, body, _ = _resolve(
                _event("GET", "/schemas/blocks", query={"search": "editorial"})
            )
        assert [i["namespace"] for i in body["data"]["items"]] == ["acme.editorial"]

    def test_a_missing_block_is_404(self, context):
        with patch("api.routes.blocks._repository.get_block", return_value=None):
            status, _, _ = _resolve(_event("GET", f"/schemas/blocks/{_BLOCK}"))
        assert status == 404


def test_the_fail_open_validator_is_untouched():
    """Same property as the field family, and the same reason it can be asserted: these six
    routes manage records and validate no instances, so adding them creates none of the
    "some routes validating, some silently accepting" ambiguity the design warns about."""
    module = (
        Path(__file__).resolve().parents[3] / "src" / "schema" / "api" / "routes" / "blocks.py"
    ).read_text(encoding="utf-8")
    body = module.split('"""', 2)[2]
    for forbidden in ("resolve_validate", "instance_validator", "compile_composition"):
        assert forbidden not in body, f"blocks.py references {forbidden!r}"


def test_the_handler_no_longer_registers_a_wildcard_to_outrank():
    """**The ordering constraint this replaces is gone, and its absence is worth asserting.**

    `blocks` had to be imported before `typed_schemas` because `/schemas/<typed_schema>/<id>`
    matched any two-segment `schemas` path and `/schemas/<typed_schema>/<id>/resolve` any
    three-segment one — so `/schemas/blocks/<id>/config` lost to it on declaration order and
    answered `404 Unknown sub-collection: blocks`. That wildcard is deleted with V1.

    Asserted rather than dropped because re-introducing a `/schemas/<something>/<id>` route
    would silently restore the hazard, and the failure it produces (a 404 naming a
    sub-collection nobody wrote) reads as a missing route rather than a shadowed one.
    """
    handler = (
        Path(__file__).resolve().parents[3] / "src" / "schema" / "api" / "handler.py"
    ).read_text(encoding="utf-8")
    block = handler[handler.index("from routes import") :]
    block = block[: block.index(")")]
    # Matched per LINE, not as substrings: `block_versions` contains `versions`, so a substring
    # check reports the V1 module as present on a handler that only imports the V2 one.
    imported = {line.strip().rstrip(",") for line in block.splitlines() if line.startswith("    ")}
    retired = {
        "typed_schemas",
        "namespaces",
        "versions",
        "lifecycle",
        "migrations",
        "profiles",
        "compositions",
    }
    assert imported & retired == set(), (
        f"handler.py imports {sorted(imported & retired)} again. If a V1 route module is back, "
        "the two-segment wildcard is back with it and every V2 literal route it shadows must be "
        "re-ordered ahead of it."
    )
    # The V2 modules are still all registered — a trimmed list that dropped one would 404 that
    # whole surface, which is the mistake this file's neighbours were written after.
    assert {"blocks", "block_versions", "fields"} <= imported, (
        f"handler.py no longer imports all the V2 route modules; it has {sorted(imported)}"
    )


def _active_version(major: int = 2):
    """An ACTIVE major, for the config route's active-major lookup."""
    from domain.records import BlockVersion
    from domain.vocabulary import VersionStatus

    return BlockVersion(block_id=_BLOCK, major=major, status=VersionStatus.ACTIVE)


def _draft_version(major: int = 3):
    from domain.records import BlockVersion
    from domain.vocabulary import VersionStatus

    return BlockVersion(block_id=_BLOCK, major=major, status=VersionStatus.DRAFT)


def _deprecated_version(major: int = 1):
    from domain.records import BlockVersion
    from domain.vocabulary import VersionStatus

    return BlockVersion(block_id=_BLOCK, major=major, status=VersionStatus.DEPRECATED)


def _archived_version(major: int = 1):
    from domain.records import BlockVersion
    from domain.vocabulary import VersionStatus

    return BlockVersion(block_id=_BLOCK, major=major, status=VersionStatus.ARCHIVED)


class TestNamespaceAddressedReads:
    """The routes that replace V1's ``/schemas/namespaces/{ns}`` pair.

    Every consumer of the metadata write gate holds a **namespace string**, not an opaque
    block id — the segment plane, both validator adapters and the write-mode resolver all
    address governance by namespace. Without these routes they had no V2 call to make.

    The ``grain`` projection is the load-bearing part. The segment plane discriminates three
    ways on it, and one of the three is *absence*, so a config response that omitted it would
    silently turn every segment metadata write into a 404 or a candidate-only write.
    """

    def test_a_namespace_resolves_to_its_block(self, context):
        with patch(
            "api.routes.blocks._repository.get_block_by_namespace", return_value=_block()
        ) as lookup:
            status, body, _ = _resolve(_event("GET", "/schemas/blocks/by-namespace/acme.editorial"))
        assert status == 200
        assert body["data"]["blockId"] == _BLOCK
        assert body["data"]["namespace"] == "acme.editorial"
        # The namespace reached the repository intact — a dotted path segment that arrived
        # split or truncated would still 200 on some other block.
        assert lookup.call_args[0][1] == "acme.editorial"

    def test_an_unclaimed_namespace_is_404(self, context):
        with patch("api.routes.blocks._repository.get_block_by_namespace", return_value=None):
            status, _, _ = _resolve(_event("GET", "/schemas/blocks/by-namespace/nope.missing"))
        assert status == 404

    def test_by_namespace_is_not_read_as_a_block_id(self, context):
        """Powertools resolves dynamic routes in DECLARATION order.

        ``/schemas/blocks/by-namespace/{ns}`` and ``/schemas/blocks/{blockId}/config`` are
        the same arity, so if the literal route were registered after the dynamic one a
        namespace lookup could resolve as a block read. This pins that it does not: the
        by-namespace handler is the one that runs, evidenced by which repository method the
        request reaches.
        """
        with (
            patch(
                "api.routes.blocks._repository.get_block_by_namespace", return_value=_block()
            ) as by_ns,
            patch("api.routes.blocks._repository.get_block", return_value=_block()) as by_id,
        ):
            status, _, _ = _resolve(_event("GET", "/schemas/blocks/by-namespace/acme.editorial"))
        assert status == 200
        assert by_ns.called, "the namespace route did not handle the namespace path"
        assert not by_id.called, "the namespace path was resolved as a block id"

    @pytest.mark.parametrize(
        ("plane", "expected_grain"),
        [(Plane.SEGMENT, "segment"), (Plane.ASSET, "whole")],
    )
    def test_config_projects_grain_from_the_plane(self, context, plane, expected_grain):
        with (
            patch(
                "api.routes.blocks._repository.get_block_by_namespace",
                return_value=_block(plane=plane),
            ),
            patch("api.routes.blocks._repository.get_block_config", return_value=BlockConfig()),
            patch("api.routes.blocks._repository.list_block_versions", return_value=[]),
            patch("api.routes.blocks._repository.get_block_version", return_value=None),
        ):
            status, body, _ = _resolve(
                _event("GET", "/schemas/blocks/by-namespace/acme.editorial/config")
            )
        assert status == 200
        assert body["data"]["grain"] == expected_grain

    def test_config_carries_everything_the_write_gate_reads(self, context):
        config = BlockConfig(
            promotion_policy=PromotionPolicy(
                write_mode=WriteMode.GATED,
                confidence_threshold=0.75,
                require_compliant=True,
                require_distinct_promoter=True,
            )
        )
        with (
            patch(
                "api.routes.blocks._repository.get_block_by_namespace",
                return_value=_block(plane=Plane.SEGMENT),
            ),
            patch("api.routes.blocks._repository.get_block_config", return_value=config),
            patch("api.routes.blocks._repository.list_block_versions", return_value=[]),
            patch("api.routes.blocks._repository.get_block_version", return_value=None),
        ):
            status, body, headers = _resolve(
                _event("GET", "/schemas/blocks/by-namespace/acme.editorial/config")
            )
        assert status == 200
        data = body["data"]
        # Every key a consumer's gate projection reads. A missing one fails closed to
        # candidate, which is silent, so absence is asserted against explicitly.
        assert data["promotionPolicy"]["writeMode"] == "gated"
        assert data["promotionPolicy"]["confidenceThreshold"] == 0.75
        assert data["promotionPolicy"]["requireCompliant"] is True
        assert data["promotionPolicy"]["requireDistinctPromoter"] is True
        assert data["versioningEnabled"] is True
        assert data["grain"] == "segment"
        # The label travels with the governance. Both UI callers that resolve a namespace do
        # it to TITLE the namespace, so splitting the two would cost a second round trip per
        # label — V1's `/schemas/namespaces/{ns}` returned them together for that reason.
        assert data["displayName"] == _block(plane=Plane.SEGMENT).display_name
        assert data["blockId"] == _BLOCK
        assert data["status"] == "active"
        assert "granularity" in data, "absent granularity must be an explicit null, not a gap"
        assert "ETag" in headers

    def test_a_granularity_read_failure_is_503_not_a_missing_policy(self, context):
        """A failed granularity read must never read as "this block has no granularity"."""
        with (
            patch(
                "api.routes.blocks._repository.get_block_by_namespace",
                return_value=_block(plane=Plane.SEGMENT),
            ),
            patch("api.routes.blocks._repository.get_block_config", return_value=BlockConfig()),
            patch(
                "api.routes.blocks._repository.list_block_versions",
                return_value=[_active_version()],
            ),
            patch(
                "api.routes.blocks._repository.get_block_version",
                side_effect=RuntimeError("dynamo is having a day"),
            ),
        ):
            status, body, _ = _resolve(
                _event("GET", "/schemas/blocks/by-namespace/acme.editorial/config")
            )
        assert status == 503
        assert "granularity" not in body.get("data", {})

    def test_config_for_an_unclaimed_namespace_is_404(self, context):
        """A 404 here must mean "no such namespace" and nothing else.

        The caller's resolver reads an authoritative 404 as ``writeMode: direct``, so a 404
        that also covered "no config row" would make an ungoverned namespace and a
        nonexistent one the same answer.
        """
        with patch("api.routes.blocks._repository.get_block_by_namespace", return_value=None):
            status, _, _ = _resolve(
                _event("GET", "/schemas/blocks/by-namespace/nope.missing/config")
            )
        assert status == 404

    def test_a_block_with_no_config_row_answers_200_with_defaults(self, context):
        with (
            patch("api.routes.blocks._repository.get_block_by_namespace", return_value=_block()),
            patch("api.routes.blocks._repository.get_block_config", return_value=None),
            patch("api.routes.blocks._repository.list_block_versions", return_value=[]),
            patch("api.routes.blocks._repository.get_block_version", return_value=None),
        ):
            status, body, _ = _resolve(
                _event("GET", "/schemas/blocks/by-namespace/acme.editorial/config")
            )
        assert status == 200
        assert body["data"]["promotionPolicy"]["writeMode"] == "direct"
        assert body["data"]["promotionPolicy"]["requireDistinctPromoter"] is False

    def test_active_major_is_the_newest_contract_not_the_newest_major(self, context):
        """``activeMajor`` replaces V1's ``schemaBindings``.

        It must skip a draft: a draft is not pinnable by a mount and has no artifact, so
        telling a validator to use it would point it at a shape that is still moving.
        """
        with (
            patch("api.routes.blocks._repository.get_block_by_namespace", return_value=_block()),
            patch("api.routes.blocks._repository.get_block_config", return_value=BlockConfig()),
            patch(
                "api.routes.blocks._repository.list_block_versions",
                return_value=[_active_version(2), _draft_version(3)],
            ),
            patch("api.routes.blocks._repository.get_block_version", return_value=None),
        ):
            status, body, _ = _resolve(
                _event("GET", "/schemas/blocks/by-namespace/acme.editorial/config")
            )
        assert status == 200
        assert body["data"]["activeMajor"] == 2, "a draft was offered as the binding target"

    def test_a_block_with_no_active_major_reports_none(self, context):
        """Nothing to validate against is an answer, not an error.

        A block whose only major is a draft declares no contract yet, and the caller must be
        able to tell that apart from a failed lookup.
        """
        with (
            patch("api.routes.blocks._repository.get_block_by_namespace", return_value=_block()),
            patch("api.routes.blocks._repository.get_block_config", return_value=BlockConfig()),
            patch(
                "api.routes.blocks._repository.list_block_versions",
                return_value=[_draft_version(1)],
            ),
            patch("api.routes.blocks._repository.get_block_version", return_value=None),
        ):
            status, body, _ = _resolve(
                _event("GET", "/schemas/blocks/by-namespace/acme.editorial/config")
            )
        assert status == 200
        assert body["data"]["activeMajor"] is None

    def test_a_deprecated_only_block_still_names_a_resolvable_major(self, context):
        """Deprecation withdraws new mounts, not the contract existing writers validate under.

        lifecycle.json: a deprecated major is ``resolvable`` and accepts
        ``existing-assignments-only`` writes. A segment lane whose block had only
        deprecated majors bound to nothing and wrote unvalidated; ``resolvableMajor`` is
        what the writer binds to instead. ``activeMajor`` stays None so the entity-type
        authority still reads the type as withdrawn.
        """
        with (
            patch("api.routes.blocks._repository.get_block_by_namespace", return_value=_block()),
            patch("api.routes.blocks._repository.get_block_config", return_value=BlockConfig()),
            patch(
                "api.routes.blocks._repository.list_block_versions",
                return_value=[_deprecated_version(1), _deprecated_version(2), _draft_version(3)],
            ),
            patch("api.routes.blocks._repository.get_block_version", return_value=None),
        ):
            status, body, _ = _resolve(
                _event("GET", "/schemas/blocks/by-namespace/acme.editorial/config")
            )
        assert status == 200
        assert body["data"]["activeMajor"] is None
        assert body["data"]["resolvableMajor"] == 2

    def test_an_active_major_is_also_the_resolvable_one(self, context):
        with (
            patch("api.routes.blocks._repository.get_block_by_namespace", return_value=_block()),
            patch("api.routes.blocks._repository.get_block_config", return_value=BlockConfig()),
            patch(
                "api.routes.blocks._repository.list_block_versions",
                return_value=[_deprecated_version(1), _active_version(2), _draft_version(3)],
            ),
            patch("api.routes.blocks._repository.get_block_version", return_value=None),
        ):
            status, body, _ = _resolve(
                _event("GET", "/schemas/blocks/by-namespace/acme.editorial/config")
            )
        assert status == 200
        assert body["data"]["activeMajor"] == 2
        assert body["data"]["resolvableMajor"] == 2

    def test_archived_and_draft_majors_resolve_to_nothing(self, context):
        """Archived is terminal and not resolvable; a draft is not a contract yet."""
        with (
            patch("api.routes.blocks._repository.get_block_by_namespace", return_value=_block()),
            patch("api.routes.blocks._repository.get_block_config", return_value=BlockConfig()),
            patch(
                "api.routes.blocks._repository.list_block_versions",
                return_value=[_archived_version(1), _draft_version(2)],
            ),
            patch("api.routes.blocks._repository.get_block_version", return_value=None),
        ):
            status, body, _ = _resolve(
                _event("GET", "/schemas/blocks/by-namespace/acme.editorial/config")
            )
        assert status == 200
        assert body["data"]["activeMajor"] is None
        assert body["data"]["resolvableMajor"] is None

    def test_an_active_major_lookup_failure_is_503_not_no_contract(self, context):
        with (
            patch("api.routes.blocks._repository.get_block_by_namespace", return_value=_block()),
            patch("api.routes.blocks._repository.get_block_config", return_value=BlockConfig()),
            patch(
                "api.routes.blocks._repository.list_block_versions",
                side_effect=RuntimeError("dynamo is having a day"),
            ),
        ):
            status, body, _ = _resolve(
                _event("GET", "/schemas/blocks/by-namespace/acme.editorial/config")
            )
        assert status == 503
        assert "activeMajor" not in body.get("data", {})

    def test_a_config_read_failure_is_503_on_the_namespace_route(self, context):
        with (
            patch("api.routes.blocks._repository.get_block_by_namespace", return_value=_block()),
            patch(
                "api.routes.blocks._repository.get_block_config",
                side_effect=RuntimeError("dynamo is having a day"),
            ),
        ):
            status, _, _ = _resolve(
                _event("GET", "/schemas/blocks/by-namespace/acme.editorial/config")
            )
        assert status == 503

    def test_a_namespace_lookup_failure_is_503_not_404(self, context):
        """A 404 means "no such namespace"; the resolver reads it as ungoverned."""
        with patch(
            "api.routes.blocks._repository.get_block_by_namespace",
            side_effect=RuntimeError("dynamo is having a day"),
        ):
            status, _, _ = _resolve(
                _event("GET", "/schemas/blocks/by-namespace/acme.editorial/config")
            )
        assert status == 503


class TestScopeIsAFirstClassFamily:
    """A block serves one of four families: asset, entity, collection, relationship.

    ``Scope`` has carried all four since it was introduced and its docstring is explicit that they
    "use the **identical** block / mount / profile machinery as assets". None of it
    was reachable: ``Block.scope`` was an untyped ``str = "asset"`` that no route accepted, no
    serializer emitted and no validator checked, and ``GOVERNED_PLANE_SCOPES`` sat declared
    and **unused**. So the vocabulary described four families and the API could only make one.
    """

    def test_a_block_reports_its_scope(self, context):
        with (
            patch(
                "api.routes.blocks._repository.create_block_with_claim",
                side_effect=lambda ct, t, b, **_k: b,
            ),
        ):
            status, body, _ = _resolve(
                _event("POST", "/schemas/blocks", {"namespace": "acme.x", "plane": "asset"})
            )
        assert status == 201
        # Default, and serialized rather than implied: a consumer cannot filter on a field
        # the response does not carry.
        assert body["data"]["scope"] == "asset"

    #: A namespace each family will actually accept. The two ONTOLOGY scopes must carry their
    #: family qualifier (`ONTOLOGY_SCOPES`) because the Entity Service derives a bare type id
    #: by dropping it; `collection` is a storage shape and stays free-form. Spelled per scope
    #: rather than as one `acme.{scope}` template, which read as uniform while only being
    #: legal for one of the three.
    _CREATABLE_NAMESPACE = {
        "entity": "entity.acme-thing",
        "collection": "acme.collection",
        "relationship": "relationship.acme-links",
    }

    @pytest.mark.parametrize("scope", ["entity", "collection", "relationship"])
    def test_the_three_non_asset_families_are_creatable(self, context, scope):
        with (
            patch(
                "api.routes.blocks._repository.create_block_with_claim",
                side_effect=lambda ct, t, b, **_k: b,
            ),
        ):
            status, body, _ = _resolve(
                _event(
                    "POST",
                    "/schemas/blocks",
                    {
                        "namespace": self._CREATABLE_NAMESPACE[scope],
                        "plane": "asset",
                        "scope": scope,
                    },
                )
            )
        assert status == 201
        assert body["data"]["scope"] == scope

    @pytest.mark.parametrize("scope", ["entity", "collection", "relationship"])
    def test_a_non_asset_family_is_refused_on_the_segment_plane(self, context, scope):
        """The pair, not the two values independently.

        The segment plane IS a platform-injected ``timerange`` plus a granularity policy that
        decides which documents exist. An entity or a relationship has neither, so the pair is
        meaningless — and it was accepted, because nothing consulted the set that says so.
        """
        with (
            patch(
                "api.routes.blocks._repository.create_block_with_claim",
                side_effect=lambda ct, t, b, **_k: b,
            ),
        ):
            status, body, _ = _resolve(
                _event(
                    "POST",
                    "/schemas/blocks",
                    {
                        "namespace": self._CREATABLE_NAMESPACE[scope],
                        "plane": "segment",
                        "scope": scope,
                    },
                )
            )
        assert status == 422
        assert "scope" in json.dumps(body)

    def test_an_unknown_scope_is_refused(self, context):
        with (
            patch(
                "api.routes.blocks._repository.create_block_with_claim",
                side_effect=lambda ct, t, b, **_k: b,
            ),
        ):
            status, _, _ = _resolve(
                _event(
                    "POST",
                    "/schemas/blocks",
                    {"namespace": "acme.x", "plane": "asset", "scope": "sideways"},
                )
            )
        assert status == 422

    def test_the_list_filters_by_scope(self, context):
        """What the entity-view builder asks. Without it every family's blocks come back in
        one list and the caller filters client-side on a field the response did not carry."""
        blocks = [
            _block(namespace="acme.asset"),
            _block(namespace="acme.person", scope=Scope.ENTITY),
            _block(namespace="acme.mentions", scope=Scope.RELATIONSHIP),
        ]
        with patch("api.routes.blocks._repository.list_blocks", return_value=blocks):
            status, body, _ = _resolve(_event("GET", "/schemas/blocks", query={"scope": "entity"}))
        assert status == 200
        assert [b["namespace"] for b in body["data"]["items"]] == ["acme.person"]

    def test_the_by_namespace_config_carries_scope(self, context):
        """The write gate reads governance by namespace, and which family it is looking at
        changes what the answer means."""
        with (
            patch(
                "api.routes.blocks._repository.get_block_by_namespace",
                return_value=_block(scope=Scope.RELATIONSHIP),
            ),
            patch("api.routes.blocks._repository.get_block_config", return_value=None),
            patch("api.routes.blocks._repository.list_block_versions", return_value=[]),
            patch("api.routes.blocks._repository.get_block_version", return_value=None),
        ):
            status, body, _ = _resolve(
                _event("GET", "/schemas/blocks/by-namespace/acme.mentions/config")
            )
        assert status == 200
        assert body["data"]["scope"] == "relationship"


class TestAnOntologyNamespaceCarriesItsFamily:
    """`entity.person`, `relationship.mentions` — required, not conventional.

    The Entity Service's type catalog is keyed by a BARE id (`person`, `mentions`) that it
    derives by dropping this qualifier, and that vocabulary is forced: it is what the
    V1-seeded SYSTEM rows use, what a relationship contract's own `targetTypes` reference,
    and what shipped pipeline nodes ask for.

    Without the qualifier guaranteed, the derivation is not injective — a block namespaced
    `people` and one namespaced `entity.people` both yield the id `people`, so two blocks
    contend for a single catalog row and each silently overwrites the other's contract. That
    is unrecoverable after the fact (nothing records which row belonged to which block), so
    the ambiguity is refused at the point of creation rather than detected later.
    """

    @pytest.mark.parametrize("scope", ["entity", "relationship"])
    def test_an_unqualified_ontology_namespace_is_refused(self, context, scope):
        # No `relationship` here: the topology lives on the VERSION, not on block create.
        body = {"namespace": "people", "scope": scope, "plane": "asset"}
        with patch("api.routes.blocks._repository.put_block") as create:
            status, payload, _ = _resolve(_event("POST", "/schemas/blocks", body))
        assert status in (400, 422)
        assert "namespace" in json.dumps(payload)
        create.assert_not_called()

    @pytest.mark.parametrize(
        ("scope", "namespace"),
        [("entity", "entity.person"), ("relationship", "relationship.mentions")],
    )
    def test_a_qualified_ontology_namespace_is_accepted(self, context, scope, namespace):
        body = {"namespace": namespace, "scope": scope, "plane": "asset"}
        with (
            patch(
                "api.routes.blocks._repository.create_block_with_claim",
                side_effect=lambda ct, t, b, **_k: b,
            ) as create,
        ):
            status, _, _ = _resolve(_event("POST", "/schemas/blocks", body))
        assert status in (200, 201), "a compliant ontology namespace must not be refused"
        create.assert_called_once()

    @pytest.mark.parametrize(
        ("scope", "namespace"),
        [("asset", "descriptive.base"), ("asset", "analysis.sports-review")],
    )
    def test_an_asset_namespace_is_NOT_constrained(self, context, scope, namespace):
        """Deliberately narrow. Asset and collection blocks are storage shapes, not types —
        nothing derives an id from their namespace, and every shipped one (`descriptive.base`,
        `analysis.sports-review`) would be refused by a general rule."""
        with (
            patch(
                "api.routes.blocks._repository.create_block_with_claim",
                side_effect=lambda ct, t, b, **_k: b,
            ) as create,
        ):
            status, _, _ = _resolve(
                _event(
                    "POST",
                    "/schemas/blocks",
                    {"namespace": namespace, "scope": scope, "plane": "asset"},
                )
            )
        assert status in (200, 201)
        create.assert_called_once()

    @pytest.mark.parametrize(
        ("scope", "namespace"),
        [
            ("relationship", "relationship.partOf"),
            ("relationship", "relationship.part_of"),
            ("entity", "entity.media.person"),
            ("entity", "entity.-person"),
            ("entity", "entity.person-"),
            ("relationship", "entity.person"),
        ],
    )
    def test_a_non_kebab_ontology_namespace_is_schema_069(self, context, scope, namespace):
        """The name after the qualifier is ONE kebab-case token, and the qualifier is the
        block's own scope. A camelCase or dotted name would reach the Entity Service as a
        type id in a spelling no other type uses."""
        body = {"namespace": namespace, "scope": scope, "plane": "asset"}
        with patch("api.routes.blocks._repository.create_block_with_claim") as create:
            status, payload, _ = _resolve(_event("POST", "/schemas/blocks", body))
        assert status == 422
        assert "SCHEMA-069" in json.dumps(payload)
        create.assert_not_called()

    @pytest.mark.parametrize(
        "namespace", ["relationship.part-of", "relationship.same-as", "relationship.x2-y3"]
    )
    def test_a_kebab_namespace_is_accepted(self, context, namespace):
        body = {"namespace": namespace, "scope": "relationship", "plane": "asset"}
        with (
            patch(
                "api.routes.blocks._repository.create_block_with_claim",
                side_effect=lambda ct, t, b, **_k: b,
            ) as create,
        ):
            status, _, _ = _resolve(_event("POST", "/schemas/blocks", body))
        assert status in (200, 201)
        create.assert_called_once()

    def test_every_shipped_ontology_template_complies(self):
        """The rule is retroactive on shipped content, so it must not break any of it."""
        root = (
            Path(__file__).resolve().parents[4]
            / "extensions"
            / "templates"
            / "resources"
            / "schemas"
        )
        checked = 0
        for body_path in root.glob("*/*/body.json"):
            body = json.loads(body_path.read_text(encoding="utf-8"))
            scope = body.get("scope")
            if scope not in ("entity", "relationship"):
                continue
            checked += 1
            assert body["namespace"].startswith(f"{scope}."), body_path
            assert ONTOLOGY_NAMESPACE_PATTERN.fullmatch(body["namespace"]), body_path
        assert checked >= 16, f"expected the 16 shipped ontology templates, saw {checked}"


# ---------------------------------------------------------------------------
# Type-default presentation (the presentation-restore work)
# ---------------------------------------------------------------------------


class TestTypeDefaultPresentation:
    """The six type-default fields survive the block routes, bounded and gated.

    The regression this pins: `Block.presentation` used to be the NARROW record
    and the routes constructed it from an untyped dict — `extra="ignore"`
    silently dropped `pluralDisplayName`/`titleField`/`subtitleField`/
    `thumbnailField`/`listColumns`/`facetOrder`, so every imported entity type
    published without its labels, card columns and header bindings while the
    authored template said otherwise.
    """

    _TYPE_PRESENTATION = {
        "icon": "film",
        "color": "violet",
        "pluralDisplayName": "Episodes",
        "fieldDisplay": [
            {"name": "name", "job": "title"},
            {"name": "episodeNumber", "job": "subtitle"},
        ],
        "listColumns": ["name", "episodeNumber"],
        "facetOrder": ["episodeNumber"],
    }

    def _create(self, body):
        with (
            patch(
                "api.routes.blocks._repository.create_block_with_claim",
                side_effect=lambda ct, t, b, **_k: b,
            ),
        ):
            return _resolve(_event("POST", "/schemas/blocks", body))

    def test_create_preserves_every_type_default_field(self, context):
        status, body, _ = self._create(
            {
                "namespace": "entity.episode",
                "scope": "entity",
                "plane": "asset",
                "presentation": self._TYPE_PRESENTATION,
            }
        )
        assert status == 201, body
        presentation = body["data"]["presentation"]
        assert presentation["plural_display_name"] == "Episodes"
        # The jobs ride the display entries; a block read carries no pointer keys.
        assert [(e["name"], e["job"]) for e in presentation["field_display"]] == [
            ("name", "title"),
            ("episodeNumber", "subtitle"),
        ]
        assert "title_field" not in presentation
        assert presentation["list_columns"] == ["name", "episodeNumber"]
        assert presentation["facet_order"] == ["episodeNumber"]

    def test_type_fields_are_refused_on_an_asset_block(self, context):
        """SCHEMA-026, per-FIELD: `icon`/`color`/`group` stay legal on every scope."""
        status, body, _ = self._create(
            {
                "namespace": "descriptive.base2",
                "scope": "asset",
                "plane": "asset",
                "presentation": {"icon": "pen", "fieldDisplay": [{"name": "name", "job": "title"}]},
            }
        )
        assert status == 422, body
        assert "SCHEMA-026" in json.dumps(body)

    def test_rendering_fields_stay_legal_on_an_asset_block(self, context):
        status, body, _ = self._create(
            {
                "namespace": "descriptive.base2",
                "scope": "asset",
                "plane": "asset",
                "presentation": {"icon": "pen", "color": "blue", "group": "Content"},
            }
        )
        assert status == 201, body

    def test_an_unknown_presentation_key_is_refused_not_dropped(self, context):
        """The silent-loss defect, inverted: unknown keys are now a 422."""
        status, body, _ = self._create(
            {
                "namespace": "entity.episode",
                "scope": "entity",
                "plane": "asset",
                "presentation": {"titleFeild": "name"},  # the typo the old path swallowed
            }
        )
        assert status == 422, body

    def test_oversized_list_columns_is_refused(self, context):
        """The EventBridge 256KB detail cap, enforced at the edge (33 > 32)."""
        status, body, _ = self._create(
            {
                "namespace": "entity.episode",
                "scope": "entity",
                "plane": "asset",
                "presentation": {"listColumns": [f"col{i}" for i in range(33)]},
            }
        )
        assert status == 422, body

    def test_a_partial_patch_preserves_the_type_default_fields(self, context):
        """The PATCH-merge guarantee, extended to the restored half."""
        stored = _block(
            scope=Scope.ENTITY,
            namespace="entity.episode",
            presentation=Presentation(
                icon="film",
                field_display=[FieldDisplayEntry(name="name", job=FieldJob.TITLE)],
                plural_display_name="Episodes",
                list_columns=["name", "episodeNumber"],
            ),
        )
        with (
            patch("api.routes.blocks._repository.get_block", return_value=stored),
            patch("api.routes.blocks._repository.put_block", side_effect=lambda t, b, **_k: b),
            patch("api.routes.blocks._repository.list_block_versions", return_value=[]),
            patch("api.routes.blocks.record_event"),
        ):
            _status, body, _ = _resolve(
                _event("PATCH", f"/schemas/blocks/{_BLOCK}", {"presentation": {"icon": "tv"}})
            )
        presentation = body["data"]["presentation"]
        assert presentation["icon"] == "tv"
        assert [e["job"] for e in presentation["field_display"]] == ["title"]
        assert presentation["plural_display_name"] == "Episodes"
        assert presentation["list_columns"] == ["name", "episodeNumber"]

    def test_a_presentation_patch_emits_the_update_event_with_both_halves(self, context):
        stored = _block(
            scope=Scope.ENTITY,
            namespace="entity.episode",
            presentation=Presentation(
                icon="film", field_display=[FieldDisplayEntry(name="name", job=FieldJob.TITLE)]
            ),
        )
        with (
            patch("api.routes.blocks._repository.get_block", return_value=stored),
            patch("api.routes.blocks._repository.put_block", side_effect=lambda t, b, **_k: b),
            patch("api.routes.blocks._repository.list_block_versions", return_value=[]),
            patch("api.routes.blocks.record_event") as publish,
        ):
            status, _body, _ = _resolve(
                _event(
                    "PATCH",
                    f"/schemas/blocks/{_BLOCK}",
                    {"presentation": {"fieldDisplay": [{"name": "slug", "job": "title"}]}},
                )
            )
        assert status == 200
        events = [c.args[0] for c in publish.call_args_list]
        updates = [e for e in events if type(e).__name__ == "BlockPresentationUpdated"]
        assert len(updates) == 1
        event = updates[0]
        assert event.presentation["title_field"] == "slug"
        # The read-plane diff rides the event, not the consumer's stored row —
        # see the emitter's docstring for the two-queue race this closes.
        assert event.previous_presentation["title_field"] == "name"
        assert event.scope == "entity"
        assert event.status == "active"

    def test_a_no_op_presentation_patch_emits_nothing(self, context):
        stored = _block(
            scope=Scope.ENTITY,
            namespace="entity.episode",
            presentation=Presentation(
                icon="film", field_display=[FieldDisplayEntry(name="name", job=FieldJob.TITLE)]
            ),
        )
        with (
            patch("api.routes.blocks._repository.get_block", return_value=stored),
            patch("api.routes.blocks._repository.put_block", side_effect=lambda t, b, **_k: b),
            patch("api.routes.blocks._repository.list_block_versions", return_value=[]),
            patch("api.routes.blocks.record_event") as publish,
        ):
            status, _body, _ = _resolve(
                _event(
                    "PATCH",
                    f"/schemas/blocks/{_BLOCK}",
                    {"presentation": {"fieldDisplay": [{"name": "name", "job": "title"}]}},
                )
            )
        assert status == 200
        assert not [
            c
            for c in publish.call_args_list
            if type(c.args[0]).__name__ == "BlockPresentationUpdated"
        ]

    def test_a_patch_pointer_is_validated_against_the_latest_draft(self, context):
        """Opportunistic (publish stays authoritative): a draft exists, so a
        pointer naming a field it does not declare is refused now, not at publish."""
        from domain.records import BlockFieldReference, BlockVersion
        from domain.vocabulary import VersionStatus

        stored = _block(scope=Scope.ENTITY, namespace="entity.episode")
        draft = BlockVersion(
            block_id=_BLOCK,
            major=1,
            status=VersionStatus.DRAFT,
            fields=[BlockFieldReference(field_id="fld-1", name="name")],
        )
        with (
            patch("api.routes.blocks._repository.get_block", return_value=stored),
            patch("api.routes.blocks._repository.put_block") as put,
            patch("api.routes.blocks._repository.list_block_versions", return_value=[draft]),
        ):
            status, body, _ = _resolve(
                _event(
                    "PATCH",
                    f"/schemas/blocks/{_BLOCK}",
                    {"presentation": {"fieldDisplay": [{"name": "nope", "job": "title"}]}},
                )
            )
        assert status == 422, body
        assert "SCHEMA-081" in json.dumps(body)
        put.assert_not_called()


class TestThePresentationSizeBudget:
    """A backstop the per-field bounds cannot be, because `levels` has no bound.

    `levels` is `list[dict[str, Any]]` — arbitrary values, unlimited depth, no reader on
    the block path. It can push the publish event past EventBridge's 256KB cap on its own,
    and `BlockPresentationUpdated` carries presentation twice. Emission failures are
    swallowed by design, so the symptom is a type catalog that silently stops refreshing.
    """

    def _create(self, body):
        with (
            patch(
                "api.routes.blocks._repository.create_block_with_claim",
                side_effect=lambda ct, t, b, **_k: b,
            ),
        ):
            return _resolve(_event("POST", "/schemas/blocks", body))

    def test_a_realistic_presentation_is_well_inside_the_budget(self, context):
        """The budget must never refuse legitimate authoring — a shipped-shape body."""
        status, body, _ = self._create(
            {
                "namespace": "entity.episode2",
                "scope": "entity",
                "plane": "asset",
                "presentation": {
                    "icon": "film",
                    "color": "violet",
                    "pluralDisplayName": "Episodes",
                    "fieldDisplay": [
                        {"name": "name", "job": "title"},
                        {"name": "episodeNumber", "job": "subtitle"},
                    ],
                    "listColumns": ["name", "episodeNumber", "airDate", "runtimeMinutes"],
                    "facetOrder": ["airDate", "episodeNumber"],
                },
            }
        )
        assert status == 201, body

    def test_an_oversized_levels_payload_is_refused_at_the_edge(self, context):
        levels = [{"value": f"v{i}", "label": "l" * 900} for i in range(60)]
        status, body, _ = self._create(
            {
                "namespace": "entity.huge",
                "scope": "entity",
                "plane": "asset",
                "presentation": {"levels": levels},
            }
        )
        assert status == 422, body
        assert "budget" in json.dumps(body) or "bytes" in json.dumps(body)

    def test_too_many_level_entries_names_the_field(self, context):
        """A count bound so the common breach reports `levels`, not an opaque total."""
        status, body, _ = self._create(
            {
                "namespace": "entity.manylevels",
                "scope": "entity",
                "plane": "asset",
                "presentation": {"levels": [{"value": f"v{i}"} for i in range(65)]},
            }
        )
        assert status == 422, body
        assert "levels" in json.dumps(body)

    def test_a_patch_cannot_walk_past_the_budget_one_field_at_a_time(self, context):
        """Checked on the MERGED record, not the request."""
        stored = _block(
            scope=Scope.ENTITY,
            namespace="entity.episode",
            presentation=Presentation(
                levels=[{"value": f"v{i}", "label": "l" * 900} for i in range(40)]
            ),
        )
        with (
            patch("api.routes.blocks._repository.get_block", return_value=stored),
            patch("api.routes.blocks._repository.put_block") as put,
            patch("api.routes.blocks._repository.list_block_versions", return_value=[]),
        ):
            status, body, _ = _resolve(
                _event(
                    "PATCH",
                    f"/schemas/blocks/{_BLOCK}",
                    {
                        "presentation": {
                            "levels": [{"value": f"v{i}", "label": "l" * 900} for i in range(60)]
                        }
                    },
                )
            )
        assert status == 422, body
        put.assert_not_called()


class TestPointerValidationUsesBothMajors:
    """Presentation has no version axis, so one record serves two field sets.

    Readers resolve the ACTIVE major; the author is editing the DRAFT. Validating against
    either alone is wrong: draft-only blocks a correction to the live page when the draft
    drops a field, and active-only deadlocks a field rename (the new pointer cannot be set
    before publish, and publish refuses the old one). The union accepts a pointer that
    resolves in either, and publish stays authoritative for what it publishes.
    """

    def _versions(self, *, active_fields=None, draft_fields=None):
        from domain.records import BlockFieldReference, BlockVersion
        from domain.vocabulary import VersionStatus

        out = []
        if active_fields is not None:
            out.append(
                BlockVersion(
                    block_id=_BLOCK,
                    major=1,
                    status=VersionStatus.ACTIVE,
                    fields=[
                        BlockFieldReference(field_id=f"fld-a{i}", name=n)
                        for i, n in enumerate(active_fields)
                    ],
                    field_snapshot=[],
                )
            )
        if draft_fields is not None:
            out.append(
                BlockVersion(
                    block_id=_BLOCK,
                    major=2,
                    status=VersionStatus.DRAFT,
                    fields=[
                        BlockFieldReference(field_id=f"fld-d{i}", name=n)
                        for i, n in enumerate(draft_fields)
                    ],
                )
            )
        return out

    def _patch(self, versions, presentation):
        stored = _block(scope=Scope.ENTITY, namespace="entity.episode")
        with (
            patch("api.routes.blocks._repository.get_block", return_value=stored),
            patch("api.routes.blocks._repository.put_block", side_effect=lambda t, b, **_k: b),
            patch("api.routes.blocks._repository.list_block_versions", return_value=versions),
            patch("api.routes.blocks.record_event"),
        ):
            return _resolve(
                _event("PATCH", f"/schemas/blocks/{_BLOCK}", {"presentation": presentation})
            )

    def test_a_pointer_valid_only_in_the_active_major_is_accepted(self, context):
        """The live-edit case: the draft dropped `legacyName`, readers still resolve it."""
        versions = self._versions(active_fields=["legacyName"], draft_fields=["newName"])
        status, body, _ = self._patch(
            versions, {"fieldDisplay": [{"name": "legacyName", "job": "title"}]}
        )
        assert status == 200, body

    def test_a_pointer_valid_only_in_the_draft_is_accepted(self, context):
        """The rename case: staging the new pointer must not require publishing first."""
        versions = self._versions(active_fields=["legacyName"], draft_fields=["newName"])
        status, body, _ = self._patch(
            versions, {"fieldDisplay": [{"name": "newName", "job": "title"}]}
        )
        assert status == 200, body

    def test_a_pointer_in_neither_major_is_still_refused(self, context):
        """The union widens the accepted set; it does not remove the check."""
        versions = self._versions(active_fields=["legacyName"], draft_fields=["newName"])
        status, body, _ = self._patch(
            versions, {"fieldDisplay": [{"name": "ghost", "job": "title"}]}
        )
        assert status == 422, body
        assert "SCHEMA-081" in json.dumps(body)
        # The message names what IS available, from both majors.
        assert "legacyName" in json.dumps(body) and "newName" in json.dumps(body)

    def test_only_the_latest_major_of_each_status_counts(self, context):
        """An older active major's dropped field must not keep resolving forever."""
        from domain.records import BlockFieldReference, BlockVersion
        from domain.vocabulary import VersionStatus

        versions = [
            BlockVersion(
                block_id=_BLOCK,
                major=1,
                status=VersionStatus.ACTIVE,
                fields=[BlockFieldReference(field_id="fld-old", name="ancient")],
                field_snapshot=[],
            ),
            BlockVersion(
                block_id=_BLOCK,
                major=3,
                status=VersionStatus.ACTIVE,
                fields=[BlockFieldReference(field_id="fld-new", name="current")],
                field_snapshot=[],
            ),
        ]
        status, body, _ = self._patch(
            versions, {"fieldDisplay": [{"name": "ancient", "job": "title"}]}
        )
        assert status == 422, body


class TestThePresentationEventNamesTheWrittenPartition:
    """The event's ``tenant_id`` must be the partition the write LANDED in.

    The consumer uses that one field twice: as the catalog row's partition key, and — via
    ``_origin_for`` — as the row's origin classifier (``SYSTEM`` id ⇒ ``"system"``, else
    ``"tenant"``). A platform admin editing a system-origin block writes to the SYSTEM
    partition (``_write_tenant`` / ``owning_tenant_for``), so announcing the CALLER's
    tenant sent the projection to the admin's own partition instead: the SYSTEM row every
    tenant reads would never refresh — reinstating exactly the staleness this change
    exists to remove — while a spurious tenant-origin shadow row and a wrong-partition
    read-plane sweep appeared next to it.

    Reads already fall back to the system partition and writes already resolve the owner,
    so this event was the one place the rule was not applied.
    """

    def test_a_system_origin_edit_announces_the_system_partition(self, context):
        from domain.origin_fence import Origin

        stored = _block(
            scope=Scope.ENTITY,
            namespace="entity.episode",
            origin=Origin.SYSTEM,
            presentation=Presentation(
                icon="film", field_display=[FieldDisplayEntry(name="name", job=FieldJob.TITLE)]
            ),
        )
        seen_write_tenants: list[str] = []

        def _capture(tenant_id, block, **_kw):
            seen_write_tenants.append(tenant_id)
            return block

        with (
            patch("api.routes.blocks.has_platform_schema_authority", return_value=True),
            patch("api.routes.blocks._repository.get_block", return_value=stored),
            patch("api.routes.blocks._repository.put_block", side_effect=_capture),
            patch("api.routes.blocks._repository.list_block_versions", return_value=[]),
            patch("api.routes.blocks.record_event") as publish,
        ):
            status, _body, _ = _resolve(
                _event(
                    "PATCH",
                    f"/schemas/blocks/{_BLOCK}",
                    {"presentation": {"fieldDisplay": [{"name": "slug", "job": "title"}]}},
                )
            )

        assert status == 200
        updates = [
            c.args[0]
            for c in publish.call_args_list
            if type(c.args[0]).__name__ == "BlockPresentationUpdated"
        ]
        assert len(updates) == 1
        assert seen_write_tenants, "the PATCH should have written the block"
        assert updates[0].tenant_id == seen_write_tenants[0], (
            "the event must name the partition written, or the projection lands in the "
            "wrong tenant and is classified with the wrong origin"
        )
        assert updates[0].tenant_id != context.tenant_id, (
            "a system-origin edit writes the SYSTEM partition, so the event must not "
            "carry the acting admin's own tenant"
        )

    def test_a_tenant_origin_edit_still_announces_the_caller(self, context):
        """The common case is unchanged: for a tenant-owned block the two are the same."""
        stored = _block(
            scope=Scope.ENTITY,
            namespace="entity.episode",
            presentation=Presentation(
                icon="film", field_display=[FieldDisplayEntry(name="name", job=FieldJob.TITLE)]
            ),
        )
        seen_write_tenants: list[str] = []

        def _capture(tenant_id, block, **_kw):
            seen_write_tenants.append(tenant_id)
            return block

        with (
            patch("api.routes.blocks._repository.get_block", return_value=stored),
            patch("api.routes.blocks._repository.put_block", side_effect=_capture),
            patch("api.routes.blocks._repository.list_block_versions", return_value=[]),
            patch("api.routes.blocks.record_event") as publish,
        ):
            status, _body, _ = _resolve(
                _event(
                    "PATCH",
                    f"/schemas/blocks/{_BLOCK}",
                    {"presentation": {"fieldDisplay": [{"name": "slug", "job": "title"}]}},
                )
            )

        assert status == 200
        updates = [
            c.args[0]
            for c in publish.call_args_list
            if type(c.args[0]).__name__ == "BlockPresentationUpdated"
        ]
        assert updates[0].tenant_id == seen_write_tenants[0] == context.tenant_id


class TestVariantOf:
    """A producer lane declares its canonical lane by id; colour and comparison read that."""

    _CANON = "blk-aaaaaaaa-0000-4000-8000-000000000001"

    def _canonical(self, **kw) -> Block:
        return _block(**kw).model_copy(update={"block_id": self._CANON})

    def test_a_variant_is_recorded_when_the_canonical_block_matches(self, context):
        with (
            patch("api.routes.blocks._repository.get_block", return_value=self._canonical()),
            patch(
                "api.routes.blocks._repository.create_block_with_claim",
                side_effect=lambda ct, t, b, **_k: b,
            ),
        ):
            status, body, _ = _resolve(
                _event(
                    "POST",
                    "/schemas/blocks",
                    {
                        "namespace": "acme.editorial.pegasus",
                        "plane": "asset",
                        "variantOf": {"blockId": self._CANON, "method": "pegasus"},
                    },
                )
            )
        assert status == 201, body
        assert body["data"]["variantOf"] == {"blockId": self._CANON, "method": "pegasus"}

    def test_a_variant_must_share_plane_and_scope(self, context):
        with (
            patch(
                "api.routes.blocks._repository.get_block",
                return_value=self._canonical(plane=Plane.SEGMENT),
            ),
            patch(
                "api.routes.blocks._repository.create_block_with_claim",
                side_effect=lambda ct, t, b, **_k: b,
            ),
        ):
            status, body, _ = _resolve(
                _event(
                    "POST",
                    "/schemas/blocks",
                    {
                        "namespace": "acme.editorial.pegasus",
                        "plane": "asset",
                        "variantOf": {"blockId": self._CANON, "method": "pegasus"},
                    },
                )
            )
        assert status == 422

    def test_an_unknown_canonical_block_is_refused(self, context):
        with (
            patch("api.routes.blocks._repository.get_block", return_value=None),
            patch(
                "api.routes.blocks._repository.create_block_with_claim",
                side_effect=lambda ct, t, b, **_k: b,
            ),
        ):
            status, _, _ = _resolve(
                _event(
                    "POST",
                    "/schemas/blocks",
                    {
                        "namespace": "acme.editorial.pegasus",
                        "plane": "asset",
                        "variantOf": {"blockId": "blk-missing", "method": "pegasus"},
                    },
                )
            )
        assert status == 422


class TestNameHistoryRoute:
    def test_returns_the_timeline_and_the_hand_off_pointers(self, context):
        revisions = [
            {"resource": {"kind": "block", "id": _BLOCK}, "revision": 1, "name": "A"},
            {"resource": {"kind": "block", "id": _BLOCK}, "revision": 2, "name": "B"},
        ]
        stored = _block().model_copy(update={"superseded_by": "blk-new"})
        with (
            patch("api.routes.blocks._repository.get_block", return_value=stored),
            patch("api.routes.blocks._repository.list_block_name_history", return_value=revisions),
        ):
            status, body, _ = _resolve(_event("GET", f"/schemas/blocks/{_BLOCK}/name-history"))
        assert status == 200
        assert body["data"]["revisions"] == revisions
        assert body["data"]["namespace"] == "acme.editorial"
        assert body["data"]["supersededBy"] == "blk-new"

    def test_unknown_block_is_404(self, context):
        with patch("api.routes.blocks._repository.get_block", return_value=None):
            status, _, _ = _resolve(_event("GET", f"/schemas/blocks/{_BLOCK}/name-history"))
        assert status == 404


class TestCopyToNamespace:
    """The sanctioned "rename": a new block at the new namespace, the source superseded."""

    def _run(self, source: Block, body: dict, *, latest=None):
        created: list[Block] = []
        retired: list[tuple[Block, str]] = []
        put: list[Block] = []
        statuses: list[str] = []
        versions: list[Any] = []

        def _create(claim_tenant, tenant, block, **_k):
            created.append(block)
            return block

        def _superseded(tenant, block, *, superseded_by, changed_by):
            retired.append((block, superseded_by))
            return block.model_copy(update={"superseded_by": superseded_by, "name_revision": 2})

        def _get_block(tenant, block_id):
            if block_id == source.block_id:
                return source
            for b in put:
                if b.block_id == block_id:
                    return b
            return created[0] if created else None

        with (
            patch("api.routes.blocks._repository.get_block", side_effect=_get_block),
            patch("api.routes.blocks._repository.get_block_config", return_value=None),
            patch("api.routes.blocks._repository.put_block_config"),
            patch(
                "api.routes.blocks._repository.create_block_with_claim", side_effect=_create
            ) as claim,
            patch("api.routes.blocks._repository.get_block_version", return_value=latest),
            patch(
                "api.routes.blocks._repository.put_draft",
                side_effect=lambda t, v, **_k: versions.append(v) or v,
            ),
            patch(
                "api.routes.blocks._repository.put_block",
                side_effect=lambda t, b, **_k: put.append(b) or b,
            ),
            patch("api.routes.blocks._repository.record_block_superseded", side_effect=_superseded),
            patch(
                "api.routes.blocks._repository.set_block_status",
                side_effect=lambda t, b, s, at, **_k: statuses.append(s),
            ),
            patch("api.routes.blocks.record_event"),
        ):
            status, resp, _ = _resolve(_event("POST", f"/schemas/blocks/{_BLOCK}/copy", body))
        return (
            status,
            resp,
            {
                "created": created,
                "claim": claim,
                "retired": retired,
                "statuses": statuses,
                "versions": versions,
            },
        )

    def test_copies_the_shape_and_supersedes_the_source(self, context):
        from domain.records import BlockFieldReference, BlockVersion, VariantOf
        from domain.vocabulary import VersionStatus

        source = _block(namespace="acme.editorial").model_copy(
            update={
                "display_name": "Editorial",
                "latest_major": 2,
                "variant_of": VariantOf(block_id="blk-canon", method="pegasus"),
            }
        )
        latest = BlockVersion(
            block_id=_BLOCK,
            major=2,
            status=VersionStatus.ACTIVE,
            fields=[BlockFieldReference(field_id="fld-1", name="headline")],
        )
        status, resp, seen = self._run(source, {"namespace": "acme.newsroom"}, latest=latest)
        assert status == 201, resp
        data = resp["data"]
        [copy] = seen["created"]
        assert copy.block_id != _BLOCK and copy.namespace == "acme.newsroom"
        assert copy.display_name == "Editorial" and copy.supersedes == _BLOCK
        assert copy.variant_of == source.variant_of
        seen["claim"].assert_called_once()
        assert seen["claim"].call_args.args[:2] == ("t-acme", "t-acme")
        assert seen["claim"].call_args.args[2].namespace == "acme.newsroom"
        [draft] = seen["versions"]
        # A draft with no base: the copy's first publish is its 1.0.0.
        assert (draft.block_id, str(draft.status), draft.base_version) == (
            copy.block_id,
            "draft",
            None,
        )
        assert [f.name for f in draft.fields] == ["headline"]
        assert copy.latest_major == 0
        [(retired, by)] = seen["retired"]
        assert retired.block_id == _BLOCK and by == copy.block_id
        assert seen["statuses"] == ["deprecated"]
        assert data["superseded"]["supersededBy"] == copy.block_id
        assert data["review"]["pipelinesWritingTo"] == "acme.editorial"

    def test_same_namespace_is_refused(self, context):
        status, _, _ = self._run(
            _block(namespace="acme.editorial"), {"namespace": "acme.editorial"}
        )
        assert status == 422

    def test_an_ontology_copy_must_keep_a_kebab_namespace(self, context):
        source = _block(namespace="entity.episode", scope=Scope.ENTITY)
        status, payload, _ = self._run(source, {"namespace": "entity.tvEpisode"})
        assert status == 422
        assert "SCHEMA-069" in json.dumps(payload)

    def test_copy_data_is_not_available_yet(self, context):
        status, _, _ = self._run(_block(), {"namespace": "acme.newsroom", "copyData": True})
        assert status == 422

    def test_an_already_copied_block_is_refused(self, context):
        source = _block().model_copy(update={"superseded_by": "blk-x"})
        status, _, _ = self._run(source, {"namespace": "acme.newsroom"})
        assert status == 422
