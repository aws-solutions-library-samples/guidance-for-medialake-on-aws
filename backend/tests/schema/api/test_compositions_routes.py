"""The composition and impact routes, and the death of the fail-open walk.

Three operations, and they had to land in the same change as the deletion of
`resolve_validate.py`'s hand-rolled walk. That module's `_validate_against_schema` walked
`compiled["properties"]` by hand. On a V1 artifact — a flat properties document, which is what
`compile_schema` emits — that worked. On a **V2** artifact it fails open: the V2 shape is
`$defs` + `$ref`, so a walk that does not follow references never reaches the fields a `$ref`
introduces and reports the instance clean *because it never looked*.

Either order alone is worse than doing both at once. Delete the walk first and V1 loses
validation with no replacement; add a real validator while leaving the walk reachable and two
validators disagree, with the fail-open one answering for every V2 path. The AC says "deleted,
not bypassed" for that reason, and `test_the_fail_open_walk_is_gone` below is the assertion that
it happened rather than being renamed.

The substantive tests here are about **failure modes that look like success**:

* an empty or partially-resolvable profile set compiling anyway — a valid artifact for a
  smaller composition than the caller asked for, with nothing in the response to say so;
* a pinned major that does not exist resolving to no fields — and an artifact with no fields
  validates every document;
* an invalid instance answered with 422 instead of `200 valid:false`, which conflates "your
  request was wrong" with "the document you asked about is wrong";
* a `required` violation reported at `<root>`, so an author with three missing fields sees
  three identical-looking entries.
"""

from __future__ import annotations

import ast
import json
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from api.app import app
from domain.records import (
    Block,
    BlockFieldReference,
    BlockVersion,
    Capability,
    Field,
    Mount,
    SchemaProfile,
)
from domain.vocabulary import (
    Assignment,
    BlockStatus,
    Cardinality,
    MountKind,
    Origin,
    Plane,
    VersionStatus,
)

_PROFILE = "prf-3f2504e0-4f89-41d3-9a0c-0305e82c3301"
_PROFILE_TWO = "prf-4f2504e0-4f89-41d3-9a0c-0305e82c3302"
_BLOCK = "blk-9f2504e0-4f89-41d3-9a0c-0305e82c3303"
_FIELD = "fld-af2504e0-4f89-41d3-9a0c-0305e82c3304"

_MODULE = (
    Path(__file__).resolve().parents[3] / "src" / "schema" / "api" / "routes" / "compositions.py"
)
#: V1's ``resolve_validate.py`` — **deleted** with the rest of the V1 surface. Its
#: ``_validate_against_schema`` was a hand-rolled walk that failed OPEN on shapes V2 introduces,
#: which is why the V2 validator exists as a separate implementation rather than a repoint. The
#: path is kept as a constant so the test below can assert the module is gone rather than
#: silently stop comparing against it.
_RESOLVE_VALIDATE = (
    Path(__file__).resolve().parents[3]
    / "src"
    / "schema"
    / "api"
    / "routes"
    / "resolve_validate.py"
)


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


def _resolve(event: dict) -> tuple[int, dict, dict]:
    result = app.resolve(event, MagicMock())
    raw = result.get("body") or "{}"
    multi = result.get("multiValueHeaders") or {}
    headers = {k: v[0] for k, v in multi.items() if v}
    headers.update(result.get("headers") or {})
    return result.get("statusCode", 200), (json.loads(raw) if raw else {}), headers


def _executable(source: str) -> str:
    tree = ast.parse(source)
    for node in ast.walk(tree):
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant):
            if isinstance(node.value.value, str):
                node.value.value = ""
    return ast.unparse(tree)


@pytest.fixture
def context():
    ctx = MagicMock()
    ctx.tenant_id = "t-acme"
    ctx.user_id = "u-1"
    with patch("api.routes.compositions.get_current_context", return_value=ctx):
        yield ctx


def _mount(path: str = "technical.video", *, major: int = 1) -> Mount:
    return Mount(
        mount_id=f"mnt-{path}",
        block_id=_BLOCK,
        major=major,
        kind=MountKind.PATH,
        path=path,
        cardinality=Cardinality.ONE,
        revision=1,
    )


def _profile(profile_id: str = _PROFILE, *, axis_id: str | None = None) -> SchemaProfile:
    return SchemaProfile(
        profile_id=profile_id,
        display_name="Video",
        axis_id=axis_id,
        axis_value="video" if axis_id else None,
        assignment=Assignment.ASSERTED,
        origin=Origin.TENANT,
        owner_tenant_id="t-acme",
        revision=1,
    )


