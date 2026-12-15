"""The V2 block-version routes, where the invariants concentrate.

Seven operations. A major is the unit consumers pin, so this is the family carrying the rules
whose failure modes are silent:

**Publish returns 200 with the active major**. The version row and its
`BlockVersionPublished` outbox entry commit in one transaction (pinned by
`test_publish_transaction.py`); the mapping is generated before the write, so an unmappable
major is a 422 and never becomes active.

**The immutability point is `draft -> active`**. Four writes that are one fact:
status, the resolved `fieldSnapshot`, the `contentHash`, and the field freeze. A partial
application leaves a major claiming to be published with nothing pinned — worse than a failed
publish, because it reads as success.

**Archive is refused while any mount pins the major** (`SCHEMA-049`), with the mounts named,
and the mount check runs *before* the state check. A caller archiving an `active` major with
live mounts has two problems; being told about the state first hides the one that survives
fixing the state.

**The origin fence runs at publish**, because publish is the only point at which
references become resolved `Field` records — a `BlockFieldReference` carries an id and a name
and nothing else, so nothing earlier can answer the origin question.
"""

from __future__ import annotations

import ast
import json
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

# Registration order is owned by ``tests/schema/conftest.py`` — see ``test_fields_routes.py``.
from api.app import app
from domain.granularity_policy import GranularityPolicy
from domain.records import (
    Block,
    BlockFieldReference,
    BlockVersion,
    Capability,
    Field,
    Presentation,
)
from domain.vocabulary import BlockStatus, Origin, Plane, Scope, VersionStatus

_BLOCK = "blk-3f2504e0-4f89-41d3-9a0c-0305e82c3301"
_FIELD = "fld-9f2504e0-4f89-41d3-9a0c-0305e82c3302"
_FIELD_TWO = "fld-af2504e0-4f89-41d3-9a0c-0305e82c3303"


def _event(
    method: str, path: str, body: dict | None = None, query: dict | None = None
) -> dict[str, Any]:
    return {
        "httpMethod": method.upper(),
        "path": path,
        "resource": path,
        "headers": {"Content-Type": "application/json"},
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


def _executable(source: str) -> str:
    tree = ast.parse(source)
    for node in ast.walk(tree):
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant):
            if isinstance(node.value.value, str):
                node.value.value = ""
    return ast.unparse(tree)


_MODULE = (
    Path(__file__).resolve().parents[3] / "src" / "schema" / "api" / "routes" / "block_versions.py"
)


@pytest.fixture(autouse=True)
def _no_colliding_major():
    """The derived next major does not already exist, which is the normal case.

    `create_block_version` reads the target major before writing, because the major is
    derived from `block.latest_major` and an unconditional put aimed at a stale number
    destroyed a published major once (see
    `test_published_major_is_not_overwritten.py`). These doubles patch individual repository
    methods, so the new read has to be modelled too — defaulted to "absent" here rather than
    added to eleven call sites, and overridden by the test that asserts the refusal.
    """
    with (
        patch("api.routes.block_versions._repository.get_block_version", return_value=None),
        # Publish also advances `block.latest_major` — the counter whose failure to advance
        # was the overwrite's root cause — so the write has to be modelled here as well.
        patch("api.routes.block_versions._repository.put_block", side_effect=lambda t, b: b),
        # The counter advance is its own conditional update now.
        patch("api.routes.block_versions._repository.advance_latest_major", return_value=None),
        # Publish compares each path's type with the block's other published majors
        # (SCHEMA-065); a block with no other major has nothing to compare against.
        patch("api.routes.block_versions._repository.list_block_versions", return_value=[]),
        # Publish charges the partition's field budget (SCHEMA-067) over its other blocks;
        # an otherwise empty catalog leaves the whole budget to the block under test.
        patch("api.routes.block_versions._repository.list_blocks", return_value=[]),
    ):
        yield


@pytest.fixture
def context():
    ctx = MagicMock()
    ctx.tenant_id = "t-acme"
    ctx.user_id = "u-1"
    with patch("api.routes.block_versions.get_current_context", return_value=ctx):
        yield ctx


@pytest.fixture
def platform_context():
    """A caller with platform authority, which is what authoring a SYSTEM block now requires.

    ``has_platform_schema_authority`` is true only for a ``default``-tenant principal holding
    ``platform.schemas:admin``, so both halves are set — a ``MagicMock``'s truthy
    ``has_permission`` alone is not enough, and a test that only set the permission would pass
    for the wrong reason.

    Needed because the origin fence added for the shared V2 catalog refuses a TENANT caller
    mutating a system-origin record (``403 SCHEMA-007``). The two tests below are about the
    FIELD-level fence inside a system block (``SCHEMA-062``), which is a platform action, so
    without authority they never reach the check they exist to pin.
    """
    ctx = MagicMock()
    ctx.tenant_id = "default"
    ctx.user_id = "u-platform"
    ctx.has_permission.return_value = True
    with patch("api.routes.block_versions.get_current_context", return_value=ctx):
        yield ctx


def _block(
    *,
    plane: Plane = Plane.ASSET,
    origin: Origin = Origin.TENANT,
    latest_major: int = 0,
    scope: Scope = Scope.ASSET,
    status: BlockStatus = BlockStatus.ACTIVE,
) -> Block:
    return Block(
        block_id=_BLOCK,
        namespace="acme.editorial",
        scope=scope,
        plane=plane,
        origin=origin,
        owner_tenant_id="t-acme" if origin is Origin.TENANT else None,
        status=status,
        latest_major=latest_major,
    )


def _field(field_id: str = _FIELD, *, origin: Origin = Origin.TENANT) -> Field:
    return Field(
        field_id=field_id,
        type="string",
        origin=origin,
        owner_tenant_id="t-acme" if origin is Origin.TENANT else None,
        display_name="Title",
        capability_floor=Capability(searchable=True),
    )


def _version(
    *,
    major: int = 1,
    status: VersionStatus = VersionStatus.DRAFT,
    references: list[tuple[str, str]] | None = None,
    policy: GranularityPolicy | None = None,
    snapshot: list[Field] | None = None,
) -> BlockVersion:
    refs = references or [(_FIELD, "title")]
    return BlockVersion(
        block_id=_BLOCK,
        major=major,
        status=status,
        fields=[BlockFieldReference(field_id=fid, name=name) for fid, name in refs],
        field_snapshot=snapshot or [],
        granularity_policy=policy,
    )


def _no_dependents():
    """No dependent rows and no visible profiles, so nothing mounts the block."""
    from contextlib import ExitStack

    stack = ExitStack()
    stack.enter_context(
        patch("api.routes.block_versions._repository.list_dependents", return_value=[])
    )
    stack.enter_context(
        patch("api.routes.block_versions._repository.list_profiles", return_value=[])
    )
    return stack


def _profiles_mounting(*pins: tuple[str, str, int]):
    """Visible profiles whose mounts pin ``_BLOCK``: ``(profileId, displayName, major)``."""
    from domain.records import Mount, SchemaProfile
    from domain.vocabulary import Cardinality, MountKind

    profiles = []
    for index, (profile_id, display_name, major) in enumerate(pins):
        profile = SchemaProfile(
            profile_id=profile_id,
            display_name=display_name,
            origin=Origin.TENANT,
            owner_tenant_id="t-acme",
        )
        mount = Mount(
            mount_id=f"mnt-{index}",
            block_id=_BLOCK,
            major=major,
            kind=MountKind.PATH,
            path=f"p{index}",
            cardinality=Cardinality.ONE,
        )
        object.__setattr__(profile, "mounts", [mount])
        profiles.append(profile)
    return patch("api.routes.block_versions._repository.list_profiles", return_value=profiles)


# ---------------------------------------------------------------------------
# Create — a draft, with the plane/policy pairing
# ---------------------------------------------------------------------------


