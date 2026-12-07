# List Operations

`list-ops` · latest **1.0.0** · runs as `lambda`

> Filters, sorts, limits, de-duplicates, flattens or groups a list and emits it as 'items', the list Map Items reads by default.

Does one list chore between two steps: **filter**, **sort**, **limit**, **remove duplicates**, **flatten** a nested list, or **group and aggregate**. The list comes from the primary input at **Items path** (default `items`), or from a whole-value **Items** reference, and the result goes out as `items` with its `count` — the list Map Items reads by default, so the two compose without configuration.

Use it before Map Items to trim what is fanned out, before an LLM step to keep a prompt within budget, or after one to tidy what came back. For anything that reshapes the items themselves, use Transform.

### Operations

| Operation | Settings | Example |
|---|---|---|
| Filter | Conditions (Conditional Branch's operators), match all/any | `[{"field": "confidence", "operator": "gte", "value": 0.8}]` |
| Sort | Sort key, descending | `confidence`, descending |
| Limit | Offset, count | offset `0`, count `5`; offset `-3` for the last three |
| Remove duplicates | Duplicate key | `person_id` — the first item wins |
| Flatten | Child list path, keep parent fields | `appearances`, with the parent's `name` copied onto each |
| Group | Group key, aggregates | `speaker` with `[{"op": "sum", "field": "duration", "as": "talk_time"}]` |

### Gotchas

- A missing or unresolved list **fails the step** instead of being treated as empty.
- Filter conditions behave exactly like Conditional Branch rules: a value that cannot be compared is a non-match, and `value_type` coerces before comparing.
- Lists over 10,000 items and results over 256 KB are refused; use Map Items for larger lists.

### Large lists

Set **Items URI** to a list another step wrote to S3 — `{{nodes.<step>.output.items_uri}}`
from HTTP Request or another List Operations — to work on up to 16 MB of items. Only this
run's objects can be read. A result over 128 KB is written to S3 too: `items` is then
`null` and `items_uri` names it, ready for the next step's Items URI.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `input` |  | Carries the list at Items path. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `items` |  | items: the resulting list; count: its length. |
| `failure` |  | Where the run goes when the operation fails (the input is not a list, it is too large, or a condition is invalid). Wire it to handle the failure; with the step's If this step fails set to Continue, the run then goes on. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `operation` | Operation | `select` | config | `filter` |  | What to do to the list. |
| `itemsPath` | Items path | `text` | config | `items` |  | Dot path to the list in the primary input. Numeric segments index lists (results.0.items). |
| `items` | Items (reference) | `text` | config |  |  | The list as a whole-value reference, when it is not on the primary input. Takes precedence over Items path; an unresolved reference fails the step. |
| `itemsUri` | Items URI | `text` | config | `` |  | An S3 URI of a list this run wrote, such as {{nodes.<http step>.output.items_uri}}: a JSON list, or {items: [...]}. Takes precedence over Items and Items Path. Up to 16 MB; only this run's objects can be read. |
| `conditions` | Conditions | `json` | config | `[]` |  | List of {field, operator, value, value_type?}. Operators are those of Conditional Branch: eq, ne, gt, gte, lt, lte, exists, notExists, contains, startsWith, endsWith, in, regex. An empty field means the item itself. |
| `match` | Match | `select` | config | `all` |  | Keep items matching all conditions, or any. |
| `sortKey` | Sort key | `text` | config |  |  | Dot path to sort by; empty sorts the items themselves. Numbers before text; missing values last. |
| `descending` | Descending | `boolean` | config | `false` |  | Largest first. |
| `offset` | Offset | `number (integer)` | config | `0` |  | Items to skip; negative counts from the end (-3 is the last three). |
| `count` | Count | `number (integer)` | config |  |  | How many items to keep; empty keeps the rest. |
| `dedupeKey` | Duplicate key | `text` | config |  |  | Dot path two items must share to be duplicates; empty compares whole items. The first item wins. |
| `childPath` | Child list path | `text` | config |  |  | Dot path to the list inside each item to flatten (people.appearances). |
| `keepParentFields` | Keep parent fields | `boolean` | config | `false` |  | Copy each parent's other fields onto its children; a child's own field wins on a clash. |
| `groupKey` | Group key | `text` | config |  |  | Dot path to group by; empty makes the whole list one group (a summary). |
| `aggregates` | Aggregates | `json` | config | `[{"op": "count", "as": "count"}]` |  | List of {op, field, as}: op is count, sum, min, max, avg, first, last or collect. Defaults to a count. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Filters, sorts, limits, de-duplicates, flattens or groups a list and emits it |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
