"""The schema API spec must stay OpenAPI 3.1, and no 3.0 tooling may creep into
its chain, made executable.

WHY 3.1 IS LOAD-BEARING RATHER THAN A PREFERENCE
------------------------------------------------
The third mechanical trap: in OpenAPI 3.0 and earlier, any
keyword that is a **sibling of ``$ref``** is silently ignored. The compiled
artifact is ``$defs`` + ``$ref`` throughout, and mount-site closure
is emitted *as a ``$ref`` sibling* (``unevaluatedProperties: false`` next to the
``$ref`` for a ``cardinality: one`` mount, and inside ``items`` next to the
``$ref`` for ``many``). Under 3.0 that closure — and any per-mount
``description`` — would vanish from the published contract **without an error**,
so a consumer generated from the spec would treat a closed block as open.

3.1 aligns with JSON Schema 2020-12 and permits ``$ref`` siblings, which is why
the contract is authored at 3.1 and why this test guards it.

WHAT THIS FILE ASSERTS
----------------------
1. ``docs/api/schema.yaml`` declares 3.1.x and is a structurally valid OpenAPI
   document.
2. No spec that carries schema routes declares 3.0.x. Today the only 3.0.x
   artifact in the tree is the interface-agent AgentCore gateway
   (``extensions/agents/interface-agent/gateway/medialake-openapi.json``,
   ``openapi: 3.0.3``). It is currently **out of the chain** — it exposes no
   ``/v1/schemas`` path and contains zero ``$ref`` — so the sibling-drop
   behaviour cannot reach the compiled artifact. That is a fact about today's
   content, not a guarantee, so the assertion is conditional: if schema routes
   are ever added to a 3.0.x spec, this fails and names the file.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[3]
SCHEMA_SPEC = REPO_ROOT / "docs" / "api" / "schema.yaml"

#: Every OpenAPI/Swagger document in the tree that a human maintains. Vendored
#: copies under a virtualenv or node_modules are not part of the chain.
_EXCLUDED_PARTS = {".venv", "node_modules", "site-packages", "dist", "build", "cdk.out"}


def _spec_documents() -> list[tuple[Path, dict[str, Any]]]:
    found: list[tuple[Path, dict[str, Any]]] = []
    for path in REPO_ROOT.rglob("*"):
        if path.suffix not in {".yaml", ".yml", ".json"} or not path.is_file():
            continue
        if _EXCLUDED_PARTS & set(path.parts):
            continue
        try:
            raw = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        if '"openapi"' not in raw and "openapi:" not in raw and "swagger" not in raw:
            continue
        try:
            doc = json.loads(raw) if path.suffix == ".json" else yaml.safe_load(raw)
        except (json.JSONDecodeError, yaml.YAMLError):
            continue
        if isinstance(doc, dict) and (doc.get("openapi") or doc.get("swagger")):
            found.append((path, doc))
    return found


class TestSchemaSpecTargets31:
    def test_the_spec_exists(self) -> None:
        assert SCHEMA_SPEC.is_file(), f"missing {SCHEMA_SPEC.relative_to(REPO_ROOT)}"

    def test_declares_openapi_31(self) -> None:
        doc = yaml.safe_load(SCHEMA_SPEC.read_text(encoding="utf-8"))
        version = str(doc.get("openapi", ""))
        assert version.startswith("3.1"), (
            f"docs/api/schema.yaml declares openapi {version!r}; §4.2 requires 3.1 because "
            "3.0 silently drops $ref siblings, which is where mount-site closure is emitted"
        )

    def test_is_a_structurally_valid_openapi_document(self) -> None:
        doc = yaml.safe_load(SCHEMA_SPEC.read_text(encoding="utf-8"))
        openapi_spec_validator = pytest.importorskip(
            "openapi_spec_validator",
            reason="openapi_spec_validator not installed; spec validity is then unguarded",
        )
        openapi_spec_validator.validate(doc)

    def test_swagger_2_is_never_used(self) -> None:
        doc = yaml.safe_load(SCHEMA_SPEC.read_text(encoding="utf-8"))
        assert "swagger" not in doc, "Swagger 2.0 cannot express JSON Schema 2020-12"


class TestNo30ToolingInTheSchemaChain:
    """A 3.0.x spec may exist; it may not carry schema routes."""

    def test_no_30_document_exposes_schema_routes(self) -> None:
        offenders: list[str] = []
        for path, doc in _spec_documents():
            version = str(doc.get("openapi") or doc.get("swagger") or "")
            if version.startswith("3.1"):
                continue
            paths = doc.get("paths") or {}
            if any("schema" in str(route).lower() for route in paths):
                rel = path.relative_to(REPO_ROOT)
                offenders.append(f"{rel} (openapi {version})")
        assert not offenders, (
            "these specs declare a pre-3.1 version AND expose schema routes, so any "
            "$ref sibling in the compiled artifact would be dropped silently: "
            f"{offenders}. Upgrade them to 3.1 or keep schema routes out of them."
        )

    def test_the_known_30_gateway_spec_stays_ref_free(self) -> None:
        """The interface-agent gateway is 3.0.3 and survives only by using no `$ref`.

        Recorded as an executable boundary rather than a comment: the moment that
        spec grows a `$ref`, 3.0's sibling-drop rule becomes reachable there and
        the file needs upgrading before it can carry composed schema shapes.
        """
        gateway = (
            REPO_ROOT
            / "extensions"
            / "agents"
            / "interface-agent"
            / "gateway"
            / "medialake-openapi.json"
        )
        if not gateway.is_file():
            pytest.skip("interface-agent gateway spec not present")
        raw = gateway.read_text(encoding="utf-8")
        doc = json.loads(raw)
        if str(doc.get("openapi", "")).startswith("3.1"):
            return  # upgraded; the constraint no longer applies
        assert '"$ref"' not in raw, (
            "interface-agent gateway spec is pre-3.1 and now contains $ref — under 3.0 "
            "any keyword beside a $ref is silently ignored. Upgrade it to 3.1."
        )