class TestCreateDraft:
    def test_a_new_major_is_a_draft(self, context):
        with (
            patch("api.routes.block_versions._repository.get_block", return_value=_block()),
            patch(
                "api.routes.block_versions._repository.put_block_version",
                side_effect=lambda t, v, **_kw: v,
            ),
        ):
            status, body = _resolve(
                _event(
                    "POST",
                    f"/schemas/blocks/{_BLOCK}/versions",
                    {"fields": [{"fieldId": _FIELD, "name": "title"}]},
                )
            )
        assert status == 201
        assert body["data"]["status"] == "draft"

    def test_the_major_is_derived_not_supplied(self, context):
        """`latest_major + 1`. A caller-chosen major would let two drafts claim one number,
        and the major is what a mount pins — so the collision surfaces as a mount resolving
        to the wrong field set, not as a create error."""
        with (
            patch(
                "api.routes.block_versions._repository.get_block",
                return_value=_block(latest_major=3),
            ),
            patch(
                "api.routes.block_versions._repository.put_block_version",
                side_effect=lambda t, v, **_kw: v,
            ),
        ):
            _status, body = _resolve(
                _event(
                    "POST",
                    f"/schemas/blocks/{_BLOCK}/versions",
                    {"fields": [{"fieldId": _FIELD, "name": "title"}]},
                )
            )
        assert body["data"]["major"] == 4

    @pytest.mark.parametrize("status", [BlockStatus.DEPRECATED, BlockStatus.ARCHIVED])
    def test_a_block_that_accepts_no_new_versions_refuses_a_draft(self, context, status):
        """lifecycle.json: `deprecated` and `archived` carry `acceptsNewVersions: false`.
        The route read only the per-major lifecycle, so a deprecated block still took a
        fresh major and the governance signal changed nothing."""
        with (
            patch(
                "api.routes.block_versions._repository.get_block",
                return_value=_block(status=status, latest_major=2),
            ),
            patch("api.routes.block_versions._repository.put_block_version") as put,
        ):
            http_status, body = _resolve(
                _event(
                    "POST",
                    f"/schemas/blocks/{_BLOCK}/versions",
                    {"fields": [{"fieldId": _FIELD, "name": "title"}]},
                )
            )
        assert http_status == 409
        assert body["error"]["code"] == "SCHEMA-064"
        assert status.value in body["error"]["message"]
        put.assert_not_called()

    def test_a_supplied_major_is_refused(self, context):
        with patch("api.routes.block_versions._repository.get_block", return_value=_block()):
            status, _ = _resolve(
                _event(
                    "POST",
                    f"/schemas/blocks/{_BLOCK}/versions",
                    {"major": 7, "fields": [{"fieldId": _FIELD, "name": "title"}]},
                )
            )
        assert status in (400, 422)

    def test_a_draft_carries_no_snapshot(self, context):
        """The record validator refuses one, because a snapshot before publication pins
        values still being edited."""
        with (
            patch("api.routes.block_versions._repository.get_block", return_value=_block()),
            patch(
                "api.routes.block_versions._repository.put_block_version",
                side_effect=lambda t, v, **_kw: v,
            ),
        ):
            _status, body = _resolve(
                _event(
                    "POST",
                    f"/schemas/blocks/{_BLOCK}/versions",
                    {"fields": [{"fieldId": _FIELD, "name": "title"}]},
                )
            )
        assert body["data"]["fieldSnapshot"] == []
        assert body["data"]["contentHash"] == ""
        assert body["data"]["publishedAt"] is None

    def test_an_empty_field_list_is_refused(self, context):
        """A major declaring nothing is indistinguishable from a block nobody populated."""
        with patch("api.routes.block_versions._repository.get_block", return_value=_block()):
            status, _ = _resolve(
                _event("POST", f"/schemas/blocks/{_BLOCK}/versions", {"fields": []})
            )
        assert status in (400, 422)

    def test_a_duplicate_field_name_is_schema_045(self, context):
        """`(blockId, major, name)` uniqueness, enforced INSIDE the single item write by the
        record's own validator rather than against a GSI — a GSI is neither unique nor
        strongly consistent, so a check-then-write against one admits two ids under one name
        on concurrent creates."""
        with patch("api.routes.block_versions._repository.get_block", return_value=_block()):
            status, body = _resolve(
                _event(
                    "POST",
                    f"/schemas/blocks/{_BLOCK}/versions",
                    {
                        "fields": [
                            {"fieldId": _FIELD, "name": "title"},
                            {"fieldId": _FIELD_TWO, "name": "title"},
                        ]
                    },
                )
            )
        assert status == 422
        assert "SCHEMA-045" in json.dumps(body)

    def test_a_reference_carries_no_major(self, context):
        """No `FieldVersion` record exists, so there is no version to pin. Refused
        rather than ignored: a caller pinning `@2` believes it got version 2."""
        with patch("api.routes.block_versions._repository.get_block", return_value=_block()):
            status, _ = _resolve(
                _event(
                    "POST",
                    f"/schemas/blocks/{_BLOCK}/versions",
                    {"fields": [{"fieldId": _FIELD, "name": "title", "major": 2}]},
                )
            )
        assert status in (400, 422)


class TestThePlanePolicyPairing:
    def test_a_segment_block_without_a_policy_is_schema_046(self, context):
        """The policy decides WHICH DOCUMENTS EXIST, so a lane without one has its retrieval
        grain left to inference."""
        with patch(
            "api.routes.block_versions._repository.get_block",
            return_value=_block(plane=Plane.SEGMENT),
        ):
            status, body = _resolve(
                _event(
                    "POST",
                    f"/schemas/blocks/{_BLOCK}/versions",
                    {"fields": [{"fieldId": _FIELD, "name": "label"}]},
                )
            )
        assert status == 422
        assert "SCHEMA-046" in json.dumps(body)

    def test_an_asset_block_carrying_a_policy_is_schema_047(self, context):
        """Coalescing is a segment-plane concept — an asset has no source facts to turn into
        units, so the policy would be configuration nothing reads."""
        with patch("api.routes.block_versions._repository.get_block", return_value=_block()):
            status, body = _resolve(
                _event(
                    "POST",
                    f"/schemas/blocks/{_BLOCK}/versions",
                    {
                        "fields": [{"fieldId": _FIELD, "name": "title"}],
                        "granularityPolicy": {"enabled": False, "policyVersion": 1},
                    },
                )
            )
        assert status == 422
        assert "SCHEMA-047" in json.dumps(body)

    def test_the_two_codes_are_distinct(self):
        """Opposite remedies — 046 means "declare one", 047 means "remove it". A shared code
        would make the message the only way to tell, and a client branching on the code would
        branch wrong half the time."""
        code = _executable(_MODULE.read_text(encoding="utf-8"))
        assert "MissingGranularityPolicyError" in code
        assert "UnexpectedGranularityPolicyError" in code

    def test_a_segment_block_with_a_policy_succeeds(self, context):
        with (
            patch(
                "api.routes.block_versions._repository.get_block",
                return_value=_block(plane=Plane.SEGMENT),
            ),
            patch(
                "api.routes.block_versions._repository.put_block_version",
                side_effect=lambda t, v, **_kw: v,
            ),
        ):
            status, body = _resolve(
                _event(
                    "POST",
                    f"/schemas/blocks/{_BLOCK}/versions",
                    {
                        "fields": [{"fieldId": _FIELD, "name": "label"}],
                        "granularityPolicy": {"enabled": False, "policyVersion": 1},
                    },
                )
            )
        assert status == 201, body
        assert body["data"]["granularityPolicy"] is not None


