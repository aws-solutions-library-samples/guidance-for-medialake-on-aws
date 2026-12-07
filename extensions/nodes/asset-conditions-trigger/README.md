# Asset Conditions Trigger

Starts the pipeline for an asset once EVERY declared condition on that asset is true — a representation registered (e.g. proxy/viewing) AND a metadata namespace at production (e.g. speech.diarization) — regardless of the order the underlying events arrive in. Exactly one start per generation: observations are recorded durably per asset, the start happens when the last condition lands, and a retry after a partial failure resumes the same start rather than beginning another. A condition that later advances (a new diarization version) starts the pipeline again. The trigger output carries the exact representation ids/versions and metadata version the start was decided on, so downstream nodes can pin what they read instead of re-resolving 'current'.

## Filtering on metadata values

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
