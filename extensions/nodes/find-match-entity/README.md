# Find & Match Entity

Finds an existing canonical entity by external id or exact name/alias so pipelines can dedupe before creating. Searches the Entity Service (GET /v1/entities?q=...&type=...) and then verifies candidates in-node: an entity only counts as matched on an exact external-id or case-insensitive name/alias equality — never on raw search rank. Emits {matched, entity_id, matched_by} on its result output; wire a conditional-branch on 'matched' to route the unmatched path to a create-entity node (find-or-create composition). Caveat: search reads OpenSearch, which is eventually consistent — an entity created moments earlier may not be visible yet.

## Scored mode

Exact mode (the default) matches only an equal external id, name or alias. **Scored** mode finds the entities exact mode misses (another spelling, an initial, a title) and says how sure it is:

- It searches the name, each alias and, for people, the surname, and merges the candidates.
- Each candidate scores 0 to 1: 1.0 for a shared external id, otherwise the best of word overlap, character similarity and, for people, an initial/surname rule ("G. Pryce" vs "Gareth Pryce"). Candidates of another type score 0. "Northwind" and "Northwind Research" score low on purpose.
- The best score decides: **link** at or above Link Threshold (0.92), **review** at or above Review Threshold (0.75), **create** below.
- Under Corroborate (the default for people) a name match alone is capped just below Link Threshold: it reaches review, never an automatic link, unless a **Corroborate With** field (for example `affiliation`) agrees. A field that disagrees is reported as `conflicts:<field>`.

Route on `decision` with a conditional-branch: link uses `entity_id`, review gets `candidate_id` (send it to a human review step), create goes to Create Entity. `resolution.outcome` is `matched_exact`, `matched_fuzzy` or `review`, and `candidates` lists the top five with their scores and reasons.

As a Map Items processor it matches every chunk item (at most 25 per chunk) and returns `results` in item order.