class TestTheGranularityPolicyWireContract:
    """The camelCase body a caller sends must be the policy that gets stored.

    ``granularityPolicy`` was annotated ``dict[str, Any]`` and handed straight to
    ``GranularityPolicy(**raw)``. ``GranularityPolicy`` is an ``InternalModel`` — pure
    snake_case, ``extra="ignore"`` — so every camelCase key the platform documents was
    silently DROPPED. ``enabled`` survived, being spelled the same in both conventions, so
    the lane stored ``enabled: true`` with a zero-length window, answered 201, published
    202, and coalesced nothing. Before the fix, a policy sent
    with ``targetDurationMs: 18000`` and ``phrasePaddingMs: 5000`` surfaced at
    ``GET /schemas/namespaces/{ns}/config`` as ``target 0 | padding 0 | textFields []``.

    That is the module standard's exact failure: configuration that reports itself as
    configured while doing nothing.
    """

    _POLICY = {
        "enabled": True,
        "policyVersion": 2,
        "targetDurationMs": 18000,
        "minimumDurationMs": 5000,
        "maximumDurationMs": 40000,
        "boundaryStrategy": "source_aligned",
        "phrasePaddingMs": 5000,
        "textFields": ["label"],
    }

    def _create(self, policy: dict[str, Any], fields: list[dict] | None = None):
        with (
            patch(
                "api.routes.block_versions._repository.get_block",
                return_value=_block(plane=Plane.SEGMENT),
            ),
            patch(
                "api.routes.block_versions._repository.put_block_version",
                side_effect=lambda t, v, **_kw: v,
            ),
        ):
            return _resolve(
                _event(
                    "POST",
                    f"/schemas/blocks/{_BLOCK}/versions",
                    {
                        "fields": fields or [{"fieldId": _FIELD, "name": "label"}],
                        "granularityPolicy": policy,
                    },
                )
            )

    def test_camel_case_keys_are_stored_not_dropped(self, context):
        status, body = self._create(self._POLICY)
        assert status == 201, body
        stored = body["data"]["granularityPolicy"]
        assert stored["targetDurationMs"] == 18000
        assert stored["minimumDurationMs"] == 5000
        assert stored["maximumDurationMs"] == 40000
        assert stored["phrasePaddingMs"] == 5000
        assert stored["boundaryStrategy"] == "source_aligned"
        assert stored["policyVersion"] == 2
        assert stored["textFields"] == ["label"]

    def test_the_response_is_camel_case_so_a_read_back_is_resubmittable(self, context):
        """``model_dump(by_alias=True)`` on an ``InternalModel`` is a no-op — it emitted
        ``target_duration_ms``, which is not a key this route accepts. A GET whose shape is
        not a valid POST body is a contract a client cannot round-trip."""
        status, body = self._create(self._POLICY)
        assert status == 201, body
        stored = body["data"]["granularityPolicy"]
        assert "target_duration_ms" not in stored
        assert set(stored) == set(_WIRE_POLICY_KEYS)

    def test_a_mistyped_key_is_refused_rather_than_defaulted(self, context):
        """The first attempt at this on a UAT environment sent ``targetSeconds``/``maxSeconds``.
        Under ``extra="ignore"`` that stored a disabled default and answered 201."""
        status, body = self._create({"enabled": True, "targetSeconds": 18, "maxSeconds": 40})
        assert status == 400, body

    def test_the_body_rules_run_on_the_v2_path_too(self, context):
        """``GranularityPolicy(**raw)`` skipped ``validate_granularity_policy`` entirely, so
        a window that cannot emit its own target was accepted here while V1 refused it."""
        status, body = self._create({**self._POLICY, "maximumDurationMs": 9000})
        assert status in (400, 422), body
        assert "maximum_duration_ms" in json.dumps(body)

    def test_an_unimplemented_boundary_strategy_is_refused(self, context):
        status, body = self._create({**self._POLICY, "boundaryStrategy": "semantic"})
        assert status in (400, 422), body

    def test_padding_wider_than_a_unit_is_refused(self, context):
        """Padding a whole unit copies a full neighbour into the phrase surface rather than
        keeping a straddling phrase matchable."""
        status, body = self._create({**self._POLICY, "phrasePaddingMs": 18000})
        assert status in (400, 422), body

    def test_a_role_naming_an_undeclared_field_is_refused(self, context):
        """``textFields: ["transcript"]`` on a major whose field is named ``label``
        concatenates nothing. The unit is searchably empty and no error says so."""
        status, body = self._create({**self._POLICY, "textFields": ["transcript"]})
        assert status in (400, 422), body
        assert "transcript" in json.dumps(body)

    def test_timerange_needs_no_declaration(self, context):
        """Platform-owned and present on every segment unit. V2 majors do not carry it as a
        reference, so requiring a declaration would refuse the one correct way to route it
        to ``_source``."""
        status, body = self._create({**self._POLICY, "memberFields": ["timerange"]})
        assert status == 201, body
        assert body["data"]["granularityPolicy"]["memberFields"] == ["timerange"]

    def test_one_serializer_serves_every_route(self):
        """The routes that serialize this policy do it through ONE function.

        Two serializers for one document is how a consumer comes to read ``targetDurationMs``
        from one lane and ``target_duration_ms`` from another. The third route this used to
        check — V1's namespace config — is deleted, so the pair is now the block-version module
        and the by-namespace block config, and what is asserted is that neither hand-rolls its
        own.
        """
        blocks = (
            Path(__file__).resolve().parents[3] / "src/schema/api/routes/blocks.py"
        ).read_text(encoding="utf-8")
        version_module = _MODULE.read_text(encoding="utf-8")
        assert "granularity_policy_wire" in blocks
        assert "granularity_policy_wire" in version_module
        for module_name, source in (("blocks.py", blocks), ("block_versions.py", version_module)):
            assert "def _granularity_wire" not in source, (
                f"{module_name} declares its own granularity serializer; the wire shape has one "
                "owner in `models.granularity_policy_wire`."
            )


#: Every key :func:`models.granularity_policy_wire` emits. Named here rather than derived
#: from the function so a key silently disappearing from the wire fails a test.
_WIRE_POLICY_KEYS = (
    "enabled",
    "policyVersion",
    "targetDurationMs",
    "minimumDurationMs",
    "maximumDurationMs",
    "boundaryStrategy",
    "boundarySnapToleranceMs",
    "inclusionThreshold",
    "emitPartialFinalUnit",
    "phrasePaddingMs",
    "textFields",
    "correlationFields",
    "aggregateFields",
    "memberFields",
)


# ---------------------------------------------------------------------------
# Publish — 200, the snapshot, and the origin fence
# ---------------------------------------------------------------------------


