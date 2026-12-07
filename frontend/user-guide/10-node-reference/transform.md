# Transform

`transform` · latest **1.0.0** · runs as `lambda`

> Builds a new payload from upstream outputs with one JSONata expression: rename, reshape, default, format, calculate, filter and map.

Builds a new payload from upstream outputs with one [JSONata](https://docs.jsonata.org/) expression: pick and rename fields, reshape objects, set defaults, format strings, do arithmetic and conditionals, and filter or map arrays. Use it for the plumbing between two nodes whose output and input do not line up, instead of writing a node for it.

### What the expression sees

- The **primary input** (the step connected first) is the expression's root, so `asset_id` or `items[0].title` reads it directly.
- **`$inputs`** holds every connected step's output by alias: `$inputs.transcribe.text`, `$inputs.tmdb.title`. Use it when the step has several inputs.

The result is the step's output under `result`: reference it as `{{nodes.<alias>.output.result}}`, or a field inside it as `{{nodes.<alias>.output.result.title}}`.

### Examples

| Goal | Expression |
|---|---|
| Rename and pick | `{"title": name, "year": $number(release_year)}` |
| Default a missing field | `language ? language : "en"` |
| First item | `items[0]` |
| Filter and project | `items[confidence > 0.8].label` |
| Combine two inputs | `$merge([$inputs.probe, {"title": $inputs.tmdb.title}])` |
| Format | `$join([show, " S", $string(season), "E", $string(episode)])` |

### Limits

- The result must be JSON and at most 256 KB serialized.
- Evaluation stops after 2 seconds or 200 levels of recursion.
- `$now()`, `$millis()`, `$random()` and `$eval()` are refused. The node is deterministic, so a run with the same inputs may reuse an earlier result; a clock or a random number would make that result wrong. `$eval` is refused because it evaluates text that is not part of the saved expression.
- An expression that returns nothing (a path that does not exist) fails the step unless **Allow empty result** is on, so a typo does not pass `null` downstream silently.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `input` |  | The expression's root. Connect more steps to read them as $inputs.<alias>. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `output` |  | result: the value the expression returned. Reference it as {{nodes.<alias>.output.result}}. |
| `failure` |  | Where the run goes when the expression fails at run time (a $error() call, a type error, or an empty result without Allow empty result). Wire it to handle the failure; with the step's If this step fails set to Continue, the run then goes on. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `expression` | Expression | `textarea` | config |  |  | A JSONata expression. Its root is the primary input; $inputs holds every connected step's output by alias ($inputs.tmdb.title). $now, $millis, $random and $eval are refused. |
| `allowEmpty` | Allow empty result | `boolean` | config | `false` |  | Pass an empty result (null) downstream instead of failing the step. Off by default, so a misspelled field name fails here rather than further on. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Builds a new payload from upstream outputs with one JSONata expression: |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
