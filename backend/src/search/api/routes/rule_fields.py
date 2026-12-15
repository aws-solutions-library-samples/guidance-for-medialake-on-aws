"""GET /search/rule-fields?target=asset|entity — the fields a collection rule may test.

The catalog is the set of fields the content-index mappings declare as exactly matchable,
not the facets a search profile exposes, so a rule is never silently widened by a hidden
field. It is the same for every tenant and carries no tenant data, so the route needs only
the ``search:read`` grant the rest of the query surface uses.

Wire shape per field: ``fieldId`` (what a rule names), ``type`` and ``operators`` (the leaf
operators the validator accepts for that field).
"""

from __future__ import annotations

from domain.rule_document import (
    MAX_DEPTH,
    MAX_LEAF_CLAUSES,
    SCHEMA_VERSION,
    RuleField,
    RuleTarget,
)
from handler import app, tracer
from infra.rule_catalog import rule_catalog

from shared_utilities import json_response
from shared_utilities.exceptions import ValidationError


def _field_payload(field: RuleField) -> dict:
    return {
        "fieldId": field.field_id,
        "type": field.type.value,
        "operators": sorted(op.value for op in field.operators),
    }


@app.get("/search/rule-fields")
@tracer.capture_method
def list_rule_fields():
    """The exact-matchable fields a rule may use for one target."""
    raw = app.current_event.get_query_string_value(name="target", default_value=None)
    try:
        target = RuleTarget(raw)
    except ValueError:
        allowed = ", ".join(t.value for t in RuleTarget)
        raise ValidationError(f"target must be one of: {allowed}", field="target") from None
    catalog = rule_catalog(target)
    return json_response(
        {
            "target": target.value,
            "schemaVersion": SCHEMA_VERSION,
            "limits": {"maxDepth": MAX_DEPTH, "maxLeafClauses": MAX_LEAF_CLAUSES},
            "fields": [_field_payload(f) for f in catalog.fields.values()],
        }
    )