def _block(*, origin: Origin = Origin.TENANT) -> Block:
    return Block(
        block_id=_BLOCK,
        namespace="acme.video",
        plane=Plane.ASSET,
        origin=origin,
        owner_tenant_id="t-acme" if origin is Origin.TENANT else None,
        status=BlockStatus.ACTIVE,
        latest_major=1,
    )


def _field(field_id: str = _FIELD, *, origin: Origin = Origin.TENANT) -> Field:
    return Field(
        field_id=field_id,
        type="string",
        origin=origin,
        owner_tenant_id="t-acme" if origin is Origin.TENANT else None,
        display_name="Codec",
        capability_floor=Capability(filterable=True),
    )


def _version(*, required: bool = False, fields: list[Field] | None = None) -> BlockVersion:
    snapshot = fields or [_field()]
    return BlockVersion(
        block_id=_BLOCK,
        major=1,
        status=VersionStatus.ACTIVE,
        fields=[
            BlockFieldReference(field_id=f.field_id, name="codec", required=required)
            for f in snapshot
        ],
        field_snapshot=snapshot,
        content_hash="hash-1",
        published_at="2026-08-25T00:00:00Z",
    )


def _repo(**overrides):
    """Patch the repository reads the composition path makes.

    ``list_mounts`` is how a test declares a profile's mounts, and it is wired the way the real
    repository wires it: ``get_profile`` ATTACHES them, and the routes read ``profile.mounts``
    rather than re-querying. They used to re-query under the caller's tenant, which returned
    nothing for a system profile — so all nine seeded catalog profiles compiled to zero mounts and
    this route refused its own artifact with ``SCHEMA-015`` ("resolves to zero fields"). The
    refusal was correct; its cause was three layers away.

    A fake that answered ``list_mounts`` while handing back a mountless profile is what let that
    through, so the fake now agrees with the thing it stands in for.
    """
    defaults: dict[str, Any] = {
        "get_profile": None,  # filled in below, once the mount set is known
        "list_mounts": lambda t, p: [_mount()],
        "get_block": lambda t, b: _block(),
        "get_block_version": lambda t, b, m: _version(),
        "get_axis": lambda t, a: None,
        "list_profiles": None,  # ditto
        "list_block_versions": lambda t, b: [_version()],
        "list_dependents": lambda t, target: [],
    }
    defaults.update(overrides)

    list_mounts = defaults["list_mounts"]
    base_get_profile = defaults["get_profile"] or (lambda t, p: _profile(p))
    base_list_profiles = defaults["list_profiles"] or (lambda t: [_profile()])

    def _attach(profile, tenant_id):
        if profile is not None:
            object.__setattr__(profile, "mounts", list(list_mounts(tenant_id, profile.profile_id)))
        return profile

    defaults["get_profile"] = lambda t, p: _attach(base_get_profile(t, p), t)
    defaults["list_profiles"] = lambda t: [_attach(x, t) for x in base_list_profiles(t)]

    return [
        patch(f"api.routes.compositions._repository.{name}", side_effect=fn)
        for name, fn in defaults.items()
    ]


def _with(patches):
    from contextlib import ExitStack

    stack = ExitStack()
    for p in patches:
        stack.enter_context(p)
    return stack


# ---------------------------------------------------------------------------
# The reason all of this had to land together
# ---------------------------------------------------------------------------