class TestPublish:
    def _publishing(
        self,
        version: BlockVersion,
        block: Block | None = None,
        fields: dict[str, Field] | None = None,
    ):
        resolved = fields if fields is not None else {_FIELD: _field()}
        return (
            patch(
                "api.routes.block_versions._repository.get_block",
                return_value=block or _block(),
            ),
            patch(
                "api.routes.block_versions._repository.get_block_version",
                return_value=version,
            ),
            patch(
                "api.routes.block_versions._repository.get_field",
                side_effect=lambda t, fid: resolved.get(fid),
            ),
            patch(
                "api.routes.block_versions._repository.put_block_version",
                side_effect=lambda t, v, **_kw: v,
            ),
        )

    def test_publish_is_200_with_the_active_major(self, context):
        """The version row and its outbox entry commit together, so the major is active when
        the response is sent."""
        a, b, c, d = self._publishing(_version())
        with a, b, c, d:
            status, _ = _resolve(_event("POST", f"/schemas/blocks/{_BLOCK}/versions/1/publish"))
        assert status == 200

    def _relationship_version(self, pairs: list[tuple[str, str]]) -> BlockVersion:
        from domain.records import EndpointPair, RelationshipSpec

        version = _version()
        return version.model_copy(
            update={
                "relationship": RelationshipSpec(
                    source_types=["production-scene"],
                    target_types=["location", "production-set"],
                    cardinality="many_to_many",
                    reverse_label="Used by",
                    endpoint_pairs=[EndpointPair(source=s, target=t) for s, t in pairs],
                )
            }
        )

    def test_a_relationship_major_whose_pairs_strand_a_type_is_refused_at_publish(self, context):
        """publish is where the contract must be complete. A target listed in no
        pair could never be linked while every picker still offered it."""
        version = self._relationship_version([("production-scene", "location")])
        a, b, c, d = self._publishing(version, block=_block(scope=Scope.RELATIONSHIP))
        with a, b, c, d:
            status, body = _resolve(_event("POST", f"/schemas/blocks/{_BLOCK}/versions/1/publish"))
        assert status == 422
        assert "SCHEMA-023" in json.dumps(body)
        assert "production-set" in json.dumps(body)

    def test_a_relationship_publish_carries_the_edge_field_summary(self, context):
        """the Entity Service stores the summary on the RELTYPE# row, so the link
        path checks an edge's values without reading the block back."""
        version = self._relationship_version(
            [("production-scene", "location"), ("production-scene", "production-set")]
        )
        published: list[Any] = []
        a, b, c, d = self._publishing(version, block=_block(scope=Scope.RELATIONSHIP))
        with (
            a,
            b,
            c,
            d,
            patch(
                "api.routes.block_versions._repository.put_block_version",
                side_effect=lambda t, v, **kw: (published.extend(kw.get("outbox") or []), v)[1],
            ),
        ):
            status, _ = _resolve(_event("POST", f"/schemas/blocks/{_BLOCK}/versions/1/publish"))
        assert status == 200
        (entry,) = published
        assert json.loads(entry.event.detail_json)["fields"] == [
            {
                "name": "title",
                "display_name": "Title",
                "type": "string",
                "allowed_values": None,
                "required": False,
                "editable": True,
                "system_defined": False,
            }
        ]

    def test_an_asset_publish_carries_no_field_summary(self, context):
        published: list[Any] = []
        a, b, c, d = self._publishing(_version())
        with (
            a,
            b,
            c,
            d,
            patch(
                "api.routes.block_versions._repository.put_block_version",
                side_effect=lambda t, v, **kw: (published.extend(kw.get("outbox") or []), v)[1],
            ),
        ):
            _resolve(_event("POST", f"/schemas/blocks/{_BLOCK}/versions/1/publish"))
        (entry,) = published
        assert json.loads(entry.event.detail_json)["fields"] is None

    def test_publish_writes_the_snapshot_the_hash_and_the_timestamp_together(self, context):
        """THE immutability point — four writes that are one fact. A partial
        application leaves a major claiming to be published with nothing pinned, which reads
        as success."""
        a, b, c, d = self._publishing(_version())
        with a, b, c, d:
            _status, body = _resolve(_event("POST", f"/schemas/blocks/{_BLOCK}/versions/1/publish"))
        version = body["data"]["version"]
        assert version["status"] == "active"
        assert len(version["fieldSnapshot"]) == 1
        assert version["fieldSnapshot"][0]["fieldId"] == _FIELD
        assert version["contentHash"]
        assert version["publishedAt"]

    def test_the_content_hash_covers_the_snapshot(self, context):
        """Two majors with the same references but different resolved fields must not share a
        hash — the hash is what makes pin-major/resolve-at-read a versioning scheme rather
        than a convention."""
        hashes = []
        for field_type in ("string", "integer"):
            resolved = _field()
            resolved = resolved.model_copy(update={"type": field_type})
            a, b, c, d = self._publishing(_version(), fields={_FIELD: resolved})
            with a, b, c, d:
                _status, body = _resolve(
                    _event("POST", f"/schemas/blocks/{_BLOCK}/versions/1/publish")
                )
            hashes.append(body["data"]["version"]["contentHash"])
        assert hashes[0] != hashes[1]

    def test_a_member_tightening_that_widens_is_refused_at_publish(self, context):
        """Publish is where member tightenings become contract, against the field records."""
        closed = _field().model_copy(update={"type": "enum", "constraints": {"enum": ["a", "b"]}})
        version = _version()
        version.fields[0].tightenings = {"enum": ["a", "z"]}
        a, b, c, d = self._publishing(version, fields={_FIELD: closed})
        with a, b, c, d:
            status, body = _resolve(_event("POST", f"/schemas/blocks/{_BLOCK}/versions/1/publish"))
        assert status == 422
        assert "closed vocabulary" in json.dumps(body)

    def test_a_dangling_field_reference_is_refused(self, context):
        """Publishing would snapshot nothing for it and produce a major that resolves to
        fewer fields than it declares — which no consumer could detect."""
        a, b, c, d = self._publishing(_version(), fields={})
        with a, b, c, d:
            status, body = _resolve(_event("POST", f"/schemas/blocks/{_BLOCK}/versions/1/publish"))
        assert status == 422
        assert _FIELD in json.dumps(body)

    def test_an_incomplete_relationship_contract_is_refused_at_publish(self, context):
        """A draft may hold a partial contract; publishing one with no target types would
        announce a relationship type the Entity Service can never link (SCHEMA-023)."""
        from domain.records import RelationshipSpec

        version = _version().model_copy(
            update={
                "relationship": RelationshipSpec(
                    source_types=["person"], target_types=[], reverse_label="hasPart"
                )
            }
        )
        a, b, c, d = self._publishing(version, block=_block(scope=Scope.RELATIONSHIP))
        with a, b, c, d:
            status, body = _resolve(_event("POST", f"/schemas/blocks/{_BLOCK}/versions/1/publish"))
        assert status == 422
        assert "SCHEMA-023" in json.dumps(body)
        assert "targetType" in json.dumps(body)

    def test_a_complete_relationship_contract_publishes(self, context):
        from domain.records import RelationshipSpec

        version = _version().model_copy(
            update={
                "relationship": RelationshipSpec(
                    source_types=["location"],
                    target_types=["location"],
                    cardinality="many_to_one",
                    reverse_label="hasPart",
                    hierarchy=True,
                )
            }
        )
        a, b, c, d = self._publishing(version, block=_block(scope=Scope.RELATIONSHIP))
        with a, b, c, d:
            status, _ = _resolve(_event("POST", f"/schemas/blocks/{_BLOCK}/versions/1/publish"))
        assert status == 200

    def test_the_origin_fence_runs_at_publish(self, platform_context):
        """A SYSTEM block may not include a tenant-origin field, and publish is
        the ONLY point the question is answerable — a `BlockFieldReference` carries an id and
        a name and nothing else."""
        a, b, c, d = self._publishing(
            _version(),
            block=_block(origin=Origin.SYSTEM),
            fields={_FIELD: _field(origin=Origin.TENANT)},
        )
        with a, b, c, d:
            status, body = _resolve(_event("POST", f"/schemas/blocks/{_BLOCK}/versions/1/publish"))
        assert status == 422
        assert "SCHEMA-062" in json.dumps(body)

    def test_a_system_block_of_system_fields_publishes(self, platform_context):
        a, b, c, d = self._publishing(
            _version(),
            block=_block(origin=Origin.SYSTEM),
            fields={_FIELD: _field(origin=Origin.SYSTEM)},
        )
        with a, b, c, d:
            status, _ = _resolve(_event("POST", f"/schemas/blocks/{_BLOCK}/versions/1/publish"))
        assert status == 200

    def test_a_tenant_block_may_publish_a_system_field(self, context):
        """The fence runs one way: referencing a canonical system field is what the registry
        exists for."""
        a, b, c, d = self._publishing(_version(), fields={_FIELD: _field(origin=Origin.SYSTEM)})
        with a, b, c, d:
            status, _ = _resolve(_event("POST", f"/schemas/blocks/{_BLOCK}/versions/1/publish"))
        assert status == 200

    @pytest.mark.parametrize(
        "status_value",
        [VersionStatus.ACTIVE, VersionStatus.DEPRECATED, VersionStatus.ARCHIVED],
    )
    def test_republishing_is_schema_048(self, context, status_value):
        """Its own code rather than the generic transition refusal: "not a draft" is the most
        likely publish failure and its remedy — open a new major — differs from every other
        transition refusal."""
        a, b, c, d = self._publishing(_version(status=status_value))
        with a, b, c, d:
            status, body = _resolve(_event("POST", f"/schemas/blocks/{_BLOCK}/versions/1/publish"))
        assert status == 422
        assert "SCHEMA-048" in json.dumps(body)

    def test_the_response_carries_no_mount_verdicts(self, context):
        """Per-mount advance/hold verdicts were dropped, not stubbed: a key that is
        always empty reads as "nothing was held" when nothing was ever checked."""
        a, b, c, d = self._publishing(_version())
        with a, b, c, d:
            _status, body = _resolve(_event("POST", f"/schemas/blocks/{_BLOCK}/versions/1/publish"))
        assert "mountVerdicts" not in body["data"]
        assert "breakingChanges" in body["data"]


# ---------------------------------------------------------------------------
# Deprecate and archive
# ---------------------------------------------------------------------------


class TestDeprecate:
    def test_an_active_major_deprecates(self, context):
        with (
            patch("api.routes.block_versions._repository.get_block", return_value=_block()),
            patch(
                "api.routes.block_versions._repository.get_block_version",
                return_value=_version(status=VersionStatus.ACTIVE),
            ),
            patch(
                "api.routes.block_versions._repository.put_block_version",
                side_effect=lambda t, v, **_kw: v,
            ),
        ):
            status, body = _resolve(
                _event("POST", f"/schemas/blocks/{_BLOCK}/versions/1/deprecate")
            )
        assert status == 200
        assert body["data"]["status"] == "deprecated"

    def test_deprecation_is_announced_on_the_bus(self, context):
        """lifecycle.json: every transition emits — a transition that emits
        nothing cannot be observed. This one went unbuilt for a while."""
        with (
            patch("api.routes.block_versions._repository.get_block", return_value=_block()),
            patch(
                "api.routes.block_versions._repository.get_block_version",
                return_value=_version(status=VersionStatus.ACTIVE),
            ),
            patch(
                "api.routes.block_versions._repository.put_block_version",
                side_effect=lambda t, v, **_kw: v,
            ),
            patch("api.routes.block_versions.record_event") as publish,
        ):
            status, _ = _resolve(_event("POST", f"/schemas/blocks/{_BLOCK}/versions/1/deprecate"))
        assert status == 200
        event = publish.call_args.args[0]
        assert event.detail_type == "BlockVersionDeprecated"
        assert event.block_id == _BLOCK
        assert event.major == 1
        assert event.tenant_id == "t-acme"

    def test_a_refused_deprecation_announces_nothing(self, context):
        with (
            patch("api.routes.block_versions._repository.get_block", return_value=_block()),
            patch(
                "api.routes.block_versions._repository.get_block_version",
                return_value=_version(status=VersionStatus.DRAFT),
            ),
            patch("api.routes.block_versions._repository.put_block_version"),
            patch("api.routes.block_versions.record_event") as publish,
        ):
            _resolve(_event("POST", f"/schemas/blocks/{_BLOCK}/versions/1/deprecate"))
        publish.assert_not_called()

    def test_a_draft_cannot_be_deprecated(self, context):
        """Not in the contract's transition table — a draft is withdrawn, not deprecated,
        because deprecation is a signal to consumers and a draft has none."""
        with (
            patch("api.routes.block_versions._repository.get_block", return_value=_block()),
            patch(
                "api.routes.block_versions._repository.get_block_version",
                return_value=_version(status=VersionStatus.DRAFT),
            ),
            patch("api.routes.block_versions._repository.put_block_version") as put,
        ):
            status, body = _resolve(
                _event("POST", f"/schemas/blocks/{_BLOCK}/versions/1/deprecate")
            )
        assert status == 422
        assert "SCHEMA-059" in json.dumps(body)
        put.assert_not_called()


