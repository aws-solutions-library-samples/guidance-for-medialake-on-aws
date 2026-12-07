# Asset Conditions Trigger

`asset-conditions-trigger` · latest **1.0.0** · runs as `eventbridge`

> Starts the pipeline for an asset once EVERY declared condition on that asset is true — a representation registered (e.g. proxy/viewing) AND a metadata namespace at production (e.g.…

Starts the pipeline for an asset once EVERY declared condition on that asset is true — a representation registered (e.g. proxy/viewing) AND a metadata namespace at production (e.g. speech.diarization) — regardless of the order the underlying events arrive in. Exactly one start per generation: observations are recorded durably per asset, the start happens when the last condition lands, and a retry after a partial failure resumes the same start rather than beginning another. A condition that later advances (a new diarization version) starts the pipeline again. The trigger output carries the exact representation ids/versions and metadata version the start was decided on, so downstream nodes can pin what they read instead of re-resolving 'current'.

### Filtering on metadata values

A `metadata` condition may carry `where`: predicates on the namespace's production values,
with the same ops as `metadata-trigger` (`eq`, `ne`, `in`, `not_in`, `gt`, `gte`, `lt`,
`lte`, `exists`, `absent`). The trigger reads the values at the observed version and counts
the condition only while every predicate holds. A newer version that satisfies them
qualifies the asset, so a decision that changes later still starts the pipeline. A
condition without `where` counts as soon as the namespace is at production, as before.

```json
{"id": "routing", "kind": "metadata", "namespace": "{{ref:schema.content.routing}}",
 "where": [{"field": "editorialDomain", "op": "in", "values": ["news"]}]}
```

A manual start or Re-run of an asset whose values fail the predicate reports
`where:<condition id>` as the unmet condition.

## Outputs

| Handle | Types | Description |
|---|---|---|
| `trigger` |  | Emitted once per asset generation when every condition is satisfied. Carries assetId plus conditions.<id>.{representationId,version,contentHash,derivedFrom} for representation conditions and conditions.<id>.{namespace,metaVersion} for metadata conditions, and the generation digest. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `conditions` | Conditions | `json` | config | `[{"id": "proxy", "kind": "representation", "purposes": ["pro…` |  | Two or more conditions, ALL of which must hold. Each has a stable 'id' (referenced from downstream nodes as conditions.<id>) and a 'kind': 'representation' with 'purposes' (and optional 'componentKinds'), or 'metadata' with 'namespace' (and optional 'grain', 'alias'; defaults whole/production). |
| `pairing` | Pairing | `json` | config | `{"requireSharedSource": true}` |  | {"requireSharedSource": true} refuses to start when the observed conditions record different source representations (a proxy derived from one source version and a diarization derived from another). |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Starts the pipeline for an asset once EVERY declared condition on that asset |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