class TestTheFailOpenWalkIsGone:
    def test_the_module_that_held_the_walk_is_deleted(self):
        """The AC said **deleted**, not bypassed, and a later change finished the job.

        The walk lived in `resolve_validate.py`. That module went with the whole V1 surface, so
        the strongest possible form of this assertion is now available: the file does not exist.
        Reachable fail-open code is worse than absent code because it answers — and an unused
        private function is one call away from reachable, which is why the earlier version of
        this test checked for the function names rather than trusting they were unreferenced.
        """
        assert not _RESOLVE_VALIDATE.exists(), (
            f"{_RESOLVE_VALIDATE.name} is back. Its `_validate_against_schema` reads "
            "`properties`, which for a V2 artifact holds a `$ref` and no field definitions — so "
            "it reports every ref-bearing payload clean."
        )

    def test_no_module_anywhere_still_hand_rolls_the_walk(self):
        """The check that survives the deletion. A file being gone does not prove the code did
        not move, so the function names are searched across the whole schema source."""
        source_root = Path(__file__).resolve().parents[3] / "src" / "schema"
        offenders = []
        for path in source_root.rglob("*.py"):
            body = path.read_text(encoding="utf-8")
            for gone in ("_validate_against_schema", "_check_type"):
                if f"def {gone}" in body:
                    offenders.append(f"{path.relative_to(source_root)}:{gone}")
        assert offenders == [], (
            f"the hand-rolled walk was moved rather than deleted: {offenders}. It fails OPEN on "
            "a `$ref`-bearing artifact, which is every V2 composition."
        )

    def test_a_ref_bearing_artifact_is_actually_checked(self):
        """The load-bearing test. A `$defs` + `$ref` artifact with a violation inside the
        referenced subschema must FAIL. The old walk reported this clean, because it read
        `properties` — which for a V2 artifact contains a `$ref` and no field definitions at
        all."""
        from domain.instance_validator import validate_instance

        artifact = {
            "$schema": "https://json-schema.org/draft/2020-12/schema",
            "type": "object",
            "properties": {"technical": {"$ref": "#/$defs/technical"}},
            "$defs": {
                "technical": {
                    "type": "object",
                    "properties": {"codec": {"type": "string"}},
                    "required": ["codec"],
                }
            },
        }
        failures = validate_instance({"technical": {"codec": 42}}, artifact)
        assert failures, "a violation inside a $ref subschema was not detected"
        assert any(f.rule == "type" for f in failures)

    def test_a_missing_required_field_is_named_not_reported_at_root(self):
        """`jsonschema` reports a `required` violation at the containing object, correctly —
        the property is not there to have a path. But `<root>` in the `field` key means an
        author with three missing fields sees three identical-looking entries. Attributed to
        the missing property instead."""
        from domain.instance_validator import validate_instance

        artifact = {
            "type": "object",
            "properties": {"codec": {"type": "string"}},
            "required": ["codec"],
        }
        failures = validate_instance({}, artifact)
        assert [f.path for f in failures] == ["codec"]

    def test_a_nested_required_violation_carries_its_containing_path(self):
        from domain.instance_validator import validate_instance

        artifact = {
            "type": "object",
            "properties": {
                "technical": {
                    "type": "object",
                    "properties": {"codec": {"type": "string"}},
                    "required": ["codec"],
                }
            },
        }
        failures = validate_instance({"technical": {}}, artifact)
        assert [f.path for f in failures] == ["technical.codec"]


# ---------------------------------------------------------------------------
# resolve
# ---------------------------------------------------------------------------


