---
name: graph-search
description: Answer questions that join people, places, organisations, topics, interviews and media, such as which assets show two people together, the moments where they appear together or where something is discussed, the places or organisations that come up with someone, the moments about a topic, who takes part in the interviews about something, or whether someone is seen, heard or only mentioned. Reads the tenant's entity graph schema and runs a multi-hop graph search. Use when a question names a person, place, organisation or topic and relates it to others or to media (with, together, both, where, about, affiliated with, interviewed, mentioned in), rather than finding assets by keyword.
license: Apache-2.0
allowed-tools: medialake-api___get_graph_schema medialake-api___search_graph medialake-api___list_entity_relationships medialake-api___list_entities medialake-api___get_entity medialake-api___resolve_refs medialake-api___get_playback medialake-api___show_assets
---

# Graph search

## 1. Read the schema

Call `medialake-api___get_graph_schema` once per conversation, before the first plan. Entity types and relationship types are defined per tenant, so plan only with types it lists. Prefer relationship types whose `observed.count` is above zero, and use `observed.endpoints` to see which types they really connect. When `countsAvailable` is false, plan from the catalog and say the counts were unavailable.

## 2. Write one plan

Turn the question into one `medialake-api___search_graph` call.

- Name each person, place, organisation or topic the user gave as an entity set with its type.
- Ask for `segments` whenever the user wants moments, scenes, timecodes or where something happens, and add `groupBy` for the type they asked about (a location for where).
- When the question is about something one step away (the people from an organisation, the interviews about a topic, the topics of someone's interviews), add a hop. Chains of up to three hops are fine in one plan.
- When the question is about the entities themselves (who is someone affiliated with, which topics do those interviews cover), a plan with only `entities` and `hops` is enough: leave out `assets` and `segments`, and answer from the last hop set.
- A topic is attached to interviews, not to moments. Segments for a topic set already include the moments of interviews about it (their evidence has `via` set to the interview), so ask for segments on the topic directly.
- When the user wants actual speaking or being on screen, set `evidence` to speaker or appearance. Otherwise leave every kind on and read each row's kinds.

Most questions fit this shape:

```json
{"entities": [{"as": "a", "name": "Edmund Calloway", "type": "person"},
              {"as": "b", "name": "Warren Ashby", "type": "person"}],
 "assets": {"withAll": ["a", "b"]},
 "segments": {"withAll": ["a", "b"]},
 "groupBy": {"type": "location"}}
```

Read `references/plans.md` only when you need more than this (several hops, `withAny` with `withAll`, evidence kinds, the full result fields).

Do not search for names first with other tools: search_graph resolves names itself and tells you when a name is ambiguous.

## 3. Read the status

- `ok`: answer from `groups`, `assets`, `segments` and the hop sets.
- `needs_clarification`: a name matched several entities. Ask the user one question listing the candidates by name and type. Do not pick one yourself.
- `no_match`: no entity has that name. Say so, and offer a keyword search instead.
- `no_results`: the entities exist but are never linked as asked. Say that plainly first ("No, they never appear together"). Then you may relax one step and say what you relaxed: drop an `evidence` filter, then ask for `assets` without `segments`, then use `withAny`. Label relaxed results as separate appearances, never as together.

Stop after three search_graph calls for one question.

### Other names for the same entity

An entity in the result may list `similar`: other entities of its type whose names look like another record of it, such as "Whitcombe" next to "Garrett Whitcombe", or "Jackson Hole, Wyoming" next to "Jackson Hole". Moments recorded under the other name are missing from the result. When the user asked for every moment or every asset, or the result is thin, run the same plan again with `"includeSimilar": true` on that entity. Then tell the user which names you joined. Do not join them when the context shows they are different (a different role, or a different first name).

## 4. Answer briefly

- Lead with the answer to the question asked:
  - for places, people, organisations or topics, name them from `groups` or from the hop set's `sets[].reachedBy`;
  - for assets, give them by title and asset id;
  - for a yes or no question, start with yes or no.
- For each moment give the asset, the time as minutes and seconds from `startMs` to `endMs`, and how each entity is there (`kind`: seen, speaking or mentioned, and the interview it came through when `via` is set).
- Add one line on how it was found, from `explain`. Do not paste the whole explanation.
- When `truncated` is true, say how many matched in `totals` and that you show the first ones.
- To let the user watch a moment, call `medialake-api___get_playback` with that `startMs` and `endMs`. To show several assets, call `medialake-api___show_assets` with their ids.
- Always answer in words. A card or a player shows the media; it never replaces the answer to the question.

## 5. What people said, and how it changed

For questions about what someone thinks, said or argued, and how that changed over time or differs between interviewers:

1. Find the interviews with one search_graph plan: the assets `withAll` the person, plus `withAny` the interviewers when there are several, with `limit` 50. A set the person is not in, such as the interviewers alone, also returns their interviews with other people. When `totals` says more matched than came back, say so.
2. Read what was said from the metadata, all at once: one `medialake-api___resolve_refs` call with every asset as a ref and `include` set to assetMetadata. Do not call get_asset once per asset. Interview entities can carry the same fields; read one with `medialake-api___get_entity` when an asset has none.
3. Order by the recorded date in the metadata, never by title or asset order. Titles often carry no date.
4. Keep each person's view separate by the person it names. Never give an interviewer's view as the interviewee's.
5. Compare like with like: the same topic, and the same year or the closest interviews. Say when a difference is one of emphasis rather than position. Quote the metadata's quote, word for word, when you quote.

In follow-ups about the same interviews, answer from what you already read instead of reading it again.

## 6. Follow-up questions

A follow-up, such as which of those places, just the moments in that asset, or what topics they cover, refines the previous question. Reuse the entity ids from the previous result as sets with `as` and `ids` instead of names, and change one thing in the plan. Answer only what the follow-up asks.

When a plan is not obvious, explore first: `medialake-api___list_entity_relationships` lists every edge on one entity, for example what an interview mentions. Never invent an entity, an asset id or a time.
