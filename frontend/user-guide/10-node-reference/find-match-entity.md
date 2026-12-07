# Find & Match Entity

`find-match-entity` · latest **1.0.0** · runs as `lambda`

> Finds an existing entity by external id or name. Exact mode matches exactly; scored mode scores fuzzy candidates and decides link, review or create.

Finds an existing canonical entity by external id or exact name/alias so pipelines can dedupe before creating. Searches the Entity Service (GET /v1/entities?q=...&type=...) and then verifies candidates in-node: an entity only counts as matched on an exact external-id or case-insensitive name/alias equality — never on raw search rank. Emits {matched, entity_id, matched_by} on its result output; wire a conditional-branch on 'matched' to route the unmatched path to a create-entity node (find-or-create composition). Caveat: search reads OpenSearch, which is eventually consistent — an entity created moments earlier may not be visible yet.

### Scored mode

Exact mode (the default) matches only an equal external id, name or alias. **Scored** mode finds the entities exact mode misses (another spelling, an initial, a title) and says how sure it is:

- It searches the name, each alias and, for people, the surname, and merges the candidates.
- Each candidate scores 0 to 1: 1.0 for a shared external id, otherwise the best of word overlap, character similarity and, for people, an initial/surname rule ("G. Pryce" vs "Gareth Pryce"). Candidates of another type score 0. "Northwind" and "Northwind Research" score low on purpose.
- The best score decides: **link** at or above Link Threshold (0.92), **review** at or above Review Threshold (0.75), **create** below.
- Under Corroborate (the default for people) a name match alone is capped just below Link Threshold: it reaches review, never an automatic link, unless a **Corroborate With** field (for example `affiliation`) agrees. A field that disagrees is reported as `conflicts:<field>`.

Route on `decision` with a conditional-branch: link uses `entity_id`, review gets `candidate_id` (send it to a human review step), create goes to Create Entity. `resolution.outcome` is `matched_exact`, `matched_fuzzy` or `review`, and `candidates` lists the top five with their scores and reasons.

As a Map Items processor it matches every chunk item (at most 25 per chunk) and returns `results` in item order.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `upstream_result` |  | Output from the upstream node. May carry the lookup name / external id accessible via the sourcePath fields. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `result` |  | {matched, entity_id, matched_by, entity, query, entity_type_id}; scored mode adds decision (link\|review\|create), score, candidate_id, candidates[] and resolution {outcome, resolved}. Route with a conditional-branch on decision or matched. As a Map Items processor: results (one per chunk item) and counts. |
| `failure` |  | Structured NodeError on search transport/authorization failure. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `entityTypeId` | Entity Type | `text` | config |  |  | Constrain the search to one entity type id (e.g. 'person'). |
| `mode` | Mode | `select` | config | `exact` |  | Exact: a match only on an equal external id, name or alias. Scored: every candidate gets a 0-1 score and the best decides link, review or create. |
| `resolution` | Resolution | `select` | config | `auto` |  | Scored mode. Auto: Corroborate for person types, Resolve otherwise. Under Corroborate a name match alone reaches review, never a link, unless a Corroborate With field agrees. |
| `linkThreshold` | Link Threshold | `number` | config | `0.92` |  | Scored mode. A best score at or above this links to the existing entity. |
| `reviewThreshold` | Review Threshold | `number` | config | `0.75` |  | Scored mode. A best score at or above this (and below Link Threshold) goes to review; below it, create. |
| `corroborateWith` | Corroborate With | `array` | config |  |  | Scored mode. Fields compared with the candidate's (top level or metadata), for example affiliation or role. Agreement lets a person link; disagreement is reported as a conflict. |
| `corroborateSourcePath` | Corroborate Source Path | `text` | config | `` |  | Scored mode. Dot-path in the input (or chunk item) to the object holding the Corroborate With fields. Empty for the input itself. |
| `aliasesSourcePath` | Aliases Source Path | `text` | config | `` |  | Scored mode. Dot-path to a list of other spellings, searched and scored as well as the name. |
| `name` | Name | `text` | config |  |  | Static lookup name. Overridden by nameSourcePath when that resolves. |
| `nameSourcePath` | Name Source Path | `text` | config |  |  | Dot-path into the input (or, in Map Items, each chunk item) whose string value is the lookup name (wins over static name). |
| `externalIdKey` | External ID Key | `text` | config |  |  | External id system to match on (e.g. 'tmdb'). When set with a value, external-id equality takes precedence over name matching. |
| `externalIdValue` | External ID Value | `text` | config |  |  | Static external id value. Overridden by externalIdValueSourcePath when that resolves. |
| `externalIdValueSourcePath` | External ID Value Source Path | `text` | config |  |  | Dot-path into the input (or, in Map Items, each chunk item) whose string value is the external id to match. |
| `pageSize` | Candidate Page Size | `number` | config | `25` |  | How many search candidates to verify (1-100). |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Finds an existing entity by external id or name. Exact mode matches exactly; |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
