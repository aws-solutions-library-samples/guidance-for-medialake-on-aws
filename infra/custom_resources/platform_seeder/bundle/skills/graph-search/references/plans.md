# Graph search plans

A plan has these keys. Only `entities` is required, plus at least one of `assets`, `segments` and `hops`. A plan with only hops answers questions about the entities themselves, from the hop sets.

| Key | What it does |
|---|---|
| `entities` | Starting sets. Each has `as` (a short name) and either `name` (with an optional `type`) or `ids`. At most 6. With a `name`, `includeSimilar: true` also searches the entities listed as `similar` (the same person or place recorded under another name). |
| `hops` | Derive a set from an earlier one: `from` a set, follow `relationship` types in a `direction` (out, in or any), keep `toType`. At most 3. |
| `assets` | `withAll` keeps assets linked to every listed set; `withAny` to at least one. Give both to keep every `withAll` set and at least one `withAny` set. Linked means directly, or through one entity such as an interview. |
| `segments` | `withAll` or `withAny` over sets, for the moments themselves. `evidence` limits the kinds: appearance (seen), speaker (speaking), mention (named in text, or in an interview or story the moment covers, including what that interview is about). `limit` up to 200. |
| `groupBy` | `type`: group what was found by the co-occurring entities of that type, per segment when segments were found, otherwise per asset. |
| `limit` | Assets returned, up to 50 (default 20). |

## Examples

Assets and moments where two people are together, and the places involved:

```json
{"entities": [{"as": "calloway", "name": "Edmund Calloway", "type": "person"},
              {"as": "ashby", "name": "Warren Ashby", "type": "person"}],
 "assets": {"withAll": ["calloway", "ashby"]},
 "segments": {"withAll": ["calloway", "ashby"]},
 "groupBy": {"type": "location"}}
```

Moments where a person speaks about a place:

```json
{"entities": [{"as": "kessler", "name": "R.T. Kessler", "type": "person"},
              {"as": "ohio", "name": "Ohio", "type": "location"}],
 "segments": {"withAll": ["kessler", "ohio"]}}
```

Then keep only the rows whose evidence for the person has kind speaker, or add `"evidence": ["speaker", "mention"]` and read each row's kinds.

People affiliated with an organisation who appear with someone (one hop):

```json
{"entities": [{"as": "org", "name": "Harbor Research", "type": "organization"},
              {"as": "host", "name": "Maya Okafor", "type": "person"}],
 "hops": [{"as": "members", "from": "org", "relationship": ["affiliated-with"],
           "direction": "in", "toType": "person"}],
 "segments": {"withAll": ["members", "host"]}}
```

`direction` is relative to the `from` set: affiliated-with points from a person to an organisation, so from the organisation it is `in`. Check `sourceTypes` and `targetTypes` in the schema when unsure.

Moments about a topic, and who is interviewed in them. The topic is on the interviews, and their moments count as mentions of it:

```json
{"entities": [{"as": "topic", "name": "Interest Rate Policy", "type": "topic"}],
 "hops": [{"as": "interviews", "from": "topic", "relationship": ["about-topic"],
           "direction": "in", "toType": "interview"},
          {"as": "guests", "from": "interviews", "relationship": ["has-participant"],
           "direction": "out", "toType": "person"}],
 "segments": {"withAll": ["topic"]}}
```

The moments are in `segments`, each with `via` naming the interview. The people are in the `guests` set's `reachedBy`.

The topics of the interviews with people from an organisation (three hops):

```json
{"entities": [{"as": "org", "name": "Harbor Research", "type": "organization"}],
 "hops": [{"as": "people", "from": "org", "relationship": ["affiliated-with"],
           "direction": "in", "toType": "person"},
          {"as": "interviews", "from": "people", "relationship": ["has-participant"],
           "direction": "in", "toType": "interview"},
          {"as": "topics", "from": "interviews", "relationship": ["about-topic"],
           "direction": "out", "toType": "topic"}],
 "assets": {"withAny": ["interviews"]}}
```

The answer is the `topics` set: read its `reachedBy` and name each topic.

Every moment for a person and a place that are also recorded under other names:

```json
{"entities": [{"as": "whitcombe", "name": "Garrett Whitcombe", "type": "person", "includeSimilar": true},
              {"as": "place", "name": "Jackson Hole", "type": "location", "includeSimilar": true}],
 "segments": {"withAll": ["whitcombe", "place"], "limit": 200}}
```

Is someone ever seen or heard, or only talked about:

```json
{"entities": [{"as": "ashby", "name": "Warren Ashby", "type": "person"}],
 "segments": {"withAll": ["ashby"], "evidence": ["appearance", "speaker"]}}
```

`no_results` here means he is only mentioned; confirm with the same plan without `evidence`.

One person's interviews with either of two interviewers (`withAll` and `withAny` together):

```json
{"entities": [{"as": "guest", "name": "Mateo Ilves", "type": "person"},
              {"as": "a", "name": "Priya Raman", "type": "person"},
              {"as": "b", "name": "Owen Hartley", "type": "person"}],
 "assets": {"withAll": ["guest"], "withAny": ["a", "b"]},
 "limit": 50}
```

Each asset's `matches` says which interviewer it has. `withAny` over the interviewers alone would also return their interviews with other people.

## Reading the result

- `entities[]`: how each name resolved (`match` exact, partial (every word of the name you gave), close or id), or the candidates when ambiguous. `similar` lists other entities that look like the same one, and `included` the ones that `includeSimilar` added.
- `sets[]`: each set's size; a hop set lists `reachedBy` (which entity, from which, by which relationship). When the question asks which people, topics or organisations, this is the answer.
- `assets[]`: `matches` says per set which entity is on the asset and whether the link is direct or related.
- `segments[]`: `assetId`, `lane`, `startMs`, `endMs`, `label`, and `evidence` rows with `kind` and an optional `via` (the interview or other entity the evidence came through).
- `groups[]`: `entity`, `level`, `assetCount`, `segmentCount`, and the indexes into `segments`.
- `totals` and `truncated`: whether more matched than were returned.