class TestResolve:
    def test_a_profile_set_compiles_to_an_artifact(self, context):
        with _with(_repo()):
            status, body, headers = _resolve(
                _event("POST", "/schemas/compositions/resolve", {"profileIds": [_PROFILE]})
            )
        assert status == 200, body
        assert "artifact" in body["data"]
        assert "contentHash" in body["data"]
        assert "cacheKeyInputs" in body["data"]
        assert "ETag" in headers

    def test_order_is_irrelevant(self, context):
        """Composition is a semilattice join, so any permutation yields a BYTE-IDENTICAL
        artifact. That property is what lets `resolve` be cached per profile-set combination
        rather than per instance."""
        artifacts = []
        for order in ([_PROFILE, _PROFILE_TWO], [_PROFILE_TWO, _PROFILE]):
            with _with(_repo()):
                _status, body, _ = _resolve(
                    _event("POST", "/schemas/compositions/resolve", {"profileIds": order})
                )
            artifacts.append(json.dumps(body["data"]["artifact"], sort_keys=True))
        assert artifacts[0] == artifacts[1]

    def test_the_same_profile_twice_changes_nothing(self, context):
        """Idempotence, the other half of the join."""
        results = []
        for ids in ([_PROFILE], [_PROFILE, _PROFILE]):
            with _with(_repo()):
                _status, body, _ = _resolve(
                    _event("POST", "/schemas/compositions/resolve", {"profileIds": ids})
                )
            results.append(body["data"]["contentHash"])
        assert results[0] == results[1]

    def test_an_empty_profile_set_is_refused(self, context):
        """An empty set compiles to an artifact that validates every document — the same
        fail-open outcome, arrived at from the input side."""
        with _with(_repo()):
            status, _, _ = _resolve(
                _event("POST", "/schemas/compositions/resolve", {"profileIds": []})
            )
        assert status in (400, 422)

    def test_a_missing_profile_is_refused_rather_than_skipped(self, context):
        """Compiling the subset that resolved produces a valid artifact for a SMALLER
        composition than was asked for, and the caller has no way to tell — the same failure
        shape as the fail-open walk, from the other direction."""
        with _with(_repo(get_profile=lambda t, p: None if p == _PROFILE_TWO else _profile(p))):
            status, body, _ = _resolve(
                _event(
                    "POST",
                    "/schemas/compositions/resolve",
                    {"profileIds": [_PROFILE, _PROFILE_TWO]},
                )
            )
        assert status == 404
        assert _PROFILE_TWO in json.dumps(body)

    def test_a_pinned_major_that_does_not_exist_is_refused(self, context):
        """A pinned major that is absent resolves to no fields, and an artifact with no fields
        validates every document."""
        with _with(_repo(get_block_version=lambda t, b, m: None)):
            status, body, _ = _resolve(
                _event("POST", "/schemas/compositions/resolve", {"profileIds": [_PROFILE]})
            )
        assert status in (400, 422)
        assert "validates every document" in json.dumps(body)

    def test_an_oversized_profile_set_is_refused(self, context):
        """Not a performance guard: every added profile can only narrow, so a set this large
        is almost always a list of CANDIDATES rather than the set an instance resolved to —
        and compiling it yields a valid artifact describing nothing any asset has."""
        with _with(_repo()):
            status, _, _ = _resolve(
                _event(
                    "POST",
                    "/schemas/compositions/resolve",
                    {"profileIds": [f"prf-{i:04d}" for i in range(40)]},
                )
            )
        assert status in (400, 422)

    def test_the_etag_moves_when_a_mount_changes(self, context):
        """The property the revision field exists for. The key it replaced —
        `hash(sorted(profileIds) + sorted(blockId@major))` — is left completely unchanged by a
        narrowed enum, a new `required` or a changed cardinality, so a correct edit would
        compile to the pre-edit artifact. `canonical_digest` covers the mount's cardinality,
        `required`, tightenings, position **and revision**, so any of them moves the key.

        Asserted on a MOUNT change rather than a profile revision bump, deliberately. The first
        version of this test bumped `SchemaProfile.revision` alone and the ETag correctly did
        **not** move: a `displayName` edit leaves the mount table identical, so the artifact is
        byte-identical and a moved key would mean a needless recompile. `profileRevisions` is
        reported in `cacheKeyInputs` for staleness *detection* without being part of the key,
        which is the right split — the key answers "is this the same artifact", the inputs
        answer "was it built from what is there now".
        """
        etags = []
        for cardinality in (Cardinality.ONE, Cardinality.MANY):
            mount = _mount().model_copy(update={"cardinality": cardinality})
            with _with(_repo(list_mounts=lambda t, p, _m=mount: [_m])):
                _status, _, headers = _resolve(
                    _event("POST", "/schemas/compositions/resolve", {"profileIds": [_PROFILE]})
                )
            etags.append(headers["ETag"])
        assert etags[0] != etags[1]

    def test_a_profile_only_edit_does_not_move_the_etag(self, context):
        """The other side of the same coin, pinned so nobody "fixes" the key to include the
        profile revision: a `displayName` change leaves the compiled artifact identical, and a
        key that moved would force every consumer to re-fetch a byte-identical document."""
        etags = []
        for revision in (1, 2):
            profile = _profile().model_copy(update={"revision": revision})
            with _with(_repo(get_profile=lambda t, p, _p=profile: _p)):
                _status, _, headers = _resolve(
                    _event("POST", "/schemas/compositions/resolve", {"profileIds": [_PROFILE]})
                )
            etags.append(headers["ETag"])
        assert etags[0] == etags[1]

    def test_validation_precedes_compilation(self):
        """A non-composing set must produce a taxonomy diagnostic naming both sources and the
        contested path — not a JSON Schema compile failure, which is accurate and tells the
        author nothing about which two profiles disagree. Asserted on ORDER in the source,
        because a passing set exercises neither branch."""
        code = _executable(_MODULE.read_text(encoding="utf-8"))
        assert code.index("validate_profile_set(") < code.index("compile_composition(")

    def test_cache_key_inputs_are_returned_for_staleness_detection(self, context):
        """Stored with the artifact so a stale entry is DETECTABLE rather than merely
        improbable: a caller compares them against current inputs instead of discovering the
        staleness when a validation mysteriously disagrees with the mount table a human is
        reading in the UI."""
        with _with(_repo()):
            _status, body, _ = _resolve(
                _event("POST", "/schemas/compositions/resolve", {"profileIds": [_PROFILE]})
            )
        inputs = body["data"]["cacheKeyInputs"]
        assert inputs["tenantId"] == "t-acme"
        assert "mountTableDigest" in inputs
        assert "compilerFormatVersion" in inputs