class TestArchive:
    def test_a_deprecated_major_with_no_mounts_archives(self, context):
        with (
            patch("api.routes.block_versions._repository.get_block", return_value=_block()),
            patch(
                "api.routes.block_versions._repository.get_block_version",
                return_value=_version(status=VersionStatus.DEPRECATED),
            ),
            _no_dependents(),
            patch(
                "api.routes.block_versions._repository.put_block_version",
                side_effect=lambda t, v, **_kw: v,
            ),
        ):
            status, body = _resolve(_event("POST", f"/schemas/blocks/{_BLOCK}/versions/1/archive"))
        assert status == 200
        assert body["data"]["status"] == "archived"

    def test_a_major_archive_is_announced_but_it_is_the_versions_event_not_the_blocks(
        self, context
    ):
        """`BlockVersionArchived`, not `BlockArchived`: archiving major 1 after an update
        minted major 2 is housekeeping on a block that is as alive as ever. The block-level
        removal signal (which Templates lineage keys on) fires from the block PATCH."""
        with (
            patch("api.routes.block_versions._repository.get_block", return_value=_block()),
            patch(
                "api.routes.block_versions._repository.get_block_version",
                return_value=_version(status=VersionStatus.DEPRECATED),
            ),
            _no_dependents(),
            patch(
                "api.routes.block_versions._repository.put_block_version",
                side_effect=lambda t, v, **_kw: v,
            ),
            patch("api.routes.block_versions.record_event") as publish,
        ):
            status, _ = _resolve(_event("POST", f"/schemas/blocks/{_BLOCK}/versions/1/archive"))
        assert status == 200
        event = publish.call_args.args[0]
        assert event.detail_type == "BlockVersionArchived"
        assert event.block_id == _BLOCK
        assert event.major == 1

    def test_a_pinned_major_is_schema_049_and_the_profiles_are_named(self, context):
        """A hard precondition, not a warning: archiving out from under a live mount leaves
        instances validating against a major that can no longer be resolved, and the symptom
        is a validation failure on data that was correct when written.

        Reproduced on dev before the fix: the guard read `BLOCKMAJOR#` dependency rows that
        nothing writes, so a deprecated major mounted by a profile archived with a 200. The
        guard now scans the visible profiles' mounts, and names each profile by display name
        and id."""
        with (
            patch("api.routes.block_versions._repository.get_block", return_value=_block()),
            patch(
                "api.routes.block_versions._repository.get_block_version",
                return_value=_version(status=VersionStatus.DEPRECATED),
            ),
            patch("api.routes.block_versions._repository.list_dependents", return_value=[]),
            _profiles_mounting(("prf-a", "Video", 1), ("prf-b", "Audio", 1)),
            patch("api.routes.block_versions._repository.put_block_version") as put,
            patch("api.routes.block_versions.record_event") as publish,
        ):
            status, body = _resolve(_event("POST", f"/schemas/blocks/{_BLOCK}/versions/1/archive"))
        assert status == 409
        message = json.dumps(body)
        assert "SCHEMA-049" in message
        assert "prf-a" in message and "prf-b" in message
        assert "Video" in message and "Audio" in message
        put.assert_not_called()
        publish.assert_not_called()

    def test_a_mount_at_another_major_does_not_block_the_archive(self, context):
        """The guard is per major: a profile that moved to @2 no longer depends on @1."""
        with (
            patch("api.routes.block_versions._repository.get_block", return_value=_block()),
            patch(
                "api.routes.block_versions._repository.get_block_version",
                return_value=_version(status=VersionStatus.DEPRECATED),
            ),
            _profiles_mounting(("prf-a", "Video", 2)),
            patch(
                "api.routes.block_versions._repository.put_block_version",
                side_effect=lambda t, v, **_kw: v,
            ),
            patch("api.routes.block_versions.record_event"),
        ):
            status, _ = _resolve(_event("POST", f"/schemas/blocks/{_BLOCK}/versions/1/archive"))
        assert status == 200

    def test_the_guard_does_not_read_the_dead_dependency_index(self):
        """`BLOCKMAJOR#` rows were never written; reading them is what made the guard dead."""
        code = _executable(_MODULE.read_text(encoding="utf-8"))
        assert "BLOCKMAJOR#" not in code

    def test_an_active_major_cannot_be_archived_directly(self, context):
        """`SCHEMA-050`. The intermediate state is what gives consumers a window to move
        off."""
        with (
            patch("api.routes.block_versions._repository.get_block", return_value=_block()),
            patch(
                "api.routes.block_versions._repository.get_block_version",
                return_value=_version(status=VersionStatus.ACTIVE),
            ),
            _no_dependents(),
            patch("api.routes.block_versions._repository.put_block_version") as put,
        ):
            status, body = _resolve(_event("POST", f"/schemas/blocks/{_BLOCK}/versions/1/archive"))
        assert status == 422
        assert "SCHEMA-050" in json.dumps(body)
        put.assert_not_called()

    def test_the_mount_check_runs_before_the_state_check(self, context):
        """A caller archiving an ACTIVE major with live mounts has two problems. Reporting
        the state first hides the one that survives fixing the state — they would deprecate,
        retry, and meet the mount refusal only then."""
        with (
            patch("api.routes.block_versions._repository.get_block", return_value=_block()),
            patch(
                "api.routes.block_versions._repository.get_block_version",
                return_value=_version(status=VersionStatus.ACTIVE),
            ),
            _profiles_mounting(("prf-a", "Video", 1)),
        ):
            status, body = _resolve(_event("POST", f"/schemas/blocks/{_BLOCK}/versions/1/archive"))
        assert status == 409
        assert "SCHEMA-049" in json.dumps(body)


# ---------------------------------------------------------------------------
# Rollout — gone with the search mapping fan-out
# ---------------------------------------------------------------------------


class TestTheRolloutRouteIsGone:
    def test_rollout_is_not_routed(self, context):
        """The indexes service maps content indexes and reports ContentIndexReconciled."""
        status, _ = _resolve(_event("GET", f"/schemas/blocks/{_BLOCK}/versions/1/rollout"))
        assert status == 404


# ---------------------------------------------------------------------------
# Shared invariants
# ---------------------------------------------------------------------------


class TestTheMajorSegmentIsAnIntegerIdentity:
    # No empty case: `/versions/` with a trailing slash is a DIFFERENT URL that resolves to
    # the list route, so it tests routing rather than major parsing.
    @pytest.mark.parametrize("raw", ["01", "1.0", "abc", "-1", "0", "1e2", " 1"])
    def test_a_non_canonical_major_is_refused(self, context, raw):
        """`int("01")` is 1, so `versions/01` and `versions/1` would be two URLs for one
        record — and a cache, a log and an audit trail would each see two resources."""
        with patch("api.routes.block_versions._repository.get_block", return_value=_block()):
            status, _ = _resolve(_event("GET", f"/schemas/blocks/{_BLOCK}/versions/{raw}"))
        assert status in (400, 404, 422)

    def test_a_canonical_major_resolves(self, context):
        with (
            patch("api.routes.block_versions._repository.get_block", return_value=_block()),
            patch(
                "api.routes.block_versions._repository.get_block_version",
                return_value=_version(),
            ),
        ):
            status, _ = _resolve(_event("GET", f"/schemas/blocks/{_BLOCK}/versions/1"))
        assert status == 200


class TestTheLifecycleTableIsNotDuplicatedHere:
    def test_every_transition_goes_through_the_contract(self):
        code = _executable(_MODULE.read_text(encoding="utf-8"))
        assert code.count("assert_transition_legal") >= 3, (
            "publish, deprecate and archive must each check the frozen contract's table"
        )

    def test_no_status_literal_is_hardcoded(self):
        code = _executable(_MODULE.read_text(encoding="utf-8"))
        for literal in ('"active"', "'active'", '"deprecated"', "'deprecated'", '"archived"'):
            assert literal not in code, (
                f"block_versions.py hardcodes {literal}; the statuses belong to "
                "VersionStatus and the edges to the frozen contract"
            )


def test_the_fail_open_validator_is_untouched():
    body = _MODULE.read_text(encoding="utf-8").split('"""', 2)[2]
    for forbidden in ("resolve_validate", "instance_validator", "compile_composition"):
        assert forbidden not in body


def test_the_snapshot_serializer_matches_the_field_routes():
    """The two are duplicated deliberately — a route module importing another route module
    makes registration order load-bearing in a second place, and that constraint has already
    bitten twice this session. Held equal by this test instead of by a shared import."""
    fields_module = (
        Path(__file__).resolve().parents[3] / "src" / "schema" / "api" / "routes" / "fields.py"
    ).read_text(encoding="utf-8")
    versions_module = _MODULE.read_text(encoding="utf-8")

    def _keys(source: str) -> list[str]:
        start = source.index('"fieldId": field.field_id')
        end = source.index('"referencedByPublishedMajors"', start)
        block = source[start:end]
        return [line.split('"')[1] for line in block.splitlines() if '": ' in line]

    assert _keys(fields_module) == _keys(versions_module), (
        "the two Field serializers have drifted; a client reading a snapshot would see a "
        "different shape than one reading the field directly"
    )


