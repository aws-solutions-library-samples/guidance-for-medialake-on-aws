# Resolve Entity Location

`resolve-entity-location` · latest **1.0.0** · runs as `lambda`

> Looks up a location entity's name or address, and attaches the coordinates and address automatically when the provider's match is confident enough.

Looks up a location entity's name or address, and attaches the coordinates and address automatically when the provider's match is confident enough. Below the threshold nothing is written and the candidates are reported.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `upstream_result` |  | The triggering event or upstream output. An entity event supplies entity_id directly; otherwise set entityId or entityIdSourcePath. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `location_resolved` |  | Carries entity_id, resolved (true/false), reason, confidence and — when unresolved — the candidates that were rejected. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `entityId` | Entity ID | `text` | config |  |  | Resolve a specific entity. Leave empty when triggered by an entity event, which carries the id. |
| `entityIdSourcePath` | Entity ID Source Path | `text` | config |  |  | Dot path to the entity id in the upstream payload (e.g. detail.entity_id). |
| `querySourcePath` | Lookup Text Source Path | `text` | config |  |  | Dot path on the ENTITY to the text to look up. Defaults to an existing address, then the entity's name. |
| `minConfidence` | Minimum Confidence | `number` | config | `0.85` |  | The provider's match score (0-1) a candidate must reach before it is written without a human. Good matches score 1.0; a fuzzy near-miss scores around 0.4. |
| `minMargin` | Minimum Margin | `number` | config | `0` |  | Optional distinctness gate, off by default. How far clear of the runner-up the best candidate must be; two candidates the provider cannot separate are then treated as ambiguous and discarded. Leave at 0 to apply the best-scoring candidate on a tie (many landmarks return several 1.0 matches). |
| `allowedPlaceTypes` | Allowed Place Types | `multiselect` | config |  |  | Restrict what grain of match may be written. Leave empty to allow any. Use this to refuse a country-level answer to a venue query. |
| `requireNameAgreement` | Require Name Agreement | `boolean` | config | `true` |  | Refuse a match whose own label shares no distinctive word with what was looked up. The provider scores how well a record matches the query string, not whether it is the place you named: "Tokyo Tower" returns a street 8 km away at 0.99. Translations still pass ("Eiffel Tower" matches "La Tour Eiffel"). Turn off only if your names deliberately differ from the addresses they resolve to. |
| `skipIfResolved` | Skip If Already Located | `boolean` | config | `true` |  | Leave an entity alone when it already has a coordinate. Keeps an at-least-once trigger idempotent and stops a replay overwriting a human's correction. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Looks up a location entity's name or address, and attaches the coordinates |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