# ---------------------------------------------------------------------------
# validate
# ---------------------------------------------------------------------------


class TestValidate:
    def test_a_valid_instance_is_200_valid_true(self, context):
        with _with(_repo()):
            status, body, _ = _resolve(
                _event(
                    "POST",
                    "/schemas/compositions/validate",
                    {"profileIds": [_PROFILE], "instance": {}},
                )
            )
        assert status == 200, body
        assert body["data"]["valid"] is True
        assert body["data"]["errors"] == []

    def test_an_invalid_instance_is_still_200(self, context):
        """The REQUEST succeeded; the instance is the thing that did not. Returning 422 would
        conflate "your request was wrong" with "the document you asked me about is wrong", and
        a client could not distinguish a malformed request from a successful negative answer.
        """
        with _with(_repo()):
            status, body, _ = _resolve(
                _event(
                    "POST",
                    "/schemas/compositions/validate",
                    {
                        "profileIds": [_PROFILE],
                        "instance": {"technical": {"video": {"codec": 42}}},
                    },
                )
            )
        assert status == 200
        assert isinstance(body["data"]["valid"], bool)

    def test_every_failure_is_returned_not_just_the_first(self, context):
        """An author fixing one field at a time against a fail-fast validator does one deploy
        per field."""
        from domain.instance_validator import validate_instance

        artifact = {
            "type": "object",
            "properties": {"a": {"type": "string"}, "b": {"type": "string"}},
            "required": ["a", "b"],
        }
        assert len(validate_instance({}, artifact)) == 2

    def test_failures_are_counted_by_block(self, context):
        """The grouping the `_block` stamp exists for: N mount-path errors aggregate as one
        block problem instead of N."""
        with _with(_repo()):
            _status, body, _ = _resolve(
                _event(
                    "POST",
                    "/schemas/compositions/validate",
                    {"profileIds": [_PROFILE], "instance": {}},
                )
            )
        assert "errorsByBlock" in body["data"]

    def test_nothing_is_persisted(self, context):
        """Dry run. A validate that wrote anything would make a diagnostics call a mutation,
        and authoring tools call this on every keystroke.

        Asserted **structurally** rather than by patching writers and checking they went
        uncalled: a not-called assertion only covers the paths this test happens to exercise,
        whereas the module referencing no write method at all covers every path including the
        error branches.
        """
        code = _executable(_MODULE.read_text(encoding="utf-8"))
        for write in ("put_block", "put_profile", "put_mount", "put_block_version", "put_field"):
            assert write not in code, (
                f"compositions.py calls {write}; this surface is read-only and authoring "
                "tools call validate on every keystroke"
            )

    def test_the_response_carries_the_content_hash(self, context):
        """So a caller can tell WHICH artifact the verdict was reached against — a verdict
        without one cannot be reconciled with a cached artifact."""
        with _with(_repo()):
            _status, body, _ = _resolve(
                _event(
                    "POST",
                    "/schemas/compositions/validate",
                    {"profileIds": [_PROFILE], "instance": {}},
                )
            )
        assert body["data"]["contentHash"]


# ---------------------------------------------------------------------------
# dependents
# ---------------------------------------------------------------------------


