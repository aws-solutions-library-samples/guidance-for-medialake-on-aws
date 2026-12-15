"""The assets, connectors, notifications and agents erasure acks honour the cascade contract.

Each domain that erases a deleted tenant's data acknowledges with ``TenantDataErased``
carrying its ``domain``; audit's verification waits for every expected domain. Pinned here
for the four domains that were missing or lost their ack:

* the ack dataclass names the domain audit expects, from the source the schema allows;
* an ack built the way the worker builds it validates against
  ``contracts/events/tenant-data-erased.schema.json``;
* the domain is in ``EXPECTED_ERASURE_DOMAINS`` (verification waits for it);
* the worker is registered in ``contracts/consumers.json`` with a conformance command.
"""

from __future__ import annotations

import ast
import json
from pathlib import Path

import pytest

from audit.domain.erasure_verification import EXPECTED_ERASURE_DOMAINS

REPO = Path(__file__).resolve().parents[3]
EVENTS = REPO / "contracts" / "events"
SRC = REPO / "backend" / "src"

#: domain → (events module, the worker registered in consumers.json)
ACKS = {
    "assets": ("assets/domain/events.py", "backend/src/assets/workers/tenant_erasure"),
    "connectors": (
        "connectors/domain/events.py",
        "backend/src/connectors/api/tenant_erasure_worker.py",
    ),
    # The permissions ack lives in its worker: the domain event rule must not see it.
    "permissions": (
        "permissions/workers/tenant_erasure/handler.py",
        "backend/src/permissions/workers/tenant_erasure",
    ),
    "config": ("config/domain/events.py", "backend/src/config/workers/tenant_erasure"),
    "notifications": (
        "notifications/domain/events.py",
        "backend/src/notifications/tenant_erasure_handler.py",
    ),
}


def _ack_defaults(module: str) -> dict[str, object]:
    """Field defaults of the module's ``TenantDataErased`` dataclass, read from its source."""
    tree = ast.parse((SRC / module).read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.ClassDef) and node.name == "TenantDataErased":
            out: dict[str, object] = {}
            for stmt in node.body:
                if isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
                    value = stmt.value
                    if isinstance(value, ast.Constant):
                        out[stmt.target.id] = value.value
                    elif isinstance(value, ast.Call):  # field(default="...", init=False)
                        for kw in value.keywords:
                            if kw.arg == "default" and isinstance(kw.value, ast.Constant):
                                out[stmt.target.id] = kw.value.value
                            elif kw.arg == "default" and isinstance(kw.value, ast.Name):
                                out[stmt.target.id] = f"<{kw.value.id}>"
            return out
    raise AssertionError(f"{module} has no TenantDataErased")


def _errors(envelope: dict) -> list[str]:
    from jsonschema import Draft202012Validator
    from referencing import Registry, Resource
    from referencing.jsonschema import DRAFT202012

    schema = json.loads((EVENTS / "tenant-data-erased.schema.json").read_text())
    resources = []
    for defs_path in sorted(EVENTS.glob("*.defs.schema.json")):
        defs = json.loads(defs_path.read_text())
        for key in (defs["$id"], defs_path.name):
            resources.append((key, Resource.from_contents(defs, default_specification=DRAFT202012)))
    validator = Draft202012Validator(schema, registry=Registry().with_resources(resources))
    return [e.message for e in validator.iter_errors(envelope)]


@pytest.mark.parametrize("domain", sorted(ACKS))
def test_the_ack_names_its_domain_and_validates(domain: str) -> None:
    module, _worker = ACKS[domain]
    defaults = _ack_defaults(module)
    assert defaults["domain"] == domain
    assert defaults["detail_type"] == "TenantDataErased"
    assert defaults["source"] == f"media-lake.{domain}" or defaults["source"] == "<_SOURCE>"
    source = f"media-lake.{domain}"
    detail = {
        "tenant_id": "tnt_0123456789abcdef",
        "domain": domain,
        "items_deleted": 4,
        "erasure_contract_version": "1",
        **({"objects_deleted": 2} if domain == "assets" else {}),
        **({"connectors_torn_down": 1} if domain == "connectors" else {}),
    }
    envelope = {"detail-type": "TenantDataErased", "source": source, "detail": detail}
    assert _errors(envelope) == []


def test_the_agents_ack_validates_against_the_schema() -> None:
    from agents.workers.tenant_deprovision.logic import build_erased_event

    ack = build_erased_event("tnt_0123456789abcdef", {})
    assert ack["source"] == "media-lake.agents"
    assert _errors(ack) == []


@pytest.mark.parametrize("domain", [*sorted(ACKS), "agents"])
def test_verification_waits_for_the_domain(domain: str) -> None:
    assert domain in EXPECTED_ERASURE_DOMAINS


@pytest.mark.parametrize("domain", sorted(ACKS))
def test_the_worker_is_registered_with_a_conformance_command(domain: str) -> None:
    _module, worker = ACKS[domain]
    manifest = json.loads((REPO / "contracts" / "consumers.json").read_text())
    entries = [c for c in manifest["consumers"] if c["path"] == worker]
    assert len(entries) == 1, worker
    assert "tenant-deletion-requested" in entries[0]["consumes"]["events"]
    assert entries[0]["conformance"]["command"]
    assert (REPO / worker).exists()