class TestTheArtifactRoute:
    """``GET .../versions/{major}/artifact`` — the route a metadata validator calls.

    It exists because the only compiler entry point was ``compile_composition``, which needs
    an ``EffectiveMountTable``. A validator writing one namespace's metadata is not asking a
    composition question, so before this route the four consumers of V1's per-schema
    ``/resolve`` had no V2 call to make and could not be migrated at all.

    The response shape mirrors V1's key-for-key on purpose — four consumers already read
    exactly ``compiledSchema`` / ``contentHash`` / ``resolvedVersion`` / ``schemaStatus``.
    """

    def _published(self) -> BlockVersion:
        return _version(
            major=2,
            status=VersionStatus.ACTIVE,
            snapshot=[_field()],
        )

    def test_it_returns_the_four_fields_every_consumer_reads(self, context):
        version = self._published()
        version = version.model_copy(update={"content_hash": "sha256:abc"})
        with (
            patch("api.routes.block_versions._repository.get_block", return_value=_block()),
            patch("api.routes.block_versions._repository.get_block_version", return_value=version),
        ):
            status, body = _resolve(_event("GET", f"/schemas/blocks/{_BLOCK}/versions/2/artifact"))
        assert status == 200
        data = body["data"]
        assert set(data) >= {
            "compiledSchema",
            "contentHash",
            "resolvedVersion",
            "schemaStatus",
        }
        assert data["contentHash"] == "sha256:abc"
        # A V2 major IS the version, so this is the major as a string rather than a semver.
        # Kept so a consumer's memo key (schemaId, major, resolvedVersion, contentHash)
        # keeps its arity.
        assert data["resolvedVersion"] == "2"
        assert data["schemaStatus"] == "active"
        assert data["namespace"] == "acme.editorial"

    def test_it_describes_each_field_for_a_consumer_authoring_against_it(self, context):
        """Additive `fields`: what each member MEANS, which the validator's artifact omits."""
        with (
            patch("api.routes.block_versions._repository.get_block", return_value=_block()),
            patch(
                "api.routes.block_versions._repository.get_block_version",
                return_value=self._published(),
            ),
        ):
            _, body = _resolve(_event("GET", f"/schemas/blocks/{_BLOCK}/versions/2/artifact"))
        [field] = body["data"]["fields"]
        assert field["name"] == "title"
        assert field["fieldId"] == _FIELD
        assert field["type"] == "string"
        assert field["displayName"] == "Title"
        assert field["enum"] is None

    def test_the_fields_are_at_the_root_not_behind_a_ref(self, context):
        """Consumers read ``compiled["properties"]`` directly.

        The entity field-set resolver returns "unresolvable" on an empty properties map, so a
        ``$ref``-only root would read as a schema that declares nothing — and a composition,
        which is what the other compiler emits, is exactly that shape at the root.
        """
        with (
            patch("api.routes.block_versions._repository.get_block", return_value=_block()),
            patch(
                "api.routes.block_versions._repository.get_block_version",
                return_value=self._published(),
            ),
        ):
            _, body = _resolve(_event("GET", f"/schemas/blocks/{_BLOCK}/versions/2/artifact"))
        compiled = body["data"]["compiledSchema"]
        assert compiled["type"] == "object"
        assert "title" in compiled["properties"], compiled["properties"]
        assert "$ref" not in compiled
        assert "allOf" not in compiled

    def test_it_carries_the_capabilities_block_consumers_join_on(self, context):
        with (
            patch("api.routes.block_versions._repository.get_block", return_value=_block()),
            patch(
                "api.routes.block_versions._repository.get_block_version",
                return_value=self._published(),
            ),
        ):
            _, body = _resolve(_event("GET", f"/schemas/blocks/{_BLOCK}/versions/2/artifact"))
        caps = body["data"]["compiledSchema"]["x-medialake-capabilities"]
        # Keyed blockId:fieldId, the same key a composition emits — the two derivations are
        # one function precisely so a consumer's join cannot break on one and not the other.
        assert f"{_BLOCK}:{_FIELD}" in caps
        entry = caps[f"{_BLOCK}:{_FIELD}"]
        assert entry["name"] == "title"
        assert entry["searchable"] is True

    def test_it_is_not_closed(self, context):
        """Closure is a mount-site decision and there is no mount here.

        Closing anyway would start refusing metadata payloads that resolved clean under V1 —
        a behaviour change in the write path, which is the one place a change must not be
        silent.
        """
        with (
            patch("api.routes.block_versions._repository.get_block", return_value=_block()),
            patch(
                "api.routes.block_versions._repository.get_block_version",
                return_value=self._published(),
            ),
        ):
            _, body = _resolve(_event("GET", f"/schemas/blocks/{_BLOCK}/versions/2/artifact"))
        compiled = body["data"]["compiledSchema"]
        assert "unevaluatedProperties" not in compiled
        assert "additionalProperties" not in compiled

    def test_a_major_with_no_fields_is_422_not_a_vacuous_200(self, context):
        """An empty artifact validates every document.

        Handing one to a validator would silently disable validation for that namespace,
        which is the same reason ``compile_composition`` refuses an empty table.
        """
        empty = BlockVersion(
            block_id=_BLOCK, major=3, status=VersionStatus.ACTIVE, fields=[], field_snapshot=[]
        )
        with (
            patch("api.routes.block_versions._repository.get_block", return_value=_block()),
            patch("api.routes.block_versions._repository.get_block_version", return_value=empty),
        ):
            status, _ = _resolve(_event("GET", f"/schemas/blocks/{_BLOCK}/versions/3/artifact"))
        assert status == 422

    def test_a_missing_major_is_404(self, context):
        with (
            patch("api.routes.block_versions._repository.get_block", return_value=_block()),
            patch("api.routes.block_versions._repository.get_block_version", return_value=None),
        ):
            status, _ = _resolve(_event("GET", f"/schemas/blocks/{_BLOCK}/versions/9/artifact"))
        assert status == 404

    def test_a_draft_is_refused_rather_than_compiled(self, context):
        """A draft is not a contract, and no mount can pin it.

        Compiling one would let a validator enforce a shape that is still moving, so a payload
        accepted today could be refused tomorrow with no version change to point at.
        """
        with (
            patch("api.routes.block_versions._repository.get_block", return_value=_block()),
            patch(
                "api.routes.block_versions._repository.get_block_version",
                return_value=_version(major=1, status=VersionStatus.DRAFT),
            ),
        ):
            status, body = _resolve(_event("GET", f"/schemas/blocks/{_BLOCK}/versions/1/artifact"))
        assert status == 422
        assert "draft" in json.dumps(body).lower()


