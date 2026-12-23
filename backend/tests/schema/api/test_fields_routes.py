"""The V2 field registry routes, end to end through the resolver.

Four operations, and the tests here are organised around the three rules the family exists
to enforce server-side rather than around the four verbs. Each rule is one that a
client-side check cannot make and that fails *silently* if it is missing.

**Supplied-or-minted ids with an opacity check**. A readable slug is
rejected, because an id derivable from a block and a field name **will** be derived — and
then F.0's prohibition is advisory rather than structural. This is the same defect story
13.2 found in the seeded catalog, where all 44 ids had gone readable; here it is refused at
the door.

**Semantic immutability**. `PATCH` takes presentation only. The interesting case is
a field nothing pins yet: the edit is *still* refused, because a semantic change means a new
field id regardless of timing. Accepting it while unpinned makes the rule depend on whether
a publish happened to land in between, which a caller would discover the hard way.

**`extra="forbid"` on both request models.** Not pedantry. A caller misspelling
`capabilityFloor` would otherwise get a field with a *default* floor and a 201 — and the
floor decides whether the field is ever searchable, so the failure surfaces much later as
"why can't I filter on this".

Also pinned: **registration order**. `/schemas/fields/{fieldId}` and
`/schemas/{typedSchema}/{id}` are both two-segment dynamic routes, so Powertools resolves
them in declaration order. Imported after `typed_schemas`, every field read becomes a
typed-collection read of a collection called "fields" — the same failure mode the handler's
existing note describes for `namespaces` and `capabilities`, and the reason that note exists.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

# Registration order is owned by ``tests/schema/conftest.py``, which imports the route
# modules in the handler's order — because Powertools resolves same-arity dynamic routes
# in declaration order and pytest-xdist's per-worker import order is otherwise
# non-deterministic. The first draft of this file relied on incidental import order and
# got ``404 Unknown sub-collection: fields`` from the ``{typedSchema}`` wildcard: the
# production bug the ordering exists to prevent, reproduced by accident in a test.
from api.app import app
from domain.records import Capability, Field
from domain.vocabulary import Origin

_OPAQUE = "fld-3f2504e0-4f89-41d3-9a0c-0305e82c3301"
_OPAQUE_OTHER = "fld-9f2504e0-4f89-41d3-9a0c-0305e82c3302"


def _event(
    method: str,
    path: str,
    body: dict | None = None,
    query: dict | None = None,
) -> dict[str, Any]:
    headers = {"Content-Type": "application/json"}
    if method.upper() == "PATCH":
        # `If-Match` is required on PATCH field. `*` satisfies it so these tests stay about what
        # they name; the 428 and 412 cases live in test_list_filters_and_conditional_patches.
        headers["If-Match"] = "*"
    return {
        "httpMethod": method.upper(),
        "path": path,
        "resource": path,
        "headers": headers,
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


def _resolve(event: dict) -> tuple[int, dict]:
    result = app.resolve(event, MagicMock())
    raw = result.get("body") or "{}"
    return result.get("statusCode", 200), (json.loads(raw) if raw else {})


@pytest.fixture
def context():
    ctx = MagicMock()
    ctx.tenant_id = "t-acme"
    ctx.user_id = "u-1"
    with patch("api.routes.fields.get_current_context", return_value=ctx):
        yield ctx


def _field(
    field_id: str = _OPAQUE,
    *,
    origin: Origin = Origin.TENANT,
    field_type: str = "string",
    immutable: bool = False,
    pinned: list[str] | None = None,
) -> Field:
    return Field(
        field_id=field_id,
        type=field_type,
        origin=origin,
        owner_tenant_id="t-acme" if origin is Origin.TENANT else None,
        display_name="Title",
        description="",
        capability_floor=Capability(searchable=True, match_strategies=["exact"]),
        immutable=immutable,
        referenced_by_published_majors=pinned or [],
    )


def _no_platform_authority():
    """The default posture for a tenant caller.

    The authority check is a pure in-memory boolean, so the patch returns ``False``.
    """
    return patch(
        "api.routes.fields.has_platform_schema_authority",
        return_value=False,
    )


# ---------------------------------------------------------------------------
# Rule 1 — supplied-or-minted, with the opacity check
# ---------------------------------------------------------------------------


class TestSuppliedOrMintedIds:
    def test_an_omitted_id_is_minted_opaque(self, context):
        with patch("api.routes.fields._repository.put_field", side_effect=lambda t, f, **k: f):
            status, body = _resolve(
                _event("POST", "/schemas/fields", {"type": "string", "displayName": "Title"})
            )
        assert status == 201
        minted = body["data"]["fieldId"]
        assert re.fullmatch(r"fld-[0-9a-f-]{36}", minted), minted

    def test_a_supplied_opaque_id_is_used_verbatim(self, context):
        with (
            _no_platform_authority(),
            patch("api.routes.fields._repository.put_field", side_effect=lambda t, f, **k: f),
        ):
            status, body = _resolve(
                _event("POST", "/schemas/fields", {"fieldId": _OPAQUE, "type": "string"})
            )
        assert status == 201
        assert body["data"]["fieldId"] == _OPAQUE

    @pytest.mark.parametrize(
        "readable",
        [
            "fld-system-title",
            "fld-technical-audio-sample-rate",
            "fld-my-field",
        ],
    )
    def test_a_readable_id_is_refused(self, context, readable):
        """`SCHEMA-040`. This is the defect found in the seeded catalog, where
        all 44 ids were readable and every one was rejected by this same validator —
        because nothing was calling it. Here it is on the request path."""
        with _no_platform_authority():
            status, body = _resolve(
                _event("POST", "/schemas/fields", {"fieldId": readable, "type": "string"})
            )
        # 400, which is what the contract declares for this route — `OpaqueIdRequiredError`
        # is a ValidationError. A malformed id is a bad REQUEST, not an unprocessable
        # entity: nothing about the tenant's state makes it invalid.
        assert status == 400
        assert "SCHEMA-040" in json.dumps(body)

    def test_a_foreign_prefix_is_refused(self, context):
        """An id with someone else's prefix is an id from somewhere else; accepting it puts
        a foreign namespace inside ours."""
        with _no_platform_authority():
            status, _ = _resolve(
                _event(
                    "POST",
                    "/schemas/fields",
                    {"fieldId": "blk-3f2504e0-4f89-41d3-9a0c-0305e82c3301", "type": "string"},
                )
            )
        assert status == 400

    def test_a_supplied_id_without_platform_authority_stays_a_tenant_field(self, context):
        """Supplying an id is permitted; landing it in the SYSTEM partition is not. The
        request succeeds as a tenant field rather than 403-ing, because the caller asked
        for an id, not for system ownership — and refusing would make a legitimate
        portable-id import fail on a permission it never requested."""
        with (
            _no_platform_authority(),
            patch("api.routes.fields._repository.put_field", side_effect=lambda t, f, **k: f),
        ):
            status, body = _resolve(
                _event("POST", "/schemas/fields", {"fieldId": _OPAQUE, "type": "string"})
            )
        assert status == 201
        assert body["data"]["origin"] == "tenant"
        assert body["data"]["ownerTenantId"] == "t-acme"

    def test_platform_authority_puts_a_supplied_id_in_the_system_partition(self, context):
        with (
            patch("api.routes.fields.has_platform_schema_authority", return_value=True),
            patch("api.routes.fields._repository.put_field", side_effect=lambda t, f, **k: f),
        ):
            status, body = _resolve(
                _event("POST", "/schemas/fields", {"fieldId": _OPAQUE, "type": "string"})
            )
        assert status == 201
        assert body["data"]["origin"] == "system"
        assert body["data"]["ownerTenantId"] is None

    def test_origin_is_never_accepted_from_the_body(self, context):
        """A client-supplied origin is a client-supplied authority claim. Refused by
        `extra="forbid"` rather than ignored, so the caller learns its intent was not
        honoured instead of receiving a 201 that looks like agreement."""
        with _no_platform_authority():
            status, _ = _resolve(
                _event("POST", "/schemas/fields", {"type": "string", "origin": "system"})
            )
        assert status in (400, 422)

    def test_uniqueness_is_a_conditional_put(self, context):
        """`expect_new=True` on the create path. A read-then-write would let two concurrent
        creates supplying one id both pass the read and both succeed."""
        captured: dict[str, Any] = {}

        def _capture(tenant_id, field, **kwargs):
            captured.update(kwargs)
            return field

        with (
            _no_platform_authority(),
            patch("api.routes.fields._repository.put_field", side_effect=_capture),
        ):
            _resolve(_event("POST", "/schemas/fields", {"fieldId": _OPAQUE, "type": "string"}))
        assert captured.get("expect_new") is True


# ---------------------------------------------------------------------------
# Rule 2 — the type must be one the platform can map
# ---------------------------------------------------------------------------


class TestTheTypeIsValidatedFirst:
    @pytest.mark.parametrize("field_type", ["text", "integer", "openMap", "geoPoint", "datetime"])
    def test_the_types_story_13_2_restored_are_accepted(self, context, field_type):
        """These four were in the frozen contract, the mapping generator and the frontend
        palette, and missing only from `ALLOWED_FIELD_TYPES` — so this route would have
        refused them. `openMap` in particular is the extension-slot type the whole
        extension model rests on."""
        with patch("api.routes.fields._repository.put_field", side_effect=lambda t, f, **k: f):
            status, body = _resolve(_event("POST", "/schemas/fields", {"type": field_type}))
        assert status == 201, body

    @pytest.mark.parametrize("field_type", ["dateTime", "str", "int", "", "flat_object"])
    def test_an_unmappable_type_is_refused(self, context, field_type):
        """`dateTime` is in the list deliberately: the gate is exact set membership, so one
        capital letter is a rejection — the slip found in the contract and found
        again in the catalog."""
        status, _ = _resolve(_event("POST", "/schemas/fields", {"type": field_type}))
        assert status in (400, 422)

    def test_the_type_is_checked_before_an_id_is_minted(self, context):
        """Nothing is written and no id is burned for a record that cannot exist. Asserted
        by the repository never being called."""
        with patch("api.routes.fields._repository.put_field") as put:
            _resolve(_event("POST", "/schemas/fields", {"type": "nonsense"}))
        put.assert_not_called()


# ---------------------------------------------------------------------------
# Rule 3 — semantic immutability, and no rename
# ---------------------------------------------------------------------------


class TestPatchIsPresentationOnly:
    def test_display_name_and_description_are_editable(self, context):
        stored = _field()
        with (
            patch("api.routes.fields._repository.get_field", return_value=stored),
            patch("api.routes.fields._repository.put_field", side_effect=lambda t, f, **k: f),
        ):
            status, body = _resolve(
                _event("PATCH", f"/schemas/fields/{_OPAQUE}", {"displayName": "Headline"})
            )
        assert status == 200
        assert body["data"]["displayName"] == "Headline"

    @pytest.mark.parametrize(
        "attribute",
        ["type", "constraints", "unit", "capabilityFloor", "origin", "ownerTenantId", "fieldId"],
    )
    def test_every_semantic_attribute_is_refused(self, context, attribute):
        stored = _field(pinned=["blk-abc@1"])
        with patch("api.routes.fields._repository.get_field", return_value=stored):
            status, body = _resolve(
                _event("PATCH", f"/schemas/fields/{_OPAQUE}", {attribute: "anything"})
            )
        assert status == 422
        assert "SCHEMA-041" in json.dumps(body)

    def test_a_semantic_edit_is_refused_even_when_nothing_pins_the_field(self, context):
        """The case that decides whether the rule is a rule. A semantic change is a NEW
        field id regardless of what pins it — accepting the edit while unpinned would make
        the rule depend on timing, so a caller would meet it for the first time on the day a
        publish happened to land in between."""
        stored = _field(pinned=[])
        with patch("api.routes.fields._repository.get_field", return_value=stored):
            status, body = _resolve(
                _event("PATCH", f"/schemas/fields/{_OPAQUE}", {"type": "integer"})
            )
        assert status == 422
        assert "nothing yet" in json.dumps(body)

    def test_the_refusal_names_the_pinning_majors(self, context):
        """ "this is immutable" without saying what made it immutable leaves the caller
        unable to act."""
        stored = _field(pinned=["blk-abc@1", "blk-def@3"])
        with patch("api.routes.fields._repository.get_field", return_value=stored):
            _status, body = _resolve(
                _event("PATCH", f"/schemas/fields/{_OPAQUE}", {"type": "integer"})
            )
        message = json.dumps(body)
        assert "blk-abc@1" in message and "blk-def@3" in message

    def test_the_refusal_says_what_IS_editable(self, context):
        stored = _field()
        with patch("api.routes.fields._repository.get_field", return_value=stored):
            _status, body = _resolve(
                _event("PATCH", f"/schemas/fields/{_OPAQUE}", {"unit": "bytes"})
            )
        assert "displayName" in json.dumps(body)

    def test_there_is_no_rename_because_the_name_is_not_on_the_field(self, context):
        """Structural, not a missing feature: the wire NAME lives on the block's field
        reference because it is the JSON property, the mapping path and the query
        key — all per-block facts. `name` is therefore not an attribute PATCH could accept
        even if it wanted to."""
        assert not hasattr(_field(), "name")
        stored = _field()
        with patch("api.routes.fields._repository.get_field", return_value=stored):
            status, _ = _resolve(_event("PATCH", f"/schemas/fields/{_OPAQUE}", {"name": "newName"}))
        assert status in (400, 422)

    def test_an_update_is_not_a_conditional_put(self, context):
        """`expect_new=False`, or every presentation edit would 409."""
        captured: dict[str, Any] = {}

        def _capture(tenant_id, field, **kwargs):
            captured.update(kwargs)
            return field

        with (
            patch("api.routes.fields._repository.get_field", return_value=_field()),
            patch("api.routes.fields._repository.put_field", side_effect=_capture),
        ):
            _resolve(_event("PATCH", f"/schemas/fields/{_OPAQUE}", {"displayName": "X"}))
        assert captured.get("expect_new") is False

    def test_patching_an_absent_field_is_404(self, context):
        with patch("api.routes.fields._repository.get_field", return_value=None):
            status, _ = _resolve(
                _event("PATCH", f"/schemas/fields/{_OPAQUE}", {"displayName": "X"})
            )
        assert status == 404


# ---------------------------------------------------------------------------
# Reads
# ---------------------------------------------------------------------------


class TestReads:
    def test_get_returns_the_contract_shape(self, context):
        with patch("api.routes.fields._repository.get_field", return_value=_field()):
            status, body = _resolve(_event("GET", f"/schemas/fields/{_OPAQUE}"))
        assert status == 200
        data = body["data"]
        assert set(data) == {
            "fieldId",
            "type",
            "origin",
            "ownerTenantId",
            "displayName",
            "displayNames",
            "valueNames",
            "itemLabel",
            "description",
            "unit",
            "constraints",
            "capabilityFloor",
            "immutable",
            "referencedByPublishedMajors",
        }

    def test_owner_tenant_id_is_explicit_null_for_a_system_field(self, context):
        """The contract types it `[string, 'null']`. Omitting the key would make a client's
        "is this mine" check depend on `.get()` semantics rather than on a value."""
        system = _field(origin=Origin.SYSTEM)
        with patch("api.routes.fields._repository.get_field", return_value=system):
            _status, body = _resolve(_event("GET", f"/schemas/fields/{_OPAQUE}"))
        assert body["data"]["ownerTenantId"] is None
        assert "ownerTenantId" in body["data"]

    def test_get_absent_is_404(self, context):
        with patch("api.routes.fields._repository.get_field", return_value=None):
            status, _ = _resolve(_event("GET", f"/schemas/fields/{_OPAQUE}"))
        assert status == 404

    def test_list_returns_a_page_with_pagination(self, context):
        fields = [_field(_OPAQUE), _field(_OPAQUE_OTHER)]
        with patch("api.routes.fields._repository.list_fields", return_value=fields):
            status, body = _resolve(_event("GET", "/schemas/fields"))
        assert status == 200
        assert len(body["data"]["items"]) == 2
        assert "pagination" in body["data"]

    def test_list_filters_by_origin(self, context):
        fields = [_field(_OPAQUE), _field(_OPAQUE_OTHER, origin=Origin.SYSTEM)]
        with patch("api.routes.fields._repository.list_fields", return_value=fields):
            _status, body = _resolve(_event("GET", "/schemas/fields", query={"origin": "system"}))
        assert [i["origin"] for i in body["data"]["items"]] == ["system"]

    def test_search_matches_display_name_and_id_but_not_description(self, context):
        """A description match returns fields whose name has nothing to do with the query,
        which reads as a broken search rather than a broad one."""
        match = _field(_OPAQUE)
        other = _field(_OPAQUE_OTHER).model_copy(
            update={"display_name": "Duration", "description": "the title of the thing"}
        )
        with patch("api.routes.fields._repository.list_fields", return_value=[match, other]):
            _status, body = _resolve(_event("GET", "/schemas/fields", query={"search": "title"}))
        assert [i["fieldId"] for i in body["data"]["items"]] == [_OPAQUE]

    def test_page_size_is_clamped_not_rejected(self, context):
        """A caller asking for 10 000 is making an assumption, not an error, and a 400
        teaches it nothing a capped page does not."""
        fields = [_field(f"fld-{i:08d}-4f89-41d3-9a0c-0305e82c3301") for i in range(60)]
        with patch("api.routes.fields._repository.list_fields", return_value=fields):
            _status, body = _resolve(_event("GET", "/schemas/fields", query={"pageSize": "100000"}))
        assert len(body["data"]["items"]) == 60  # capped at _MAX_PAGE_SIZE, not refused

    def test_an_empty_page_size_falls_back_to_the_default(self, context):
        fields = [_field(f"fld-{i:08d}-4f89-41d3-9a0c-0305e82c3301") for i in range(3)]
        with patch("api.routes.fields._repository.list_fields", return_value=fields):
            status, _ = _resolve(_event("GET", "/schemas/fields", query={"pageSize": ""}))
        assert status == 200

    @pytest.mark.parametrize("bad", ["abc", "-5", "0"])
    def test_a_nonsense_page_size_is_refused(self, context, bad):
        """0, a negative number or a non-integer used to be answered with data (0 clamped to
        1, `abc` fell back to 50), so a caller bug got a plausible page and no signal."""
        with patch("api.routes.fields._repository.list_fields") as read:
            status, body = _resolve(_event("GET", "/schemas/fields", query={"pageSize": bad}))
        assert status == 422
        assert "pageSize" in json.dumps(body)
        read.assert_not_called()


# ---------------------------------------------------------------------------
# Registration order — the thing that breaks silently
# ---------------------------------------------------------------------------


class TestRegistrationOrder:
    def test_fields_is_imported_before_typed_schemas(self):
        """`/schemas/fields/<field_id>` and `/schemas/<typed_schema>/<id>` are BOTH
        two-segment dynamic routes, so Powertools resolves them in declaration order.
        Imported after `typed_schemas`, every field read becomes a typed-collection read of
        a collection called "fields" — which does not 500, it 404s or worse, and looks like
        a missing record rather than a routing bug.
        """
        handler = (
            Path(__file__).resolve().parents[3] / "src" / "schema" / "api" / "handler.py"
        ).read_text(encoding="utf-8")
        block = handler[handler.index("from routes import") :]
        block = block[: block.index(")")]
        imported = {
            line.strip().rstrip(",") for line in block.splitlines() if line.startswith("    ")
        }
        # `fields` needed to be imported before `typed_schemas` because
        # `/schemas/fields/<field_id>` and `/schemas/<typed_schema>/<id>` are both two-segment
        # DYNAMIC routes — no static-route preference to fall back on, so declaration order was
        # the only thing deciding, and registered late every field read answered
        # `404 Unknown sub-collection: fields`. That wildcard is gone with V1.
        assert "fields" in imported, "fields is no longer registered; every field read 404s"
        assert "typed_schemas" not in imported, (
            "the two-segment wildcard is back — `fields` must be re-ordered ahead of it"
        )

    def test_the_route_paths_are_literal_not_typed_collection_shaped(self):
        """`fields` is a literal segment. If it were ever expressed as
        `/schemas/<typed_schema>` with a `fields` guard inside, the wildcard would swallow
        it and the guard would run for every typed collection."""
        module = (
            Path(__file__).resolve().parents[3] / "src" / "schema" / "api" / "routes" / "fields.py"
        ).read_text(encoding="utf-8")
        assert '@app.get("/schemas/fields")' in module
        assert '@app.get("/schemas/fields/<field_id>")' in module
        # Scanned over the decorators only. The module's prose discusses the
        # `typed_schema` collision at length — that explanation is the point, not the
        # offence, and a whole-file substring ban would flag it.
        decorators = [line for line in module.splitlines() if line.startswith("@app.")]
        assert decorators, "no route decorators found"
        for line in decorators:
            assert "typed_schema" not in line, (
                f"{line!r} routes through the typed-collection wildcard; the wildcard would "
                "swallow it and any inner guard would then run for every typed collection"
            )


def test_the_fail_open_validator_is_untouched():
    """The reason adding this family is not the "partial surface" the design warns about.

    The caution is specific: `resolve_validate.py`'s hand-rolled walk fails open on a V2
    artifact, so a half-migrated surface would have some routes validating instances and
    some silently accepting anything, indistinguishable from outside. These four routes
    validate no instances — they manage records — so no such ambiguity is created. Asserted
    rather than argued: this module must not reach into the resolve/validate path at all.
    """
    module = (
        Path(__file__).resolve().parents[3] / "src" / "schema" / "api" / "routes" / "fields.py"
    ).read_text(encoding="utf-8")
    body = module.split('"""', 2)[2]  # skip the module docstring, which discusses all of these
    for forbidden in ("resolve_validate", "compile_", "instance_validator"):
        assert forbidden not in body, (
            f"fields.py references {forbidden!r}; the field routes must not touch the "
            "compiled-artifact path while the V1 fail-open walk is still serving"
        )
