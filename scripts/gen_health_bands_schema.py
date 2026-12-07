"""Generate contracts/health/health-bands.schema.json.

The schema file is written by this script rather than edited by hand so the long
prose descriptions stay readable in source form. Run from the repo root:

    python3 scripts/gen_health_bands_schema.py

Idempotent: rewrites the file from the definition below.
"""

from __future__ import annotations

import json
from pathlib import Path

TITLE = "Health band and lifecycle registry"

DESCRIPTION = (
    "Schema for contracts/health/health-bands.json - the canonical, cross-language health "
    "vocabulary. Every surface that reports health (platform services, connectors, pipelines, "
    "model providers, satellite regions) MUST use exactly these four bands and these five "
    "lifecycle states. Before this contract existed the repo carried four divergent "
    "vocabularies plus a frontend shim whose only job was translating between two of them; the "
    "'aliases' field records each legacy string against its canonical band so the whole mapping "
    "lives in one reviewable place. Two invariants the schema encodes: (1) rollupRank makes "
    "worst-rank-wins ordering data rather than several copies of the same if-chain, with "
    "'unknown' ranked BELOW 'degraded' so a known warning always dominates a silence; "
    "(2) lifecycle is NOT a health band - a paused subject is idle by choice, not degraded - so "
    "the two vocabularies are separate fields and lifecycles carry includeInRollup. "
    "Open-content: additionalProperties:false is forbidden; unknown fields on an entry must be "
    "ignored."
)

BAND_ROLLUP_RANK_DESC = (
    "Total order for worst-rank-wins rollup: healthy 0 < unknown 1 < degraded 2 < error 3. "
    "Ranks are unique across bands, so a rollup never needs a tie-break rule."
)

BAND_SEVERITY_DESC = (
    "Coarse operator-facing severity, for alarm routing and sort order. Distinct from "
    "rollupRank: 'unknown' and 'degraded' share a severity but not a rank."
)

BAND_ALIASES_DESC = (
    "Legacy or upstream strings that resolve to this band (for example an OpenSearch cluster "
    "colour, or one of the pre-contract vocabularies). A resolver may accept these on input; "
    "nothing may emit them."
)

LIFECYCLE_HEALTH_APPLIES_DESC = (
    "Whether health signals are meaningful in this lifecycle state. False means any computed "
    "band should be suppressed rather than displayed."
)

LIFECYCLE_INCLUDE_IN_ROLLUP_DESC = (
    "Whether a subject in this lifecycle contributes to a parent rollup. False for the states "
    "that are deliberate or transitional rather than faulty, so an intentionally paused or "
    "undeployed subject can never colour the platform band."
)

SCHEMA = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "$id": "https://example.com/contracts/health/health-bands.schema.json",
    "title": TITLE,
    "description": DESCRIPTION,
    "type": "object",
    "required": ["version", "bands", "lifecycles"],
    "properties": {
        "version": {
            "type": "integer",
            "minimum": 1,
            "description": (
                "Registry format version. Additive growth (a new alias) does not bump it; "
                "changing the band set or the rank order does."
            ),
        },
        "bands": {
            "type": "array",
            "minItems": 4,
            "maxItems": 4,
            "description": (
                "Exactly four health bands. Adding or removing one is a breaking contract "
                "change requiring every registered consumer's conformance suite to pass."
            ),
            "items": {
                "type": "object",
                "required": ["name", "description", "rollupRank", "severity"],
                "properties": {
                    "name": {
                        "type": "string",
                        "enum": ["healthy", "unknown", "degraded", "error"],
                        "description": (
                            "The canonical band string. This exact value is what crosses every "
                            "API boundary and is stored in every record."
                        ),
                    },
                    "description": {"type": "string", "minLength": 1},
                    "rollupRank": {
                        "type": "integer",
                        "minimum": 0,
                        "maximum": 3,
                        "description": BAND_ROLLUP_RANK_DESC,
                    },
                    "severity": {
                        "type": "string",
                        "enum": ["none", "warning", "critical"],
                        "description": BAND_SEVERITY_DESC,
                    },
                    "aliases": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": BAND_ALIASES_DESC,
                    },
                },
            },
        },
        "lifecycles": {
            "type": "array",
            "minItems": 5,
            "maxItems": 5,
            "description": (
                "Exactly five lifecycle states. A lifecycle is orthogonal to a health band and "
                "is carried in a separate field - never conflated with one."
            ),
            "items": {
                "type": "object",
                "required": ["name", "description", "healthApplies", "includeInRollup"],
                "properties": {
                    "name": {
                        "type": "string",
                        "enum": [
                            "active",
                            "syncing",
                            "paused",
                            "provisioning",
                            "not_configured",
                        ],
                        "description": "The canonical lifecycle string.",
                    },
                    "description": {"type": "string", "minLength": 1},
                    "healthApplies": {
                        "type": "boolean",
                        "description": LIFECYCLE_HEALTH_APPLIES_DESC,
                    },
                    "includeInRollup": {
                        "type": "boolean",
                        "description": LIFECYCLE_INCLUDE_IN_ROLLUP_DESC,
                    },
                    "aliases": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": (
                            "Legacy or upstream strings that resolve to this lifecycle state."
                        ),
                    },
                },
            },
        },
    },
}


def main() -> None:
    target = Path(__file__).resolve().parent.parent / "contracts" / "health"
    target.mkdir(parents=True, exist_ok=True)
    path = target / "health-bands.schema.json"
    path.write_text(json.dumps(SCHEMA, indent=2) + "\n", encoding="utf-8")
    print(f"wrote {path}")


if __name__ == "__main__":
    main()
