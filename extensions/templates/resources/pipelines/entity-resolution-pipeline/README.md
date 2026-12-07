# Resolve Entities Step by Step

Turns a list of mentions (names a model read from a programme, a document or a feed) into entities of one type, as steps you can see and change on the canvas. Use it when you want to tune or inspect each decision. For a single fast step that also writes edges, use the Resolve Entities node instead.

## Run it

Invoke it from a parent pipeline (Invoke Pipeline) with a `mentions` list in the input mapping:

```json
{"mentions": [
  {"name": "Gareth Pryce", "affiliation": "Federal Reserve"},
  {"name": "G. Pryce", "aliases": ["Gary Pryce"]},
  {"name": "Acme Corp", "externalId": "Q123"}
]}
```

Each mention has a `name`, and optionally `aliases`, an `externalId` (in the system **external_id_system** names) and the **corroborate_field** (default `affiliation`). Mentions with no name are dropped.

## What it does

1. **Pick the mentions** (Transform) builds each mention's identity: the external id, else the name plus the corroborating field.
2. **One per identity** (Dedupe Items) keeps one mention per identity and merges their aliases.
3. **Match each identity** (Map Items over Find & Match Entity, scored) scores the existing entities of **entity_type_id** and decides link (at or above **link_threshold**, 0.92), review (at or above **review_threshold**, 0.75) or create. Under corroborate, the default for people, a name match alone goes to review unless the corroborating field agrees.
4. **Link, review or create** (Transform) splits the mentions by that decision.
5. **Create the new ones** (Map Items over Create Entity) creates each new identity with an identity key. Two iterations, retries or runs that create the same identity get one entity, so the creates are safe in parallel.
6. **Let search catch up** (Delay, **settle_seconds**) is optional. Nothing here needs it; keep it when a following step finds entities through search. Delete it to save the wait.
7. **Resolved entities** (Transform) returns:
   - `resolved`: per mention `{name, entity_id, resolution}`, where `resolution.outcome` is `matched_exact`, `matched_fuzzy`, `created`, `converged`, `merged_redirect` or `uncorroborated`, and `resolution.resolved` says whether it is an entity that already existed;
   - `review`: per mention `{name, candidate_id, score}` for a human to confirm (nothing is created for them);
   - `counts`: linked, created and review.

## Limits

- One entity type per run. Run one pipeline per type, or one invocation per type from the parent.
- It writes no edges. Link the resolved entity ids in the parent (Build Entity Relationship, Materialize Entity Graph).
- Review mentions are reported, not resolved. Send them to a review step in the parent.