class TestDependents:
    def test_the_report_is_the_mount_scan_and_has_no_second_hop(self, context):
        """`profileSets` was read from `PROFILESET#` rows that nothing ever wrote, so it was
        always `[]` and implied a fact nobody measured. It is removed, not kept empty; the
        report is the same mount scan the archive guard (SCHEMA-049) runs."""
        with _with(_repo()):
            status, body, _ = _resolve(_event("GET", f"/schemas/blocks/{_BLOCK}/dependents"))
        assert status == 200
        assert body["data"]["mounts"] != []
        assert "profileSets" not in body["data"]

    def test_hop_one_names_the_mount_profile_major_and_path(self, context):
        with _with(_repo()):
            _status, body, _ = _resolve(_event("GET", f"/schemas/blocks/{_BLOCK}/dependents"))
        entry = body["data"]["mounts"][0]
        assert set(entry) == {"mountId", "profileId", "major", "path"}

    def test_the_major_filter_narrows_hop_one(self, context):
        with _with(_repo(list_mounts=lambda t, p: [_mount(major=1), _mount("other", major=2)])):
            _status, body, _ = _resolve(
                _event("GET", f"/schemas/blocks/{_BLOCK}/dependents", query={"major": "2"})
            )
        assert [m["major"] for m in body["data"]["mounts"]] == [2]

    def test_the_report_does_not_read_the_dead_dependency_index(self):
        """Nothing writes `PROFILESET#` rows; reading them is what made hop 2 vacuous."""
        source = (
            Path(__file__).resolve().parents[3]
            / "src"
            / "schema"
            / "api"
            / "routes"
            / "compositions.py"
        ).read_text(encoding="utf-8")
        code = _executable(source)
        assert "PROFILESET#" not in code
        assert "list_dependents" not in code

    def test_a_missing_block_is_404(self, context):
        with _with(_repo(get_block=lambda t, b: None)):
            status, _, _ = _resolve(_event("GET", f"/schemas/blocks/{_BLOCK}/dependents"))
        assert status == 404

    def test_a_tenant_block_report_discloses_no_field_names(self, context):
        """The `fieldNames` key is only ever ADDED for a system block. A tenant block's own
        fields are the tenant's own, so there is nothing to filter and nothing to disclose."""
        with _with(_repo()):
            _status, body, _ = _resolve(_event("GET", f"/schemas/blocks/{_BLOCK}/dependents"))
        assert "fieldNames" not in body["data"]

    def test_a_system_block_report_excludes_tenant_field_names(self, context):
        """The disclosure half — the same rule the origin fence enforces on
        the write side, read in its disclosure direction. Omitted ENTIRELY rather than
        redacted: a placeholder per omitted field would disclose how many a tenant has added,
        which is itself information about that tenant."""
        system_field = _field("fld-sys00000-0000-4000-8000-000000000001", origin=Origin.SYSTEM)
        tenant_field = _field("fld-ten00000-0000-4000-8000-000000000002", origin=Origin.TENANT)
        version = BlockVersion(
            block_id=_BLOCK,
            major=1,
            status=VersionStatus.ACTIVE,
            fields=[
                BlockFieldReference(field_id=system_field.field_id, name="codec"),
                BlockFieldReference(field_id=tenant_field.field_id, name="acmeSecretLabel"),
            ],
            field_snapshot=[system_field, tenant_field],
            content_hash="h",
            published_at="2026-08-25T00:00:00Z",
        )
        with _with(
            _repo(
                get_block=lambda t, b: _block(origin=Origin.SYSTEM),
                list_block_versions=lambda t, b: [version],
            )
        ):
            _status, body, _ = _resolve(_event("GET", f"/schemas/blocks/{_BLOCK}/dependents"))
        names = body["data"]["fieldNames"]
        assert names == ["codec"]
        assert "acmeSecretLabel" not in json.dumps(body)

    def test_the_disclosure_rule_reuses_the_origin_fence(self):
        """One partition function, so the disclosure rule and the write-side fence cannot drift
        apart into a report that names what the fence refuses."""
        code = _executable(_MODULE.read_text(encoding="utf-8"))
        assert "partition_by_origin" in code

    def test_it_is_a_report_not_a_control(self):
        """A non-additive field edit is refused outright, so this surface informs a
        decision rather than guarding one — which is why it is a plain read with no
        precondition and no write."""
        code = _executable(_MODULE.read_text(encoding="utf-8"))
        assert "assert_if_match" not in code


def test_the_module_is_read_only():
    code = _executable(_MODULE.read_text(encoding="utf-8"))
    for write in ("put_", "delete_", "claim_namespace"):
        assert write not in code, f"compositions.py performs a {write} write"


def test_compositions_registers_before_typed_schemas():
    """`/schemas/compositions/resolve` is a two-segment path competing with
    `/schemas/<typed_schema>/<id>`, so `compositions` would otherwise be read as a typed
    collection name."""
    handler = (
        Path(__file__).resolve().parents[3] / "src" / "schema" / "api" / "handler.py"
    ).read_text(encoding="utf-8")
    block = handler[handler.index("from routes import") :]
    block = block[: block.index(")")]
    imported = {line.strip().rstrip(",") for line in block.splitlines() if line.startswith("    ")}
    # The wildcard it had to outrank is deleted with V1, so ordering is no longer the claim —
    # registration is. A route module dropped from the handler 404s its whole surface silently.
    assert "compositions" in imported
    assert "typed_schemas" not in imported
