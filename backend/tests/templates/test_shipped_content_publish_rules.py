"""Shipped template bodies satisfy the destination rules that only run at create time.

Segment-schema granularity (``SCHEMA-046``) has its own guard in
``test_segment_schemas_declare_granularity.py``. Each check here is a rule a destination enforces after the template has published,
so a body that breaks it publishes cleanly and then fails the import of every
package that carries it:

* an agent version needs ``limits`` (``AgentRegistry._validate_limits``), and the
  agents destination must forward them in the version body;
* a pipeline edge's ``dataType`` must be one the pipeline validator accepts
  (``PIPE_007``). A port's ``shape`` (for example ``identity_overlay``) is not an
  edge data type.
"""

from __future__ import annotations

import ast
import json
import sys
from pathlib import Path

_REPO = Path(__file__).resolve().parents[3]
_RESOURCES = _REPO / "extensions" / "templates" / "resources"
_src = str(_REPO / "backend" / "src")
if _src not in sys.path:
    sys.path.insert(0, _src)

_LIMIT_FIELDS = ("maxInvocations", "maxDurationSeconds", "maxDelegationDepth")


def _bodies(kind_dir: str) -> list[tuple[str, dict]]:
    return [
        (str(path.relative_to(_REPO)), json.loads(path.read_text(encoding="utf-8")))
        for path in sorted((_RESOURCES / kind_dir).glob("*/*/body.json"))
    ]


def _compatible_edge_types() -> frozenset[str]:
    """Read ``COMPATIBLE_DATA_TYPES`` from the validator without importing it.

    Importing ``pipelines.domain.validation`` here would bind its bare ``domain.*``
    imports to the templates domain, the aliasing other shipped-content gates avoid.
    """
    source = (_REPO / "backend/src/pipelines/domain/validation.py").read_text(encoding="utf-8")
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.AnnAssign) and getattr(node.target, "id", "") == (
            "COMPATIBLE_DATA_TYPES"
        ):
            return frozenset(ast.literal_eval(node.value.args[0]))
    raise AssertionError("COMPATIBLE_DATA_TYPES not found in pipelines validation")


def test_every_shipped_agent_body_carries_the_publish_limits() -> None:
    bodies = _bodies("agents")
    assert bodies
    missing = [
        path
        for path, body in bodies
        if not all(field in (body.get("limits") or {}) for field in _LIMIT_FIELDS)
    ]
    assert missing == []


def test_the_agents_destination_forwards_limits_with_the_version() -> None:
    from templates.infra.destinations import DESTINATION_SPECS

    spec = DESTINATION_SPECS["agents"]
    assert "limits" in spec.seed_body_fields
    assert "limits" in spec.update_body_fields


def test_every_shipped_pipeline_edge_uses_an_accepted_data_type() -> None:
    accepted = _compatible_edge_types()
    bad = [
        f"{path}: {edge.get('id')} {edge.get('dataType')!r}"
        for path, body in _bodies("pipelines")
        for edge in body.get("edges") or []
        if edge.get("dataType") not in accepted
    ]
    assert bad == []