class TestTheRelationshipContract:
    """A ``scope=relationship`` major carries the typed-edge contract.

    This is what a graph relationship needs beyond fields: which entity types each endpoint
    accepts, the cardinality, the reverse traversal label, the self-link policy, and whether
    the type is a hierarchy. The Entity Service **enforces** it at link time — endpoint
    compatibility is SCHEMA-023, cardinality is SCHEMA-024 — so a major without one accepts
    any pair of entity types and both checks silently pass everything.

    It rides the VERSION rather than the block, like ``granularityPolicy``, and the reason is
    stronger here: on a mutable record a tenant could narrow the endpoints of a type that
    already has edges, invalidating stored data with no version bump and nothing in the data
    to reveal it. A change of contract is a new major.
    """

    def _topology(self, **over):
        base = {
            "sourceTypes": ["asset", "story"],
            "targetTypes": ["person", "organization"],
            "cardinality": "many_to_many",
            "reverseLabel": "Mentioned In",
            "allowCircular": False,
            "hierarchy": False,
        }
        base.update(over)
        return base

    def test_a_relationship_major_carries_its_topology(self, context):
        with (
            patch(
                "api.routes.block_versions._repository.get_block",
                return_value=_block(scope=Scope.RELATIONSHIP),
            ),
            patch("api.routes.block_versions._repository.get_block_version", return_value=None),
            patch(
                "api.routes.block_versions._repository.put_block_version",
                side_effect=lambda t, v, **_kw: v,
            ),
        ):
            status, body = _resolve(
                _event(
                    "POST",
                    f"/schemas/blocks/{_BLOCK}/versions",
                    {
                        "fields": [{"fieldId": "fld-1", "name": "occursAt"}],
                        "relationship": self._topology(),
                    },
                )
            )
        assert status == 201
        spec = body["data"]["relationship"]
        assert spec["sourceTypes"] == ["asset", "story"]
        assert spec["targetTypes"] == ["person", "organization"]
        assert spec["cardinality"] == "many_to_many"
        assert spec["reverseLabel"] == "Mentioned In"
        assert spec["hierarchy"] is False

    def test_the_camelcase_wire_keys_actually_land(self, context):
        """The reason the request field is TYPED rather than ``dict[str, Any]``.

        ``RelationshipSpec`` is an ``InternalModel`` — snake_case with ``extra="ignore"`` — so
        a raw dict of the platform's own camelCase keys would have every one of them silently
        DROPPED, yielding a relationship type that reports itself as configured while its
        endpoints are empty and therefore accept anything. This is the same trap
        ``granularityPolicy`` documents having fallen into.
        """
        with (
            patch(
                "api.routes.block_versions._repository.get_block",
                return_value=_block(scope=Scope.RELATIONSHIP),
            ),
            patch("api.routes.block_versions._repository.get_block_version", return_value=None),
            patch(
                "api.routes.block_versions._repository.put_block_version",
                side_effect=lambda t, v, **_kw: v,
            ),
        ):
            status, body = _resolve(
                _event(
                    "POST",
                    f"/schemas/blocks/{_BLOCK}/versions",
                    {
                        "fields": [{"fieldId": "fld-1", "name": "occursAt"}],
                        "relationship": self._topology(hierarchy=True, allowCircular=True),
                    },
                )
            )
        assert status == 201
        spec = body["data"]["relationship"]
        assert spec["hierarchy"] is True, "hierarchy was dropped — target-is-parent lost"
        assert spec["allowCircular"] is True, "allowCircular was dropped — self-links opened"
        assert spec["sourceTypes"] != [], "sourceTypes was dropped — every endpoint accepted"

    def test_a_relationship_major_without_a_topology_is_refused(self, context):
        """Not defaulted. A default empty topology accepts every endpoint pair, which is the
        failure this contract exists to prevent — and it would look configured."""
        with (
            patch(
                "api.routes.block_versions._repository.get_block",
                return_value=_block(scope=Scope.RELATIONSHIP),
            ),
            patch("api.routes.block_versions._repository.get_block_version", return_value=None),
            patch(
                "api.routes.block_versions._repository.put_block_version",
                side_effect=lambda t, v, **_kw: v,
            ),
        ):
            status, body = _resolve(
                _event(
                    "POST",
                    f"/schemas/blocks/{_BLOCK}/versions",
                    {"fields": [{"fieldId": "fld-1", "name": "occursAt"}]},
                )
            )
        assert status == 422
        assert "relationship" in json.dumps(body)

    def test_a_non_relationship_major_may_not_carry_one(self, context):
        """The opposite mistake, which has the opposite remedy: on an asset-scoped block a
        typed-edge contract is configuration nothing reads."""
        with (
            patch("api.routes.block_versions._repository.get_block", return_value=_block()),
            patch("api.routes.block_versions._repository.get_block_version", return_value=None),
            patch(
                "api.routes.block_versions._repository.put_block_version",
                side_effect=lambda t, v, **_kw: v,
            ),
        ):
            status, body = _resolve(
                _event(
                    "POST",
                    f"/schemas/blocks/{_BLOCK}/versions",
                    {
                        "fields": [{"fieldId": "fld-1", "name": "occursAt"}],
                        "relationship": self._topology(),
                    },
                )
            )
        assert status == 422
        assert "relationship" in json.dumps(body)

    def _create(self, context, relationship: dict) -> tuple[int, dict]:
        with (
            patch(
                "api.routes.block_versions._repository.get_block",
                return_value=_block(scope=Scope.RELATIONSHIP),
            ),
            patch("api.routes.block_versions._repository.get_block_version", return_value=None),
            patch(
                "api.routes.block_versions._repository.put_block_version",
                side_effect=lambda t, v, **_kw: v,
            ),
        ):
            return _resolve(
                _event(
                    "POST",
                    f"/schemas/blocks/{_BLOCK}/versions",
                    {
                        "fields": [{"fieldId": "fld-1", "name": "occursAt"}],
                        "relationship": relationship,
                    },
                )
            )

    def test_a_pair_outside_the_endpoint_lists_is_refused_at_create(self, context):
        """the contract rules ran ONLY in the system seeder, so a template or
        tenant contract's pairs were never checked anywhere. A pair can only narrow the
        lists; one naming a type the lists exclude is SCHEMA-023 however early the draft."""
        status, body = self._create(
            context,
            self._topology(endpointPairs=[{"source": "asset", "target": "location"}]),
        )
        assert status == 422
        assert "SCHEMA-023" in json.dumps(body)
        assert "location" in json.dumps(body)

    def test_a_duplicate_pair_is_refused_at_create(self, context):
        status, body = self._create(
            context,
            self._topology(
                endpointPairs=[
                    {"source": "asset", "target": "person"},
                    {"source": "asset", "target": "person"},
                ]
            ),
        )
        assert status == 422
        assert "more than once" in json.dumps(body)

    def test_an_incomplete_pair_set_is_a_legal_DRAFT(self, context):
        """Completeness waits for publish: a contract may be filled in over several saves."""
        status, _body = self._create(
            context,
            self._topology(endpointPairs=[{"source": "asset", "target": "person"}]),
        )
        assert status == 201

    def test_an_unknown_cardinality_is_refused_at_create(self, context):
        status, body = self._create(context, self._topology(cardinality="some_to_some"))
        assert status == 422
        assert "cardinality" in json.dumps(body).lower()


class TestTheKeyPolicy:
    """Ordered fallback keys for resolving an instance by VALUE rather than by id.

    V1 called this ``defaultKeyPolicy`` and put it on an entity type's definition. It moves to
    the VERSION for the same reason ``relationship`` does: it is a contract other services
    resolve against, so changing it on a mutable record would re-key instances that already
    exist with no version bump and nothing in the data to reveal it.

    The name check here is the guarantee that used to live in
    ``test_shipped_schema_bodies_are_creatable``. Four Episodic entity types once shipped
    ``["slug", "name"]`` with no ``slug`` field — it would have failed every import while the
    templates gate stayed green. In the route it holds for every body, not only the ones a test
    reads.
    """

    def _post(self, block, body):
        with (
            patch("api.routes.block_versions._repository.get_block", return_value=block),
            patch("api.routes.block_versions._repository.get_block_version", return_value=None),
            patch(
                "api.routes.block_versions._repository.put_block_version",
                side_effect=lambda t, v, **_kw: v,
            ),
        ):
            return _resolve(_event("POST", f"/schemas/blocks/{_BLOCK}/versions", body))

    def test_an_entity_major_carries_its_key_policy(self, context):
        status, body = self._post(
            _block(scope=Scope.ENTITY),
            {
                "fields": [
                    {"fieldId": "fld-1", "name": "slug"},
                    {"fieldId": "fld-2", "name": "name"},
                ],
                "keyPolicy": ["slug", "name"],
            },
        )
        assert status == 201
        assert body["data"]["keyPolicy"] == ["slug", "name"]

    def test_the_intrinsic_id_is_allowed_without_being_declared(self, context):
        """``id`` is not a field of the block; it is what resolution falls back to."""
        status, body = self._post(
            _block(scope=Scope.ENTITY),
            {"fields": [{"fieldId": "fld-1", "name": "name"}], "keyPolicy": ["name", "id"]},
        )
        assert status == 201
        assert body["data"]["keyPolicy"] == ["name", "id"]

    def test_a_key_naming_an_undeclared_field_is_refused(self, context):
        """The Episodic bug, now caught where the body is accepted rather than where it is
        read. `slug` is not declared, so nothing could ever resolve on it."""
        status, body = self._post(
            _block(scope=Scope.ENTITY),
            {"fields": [{"fieldId": "fld-2", "name": "name"}], "keyPolicy": ["slug", "name"]},
        )
        assert status == 422
        assert "slug" in json.dumps(body)

    def test_omitting_it_is_fine(self, context):
        """The common case: resolved by id alone. Absent and empty mean the same thing, so
        this is not a three-state field."""
        status, body = self._post(
            _block(scope=Scope.ENTITY), {"fields": [{"fieldId": "fld-1", "name": "name"}]}
        )
        assert status == 201
        assert body["data"]["keyPolicy"] == []

    @pytest.mark.parametrize("scope", [Scope.ASSET, Scope.RELATIONSHIP])
    def test_the_unkeyed_scopes_refuse_one(self, context, scope):
        """An asset already has an id; a relationship is identified by its endpoints. On
        either, a key policy is configuration nothing reads.

        The relationship case supplies a topology so it REACHES this check — a
        relationship-scoped major with no ``relationship`` is refused earlier, which is the
        correct ordering and would otherwise make this test pass for the wrong reason.
        """
        body_in = {"fields": [{"fieldId": "fld-1", "name": "name"}], "keyPolicy": ["name"]}
        if scope is Scope.RELATIONSHIP:
            body_in["relationship"] = {
                "sourceTypes": ["person"],
                "targetTypes": ["organization"],
                "cardinality": "many_to_many",
            }
        status, body = self._post(_block(scope=scope), body_in)
        assert status == 422
        assert "keyPolicy" in json.dumps(body)

    def test_a_collection_may_carry_one(self, context):
        """Collections are resolved by value too — a named collection is looked up by name."""
        status, body = self._post(
            _block(scope=Scope.COLLECTION),
            {"fields": [{"fieldId": "fld-1", "name": "name"}], "keyPolicy": ["name"]},
        )
        assert status == 201
        assert body["data"]["keyPolicy"] == ["name"]


# ---------------------------------------------------------------------------
# Type-default presentation at publish (the presentation-restore work)
# ---------------------------------------------------------------------------


