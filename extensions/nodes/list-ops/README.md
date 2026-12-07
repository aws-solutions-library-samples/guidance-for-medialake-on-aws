# List Operations

Does one list chore between two steps: **filter**, **sort**, **limit**, **remove duplicates**, **flatten** a nested list, or **group and aggregate**. The list comes from the primary input at **Items path** (default `items`), or from a whole-value **Items** reference, and the result goes out as `items` with its `count` — the list Map Items reads by default, so the two compose without configuration.

Use it before Map Items to trim what is fanned out, before an LLM step to keep a prompt within budget, or after one to tidy what came back. For anything that reshapes the items themselves, use Transform.

## Operations

| Operation | Settings | Example |
|---|---|---|
| Filter | Conditions (Conditional Branch's operators), match all/any | `[{"field": "confidence", "operator": "gte", "value": 0.8}]` |
| Sort | Sort key, descending | `confidence`, descending |
| Limit | Offset, count | offset `0`, count `5`; offset `-3` for the last three |
| Remove duplicates | Duplicate key | `person_id` — the first item wins |
| Flatten | Child list path, keep parent fields | `appearances`, with the parent's `name` copied onto each |
| Group | Group key, aggregates | `speaker` with `[{"op": "sum", "field": "duration", "as": "talk_time"}]` |

## Gotchas

- A missing or unresolved list **fails the step** instead of being treated as empty.
- Filter conditions behave exactly like Conditional Branch rules: a value that cannot be compared is a non-match, and `value_type` coerces before comparing.
- Lists over 10,000 items and results over 256 KB are refused; use Map Items for larger lists.

## Large lists

Set **Items URI** to a list another step wrote to S3 — `{{nodes.<step>.output.items_uri}}`
from HTTP Request or another List Operations — to work on up to 16 MB of items. Only this
run's objects can be read. A result over 128 KB is written to S3 too: `items` is then
`null` and `items_uri` names it, ready for the next step's Items URI.
