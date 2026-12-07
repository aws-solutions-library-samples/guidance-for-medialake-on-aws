"""Every fixture in the corpus is validated against the frozen
contract — `docs/api/schema.yaml`.

WHY THE CORPUS EXISTS
---------------------
Every consumer surface must work, and nothing is kept
backwards compatible — no shape version, no dual-read, no deprecation window. So
there is no shim in which a provider/consumer mismatch can hide, and the terminal
rebuild is far too late to discover which side guessed differently.
The fixtures are the shared target: the provider asserts its responses match
them, each consumer asserts it can parse them, and a drift therefore
names the side that drifted instead of surfacing as a failed worked example.

THE NAMING CONVENTION IS THE TEST
---------------------------------
    contracts/schema/fixtures/<ComponentSchemaName>.<case>.valid.json
    contracts/schema/fixtures/<ComponentSchemaName>.<case>.invalid.json

`<ComponentSchemaName>` must exist under `components/schemas` in the spec. A
`.valid` fixture must validate; an `.invalid` fixture must NOT. Adding a fixture
requires no test change, and misnaming one fails loudly rather than being
skipped — `test_every_fixture_names_a_real_component` is what stops a typo from
silently removing coverage.

WHY THE INVALID HALF MATTERS
----------------------------
A corpus of only happy paths cannot detect a contract that has been *loosened*.
Several invalid fixtures encode a rule that was a live defect during the design
review and would otherwise be re-introduced silently:

* `CreateBlockVersionRequest.field-ref-with-major.invalid` — a field reference
  carrying `@major`, which names an entity that does not exist.
* `UpdateBlockRequest.rename-namespace.invalid` — renaming a Block namespace,
  which is the wire identifier the `_block` stamp, grants and mapping paths are
  built from.
* `CacheKeyInputs.profile-ids-only.invalid` — a cache key without the mount-table
  digest, i.e. the key that could not see a profile edit.
* `UpdateFieldPresentationRequest.semantic-attribute.invalid` — a semantic
  attribute on the update path.

WHAT THIS TEST DELIBERATELY DOES NOT CLAIM
------------------------------------------
Three rules are **server** rules that no JSON Schema can express, so their
fixtures are stored as *legal shapes* and this file only pins the shape:
opacity of a supplied `fieldId` (`SCHEMA-040`), a mount tightening a capability
flag (since `tightenings` is free-form), and the class-9
`(plane, position)` collision (`SCHEMA-056`, which needs the rest of the mount
table). Those belong to the provider suite, and the corpus gives it a concrete
input and a concrete expected `Problem` body to assert against.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import yaml
from jsonschema import Draft202012Validator

REPO_ROOT = Path(__file__).resolve().parents[3]
SPEC_PATH = REPO_ROOT / "docs" / "api" / "schema.yaml"
FIXTURE_DIR = REPO_ROOT / "contracts" / "schema" / "fixtures"


def _load_spec() -> dict[str, Any]:
    return yaml.safe_load(SPEC_PATH.read_text(encoding="utf-8"))


SPEC = _load_spec()
COMPONENTS: dict[str, Any] = SPEC.get("components", {}).get("schemas", {})


def _fixtures() -> list[Path]:
    if not FIXTURE_DIR.is_dir():
        return []
    return sorted(FIXTURE_DIR.glob("*.json"))


def _component_of(path: Path) -> str:
    """`BlockResponse.audio.valid.json` -> `BlockResponse`."""
    return path.name.split(".", 1)[0]


def _validator_for(component: str) -> Draft202012Validator:
    """A validator rooted at the whole spec so internal `$ref`s resolve.

    `components/schemas/*` entries reference each other as
    `#/components/schemas/X`, which only resolves if the document root IS the
    spec. Wrapping the target in `allOf` keeps the root intact while pointing the
    validator at one component.
    """
    schema = {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "allOf": [{"$ref": f"#/components/schemas/{component}"}],
        "components": SPEC["components"],
    }
    return Draft202012Validator(schema)


FIXTURES = _fixtures()
IDS = [p.name for p in FIXTURES]


class TestCorpusIntegrity:
    def test_the_corpus_is_not_empty(self) -> None:
        assert FIXTURES, (
            f"no fixtures under {FIXTURE_DIR.relative_to(REPO_ROOT)} — the corpus is "
            "what makes the frozen contract enforceable rather than aspirational"
        )

    def test_the_corpus_has_negative_cases(self) -> None:
        invalid = [p for p in FIXTURES if p.name.endswith(".invalid.json")]
        assert invalid, (
            "the corpus has no `.invalid` fixtures, so it cannot detect a contract that has "
            "been loosened — only one that has been broken outright"
        )

    @pytest.mark.parametrize("fixture", FIXTURES, ids=IDS)
    def test_every_fixture_names_a_real_component(self, fixture: Path) -> None:
        component = _component_of(fixture)
        assert component in COMPONENTS, (
            f"{fixture.name} names component {component!r}, which is not in "
            "components/schemas. A misnamed fixture would otherwise be silently unenforced."
        )

    @pytest.mark.parametrize("fixture", FIXTURES, ids=IDS)
    def test_every_fixture_declares_its_expectation(self, fixture: Path) -> None:
        assert fixture.name.endswith((".valid.json", ".invalid.json")), (
            f"{fixture.name} must end in .valid.json or .invalid.json — the suffix is how "
            "this suite knows what to assert"
        )

    @pytest.mark.parametrize("fixture", FIXTURES, ids=IDS)
    def test_every_fixture_is_parseable_json(self, fixture: Path) -> None:
        json.loads(fixture.read_text(encoding="utf-8"))


class TestFixturesMatchTheContract:
    @pytest.mark.parametrize(
        "fixture",
        [p for p in FIXTURES if p.name.endswith(".valid.json")],
        ids=[p.name for p in FIXTURES if p.name.endswith(".valid.json")],
    )
    def test_valid_fixture_validates(self, fixture: Path) -> None:
        component = _component_of(fixture)
        instance = json.loads(fixture.read_text(encoding="utf-8"))
        errors = sorted(
            _validator_for(component).iter_errors(instance),
            key=lambda e: list(e.absolute_path),
        )
        rendered = "\n".join(
            f"  at {'/'.join(str(p) for p in e.absolute_path) or '<root>'}: "
            f"{e.validator} :: {e.message}"
            for e in errors[:5]
        )
        assert not errors, f"{fixture.name} must validate against {component}:\n{rendered}"

    @pytest.mark.parametrize(
        "fixture",
        [p for p in FIXTURES if p.name.endswith(".invalid.json")],
        ids=[p.name for p in FIXTURES if p.name.endswith(".invalid.json")],
    )
    def test_invalid_fixture_is_rejected(self, fixture: Path) -> None:
        component = _component_of(fixture)
        instance = json.loads(fixture.read_text(encoding="utf-8"))
        errors = list(_validator_for(component).iter_errors(instance))
        assert errors, (
            f"{fixture.name} is expected to VIOLATE {component} and did not. Either the "
            "contract was loosened, or this fixture no longer encodes the rule it was "
            "written to guard."
        )


class TestContractInvariantsAreExpressedInTheSpec:
    """A handful of design decisions must be visible in the schema, not just in prose."""

    def test_field_update_path_forbids_semantic_attributes(self) -> None:
        upd = COMPONENTS["UpdateFieldPresentationRequest"]
        assert upd.get("additionalProperties") is False, (
            "UpdateFieldPresentationRequest must be closed, or a semantic attribute "
            "(type/constraints) would be accepted on the update path"
        )
        assert "type" not in upd.get("properties", {})

    def test_block_update_path_cannot_rename_the_namespace(self) -> None:
        upd = COMPONENTS["UpdateBlockRequest"]
        assert upd.get("additionalProperties") is False
        assert "namespace" not in upd.get("properties", {}), (
            "a Block namespace is the immutable wire identifier; it must not appear "
            "on an update request"
        )

    def test_block_field_reference_carries_the_name_and_no_major(self) -> None:
        ref = COMPONENTS["BlockFieldReference"]
        props = ref.get("properties", {})
        assert "name" in props, "the wire name belongs to the block's field reference"
        assert set(ref.get("required", [])) == {"fieldId", "name"}
        assert "major" not in props, "there is no FieldVersion, so a reference has no major"

    def test_cache_key_inputs_require_the_mount_table_digest(self) -> None:
        required = set(COMPONENTS["CacheKeyInputs"].get("required", []))
        assert "mountTableDigest" in required, (
            "the compilation cache key must cover the effective mount table, or a profile "
            "edit cannot invalidate it"
        )
        assert "tenantId" in required

    def test_mount_supports_both_kinds(self) -> None:
        kind = COMPONENTS["Mount"]["properties"]["kind"]
        assert set(kind["enum"]) == {"path", "slot"}, (
            "a slot mount is keyed relatively so it materialises at every mount of its parent block"
        )

    def test_conflict_class_9_has_an_error_code(self) -> None:
        raw = SPEC_PATH.read_text(encoding="utf-8")
        assert "SCHEMA-056" in raw, "class 9 needs a distinct code"

    def test_version_status_separates_draft_from_active(self) -> None:
        """The ACTION is `publish`; the resulting STATE is `active`.

        `superseded` is deliberately absent — in V2 the pinnable unit is the
        major and mounts legitimately pin older ones, so a newer major does not
        supersede an older one. The full table lives in
        `contracts/schema/lifecycle.json` and is gated by
        `test_lifecycle_contract.py`.
        """
        enum = set(COMPONENTS["VersionStatus"]["enum"])
        assert {"draft", "active", "deprecated", "archived"} == enum
        assert "superseded" not in enum

    def test_no_delete_action_is_advertised(self) -> None:
        """Req 21.3: mount removal is `schemas:update`, not a delete action.

        Checks the declared permissions rather than grepping the file, so the
        prose that *explains* the absence does not trip the guard.
        """
        declared: set[str] = set()
        for ops in SPEC["paths"].values():
            for verb, op in ops.items():
                if verb in {"parameters", "summary", "description"}:
                    continue
                perm = op.get("x-required-permission")
                if perm:
                    declared.add(perm)
        assert not any(p.endswith(":delete") for p in declared), (
            f"a delete action is advertised: {sorted(declared)}"
        )
        removal = SPEC["paths"]["/v1/schemas/profiles/{profileId}/mounts/{mountId}"]["delete"]
        assert removal["x-required-permission"] == "schemas:update", (
            "removing a mount is an edit to its profile, so it takes schemas:update"
        )

    def test_request_bodies_are_closed(self) -> None:
        """A typo'd field must be a 400, not a silent no-op.

        There is no compatibility shim to absorb an unknown field,
        and silently ignoring one is how a caller comes to believe it set
        something it did not. Responses are deliberately NOT closed — consumers
        must tolerate a growing capability key set.
        """
        open_requests = [
            name
            for name in COMPONENTS
            if (name.startswith(("Create", "Update")) or name.endswith("Request"))
            and COMPONENTS[name].get("type") == "object"
            and COMPONENTS[name].get("additionalProperties") is not False
        ]
        assert not open_requests, f"these request schemas are not closed: {sorted(open_requests)}"

    def test_every_operation_declares_a_required_permission(self) -> None:
        missing: list[str] = []
        for route, ops in SPEC["paths"].items():
            for verb, op in ops.items():
                if verb in {"parameters", "summary", "description"}:
                    continue
                if "x-required-permission" not in op:
                    missing.append(f"{verb.upper()} {route}")
        assert not missing, (
            "every operation must name its action — the authorizer route table is generated "
            f"from or checked against this: {missing}"
        )

    def test_mutating_profile_operations_require_if_match(self) -> None:
        """A lost update on a mount table is a silent correctness bug."""
        must_guard = [
            ("/v1/schemas/profiles/{profileId}", "patch"),
            ("/v1/schemas/profiles/{profileId}/mounts", "post"),
            ("/v1/schemas/profiles/{profileId}/mounts/{mountId}", "patch"),
            ("/v1/schemas/profiles/{profileId}/mounts/{mountId}", "delete"),
            ("/v1/schemas/blocks/{blockId}/config", "patch"),
        ]
        for route, verb in must_guard:
            params = SPEC["paths"][route][verb].get("parameters", [])
            refs = [p.get("$ref", "") for p in params]
            assert any("IfMatch" in r for r in refs), (
                f"{verb.upper()} {route} must require If-Match"
            )