class TestPublishValidatesPresentationPointers:
    """Publish is the AUTHORITATIVE pointer check.

    Create and PATCH validate opportunistically (a block starts with no
    fields); publish is where the field set becomes a contract, so a pointer
    naming a field the major does not declare is refused HERE — before the
    event that projects it into the entity type catalog.
    """

    def _publishing(self, version, block):
        resolved = {_FIELD: _field()}
        return (
            patch("api.routes.block_versions._repository.get_block", return_value=block),
            patch("api.routes.block_versions._repository.get_block_version", return_value=version),
            patch(
                "api.routes.block_versions._repository.get_field",
                side_effect=lambda t, fid: resolved.get(fid),
            ),
            patch(
                "api.routes.block_versions._repository.put_block_version",
                side_effect=lambda t, v, **_kw: v,
            ),
        )

    def _entity_block(self, presentation: Presentation) -> Block:
        return Block(
            block_id=_BLOCK,
            namespace="entity.episode",
            scope=Scope.ENTITY,
            plane=Plane.ASSET,
            origin=Origin.TENANT,
            owner_tenant_id="t-acme",
            status=BlockStatus.ACTIVE,
            latest_major=0,
            presentation=presentation,
        )

    def test_a_pointer_to_an_undeclared_field_fails_the_publish(self, context):
        block = self._entity_block(Presentation(title_field="ghost"))
        a, b, c, d = self._publishing(_version(references=[(_FIELD, "title")]), block)
        with a, b, c, d:
            status, body = _resolve(_event("POST", f"/schemas/blocks/{_BLOCK}/versions/1/publish"))
        assert status == 422, body
        assert "titleField" in json.dumps(body)

    def test_a_resolving_pointer_publishes_and_the_event_carries_the_block(self, context):
        block = self._entity_block(
            Presentation(
                title_field="title",
                plural_display_name="Episodes",
                list_columns=["title"],
                facet_order=["title"],
            )
        )
        a, b, c, d = self._publishing(_version(references=[(_FIELD, "title")]), block)
        with (
            a,
            b,
            c,
            d,
            patch("api.routes.block_versions._repository.put_block"),
            patch("api.routes.block_versions.record_event") as publish,
        ):
            status, _body = _resolve(_event("POST", f"/schemas/blocks/{_BLOCK}/versions/1/publish"))
        assert status == 200
        published = [
            c.args[0]
            for c in publish.call_args_list
            if type(c.args[0]).__name__ == "BlockVersionPublished"
        ]
        assert len(published) == 1
        event = published[0]
        # The restored half rides the publish event — this is what the entity
        # type catalog projects labels, pointers and card columns from.
        assert event.presentation["plural_display_name"] == "Episodes"
        assert event.presentation["title_field"] == "title"
        assert event.presentation["list_columns"] == ["title"]
        # The ordering fact for the monotonic catalog upsert. Its PROVENANCE is pinned by
        # test_the_ordering_stamp_comes_from_the_version_not_the_emission below.
        assert event.updated_at

    def test_the_ordering_stamp_comes_from_the_version_not_the_emission(self, context):
        """A redelivery must not mint a newer stamp for the same old snapshot.

        `updated_at` is what the catalog's conditional write orders by. Read from the clock
        at emission, every redelivery of one publish looked NEWER than the last, so a
        redelivered publish could overwrite a presentation PATCH that legitimately landed
        after it — and a PATCH committing after this publish read its block always looked
        older than it, which inverts the outcome the guard exists to produce.

        Asserted against the `published_at` on the version the route actually STORED, so
        this pins where the value comes from rather than that two clock reads look alike.
        """
        block = self._entity_block(Presentation(title_field="title"))
        stored_versions = []

        def _capture(_tenant, version, **_kw):
            stored_versions.append(version)
            return version

        a, b, c, _d = self._publishing(_version(references=[(_FIELD, "title")]), block)
        with (
            a,
            b,
            c,
            patch("api.routes.block_versions._repository.put_block_version", side_effect=_capture),
            patch("api.routes.block_versions._repository.put_block"),
            patch("api.routes.block_versions.record_event") as publish,
        ):
            status, _body = _resolve(_event("POST", f"/schemas/blocks/{_BLOCK}/versions/1/publish"))
        assert status == 200
        published = [
            c.args[0]
            for c in publish.call_args_list
            if type(c.args[0]).__name__ == "BlockVersionPublished"
        ]
        assert stored_versions, "the route should have stored the published version"
        assert stored_versions[0].published_at, "a published version must carry published_at"
        assert published[0].updated_at == stored_versions[0].published_at, (
            "the event's ordering stamp must be the version's own published_at, so every "
            "delivery of this publish carries the same value"
        )

    def test_the_intrinsic_id_is_a_legal_pointer(self, context):
        block = self._entity_block(Presentation(title_field="id"))
        a, b, c, d = self._publishing(_version(references=[(_FIELD, "title")]), block)
        with a, b, c, d, patch("api.routes.block_versions._repository.put_block"):
            status, _body = _resolve(_event("POST", f"/schemas/blocks/{_BLOCK}/versions/1/publish"))
        assert status == 200


# ---------------------------------------------------------------------------
# C-10 — the mapping is generated before the major goes active
# ---------------------------------------------------------------------------


class TestPublishRefusesAnUnmappableMajor:
    """An unmappable major used to publish "dark": `_announce_publish` caught the mapping
    `ValueError` AFTER `put_block_version` had flipped the status, so the major was active and
    pinnable and its fields could never become queryable. The mapping now runs first."""

    def test_an_unknown_field_type_is_422_schema_068_and_nothing_is_written(self, context):
        unmappable = _field().model_copy(update={"type": "notARealType"})
        with (
            patch("api.routes.block_versions._repository.get_block", return_value=_block()),
            patch(
                "api.routes.block_versions._repository.get_block_version",
                return_value=_version(),
            ),
            patch(
                "api.routes.block_versions._repository.get_field",
                side_effect=lambda t, fid: unmappable,
            ),
            patch("api.routes.block_versions._repository.put_block_version") as put,
            patch("api.routes.block_versions._repository.advance_latest_major") as advance,
            patch("api.routes.block_versions.record_event") as publish,
        ):
            status, body = _resolve(_event("POST", f"/schemas/blocks/{_BLOCK}/versions/1/publish"))
        assert status == 422
        assert body["error"]["code"] == "SCHEMA-068"
        assert "notARealType" in body["error"]["message"]
        put.assert_not_called()
        advance.assert_not_called()
        publish.assert_not_called()


# ---------------------------------------------------------------------------
# Client-facing messages show enum VALUES, not reprs
# ---------------------------------------------------------------------------


class TestLifecycleMessagesShowTheStatusValue:
    def test_publishing_an_active_major_says_active(self, context):
        """SCHEMA-048 used to read `... is <VersionStatus.ACTIVE: 'active'>, not draft`."""
        with (
            patch("api.routes.block_versions._repository.get_block", return_value=_block()),
            patch(
                "api.routes.block_versions._repository.get_block_version",
                return_value=_version(status=VersionStatus.ACTIVE),
            ),
        ):
            status, body = _resolve(_event("POST", f"/schemas/blocks/{_BLOCK}/versions/1/publish"))
        assert body["error"]["code"] == "SCHEMA-048"
        message = body["error"]["message"]
        assert "is active, not draft" in message
        assert "<" not in message and "VersionStatus" not in message

    def test_archiving_an_active_major_says_active(self, context):
        with (
            patch("api.routes.block_versions._repository.get_block", return_value=_block()),
            patch(
                "api.routes.block_versions._repository.get_block_version",
                return_value=_version(status=VersionStatus.ACTIVE),
            ),
            _no_dependents(),
        ):
            status, body = _resolve(_event("POST", f"/schemas/blocks/{_BLOCK}/versions/1/archive"))
        assert status == 422
        assert body["error"]["code"] == "SCHEMA-050"
        message = body["error"]["message"]
        assert "is active." in message
        assert "<" not in message and "VersionStatus" not in message


class TestPublishChargesTheFieldBudget:
    """A publish past the tenant's content-index field budget is refused (SCHEMA-067)."""

    def test_an_overflowing_publish_is_422(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from api.routes import block_versions
        from domain.field_budget import BudgetCheck

        from shared_utilities.content_mapping import Family

        monkeypatch.setattr(
            block_versions,
            "check_budget",
            lambda **_: BudgetCheck(Family.ASSETS, used=11301, budget=11300),
        )
        monkeypatch.setattr(block_versions._repository, "list_blocks", lambda *_a, **_k: [])
        monkeypatch.setattr(block_versions._repository, "list_block_versions", lambda *_a: [])
        from domain.vocabulary import VersionStatus

        block = _block()
        version = _version().model_copy(update={"status": VersionStatus.ACTIVE})
        with pytest.raises(block_versions.FieldBudgetExceededError, match="SCHEMA-067"):
            block_versions._assert_field_budget("t-acme", block, version)
