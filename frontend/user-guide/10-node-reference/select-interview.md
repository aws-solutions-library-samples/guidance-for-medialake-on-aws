# Select Interview

`select-interview` · latest **1.0.0** · runs as `lambda`

> Picks ONE item (by 1-based position) out of a list inside an upstream LLM analysis and flattens it so the entity nodes can address each value with a plain dot-path.

Picks ONE item (by 1-based position) out of a list inside an upstream LLM analysis and flattens it so the entity nodes can address each value with a plain dot-path. Parses the analysis when it arrives as a JSON string (an LLM node returns the model answer verbatim, so nothing downstream can walk into it), then emits the selected interview's scalars, its participants / topics / named entities as arrays AND under indexed keys (participant_1.name, topic_1, named_entity_1, ...) so several manually-wired create/find/link chains can each read one value from a single node. Also emits a deterministic external_id (interview:{assetId}:{startTime}) so find-match-entity matches an existing interview on a re-run and the pipeline updates instead of duplicating. Model-emitted null markers ('null', 'none', 'n/a') are normalized to empty strings so a branch can test emptiness instead of creating an entity named 'null'.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `upstream_result` |  | Output of the upstream LLM node. The analysis is read from 'sourcePath' (default 'analysis') and may be a JSON string or an object. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `selected` |  | The chosen interview flattened: name, start_time, end_time, conversation_type, sentiment, tone, external_id, source_asset_id, topics[], key_points[], named_entities[], participants[], the indexed keys (participant_1, participant_1_name, topic_1, named_entity_1, ...), plus index and interview_count. |
| `failure` |  | Emitted when the analysis cannot be parsed, no list is found at the configured paths, or the index is out of range. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `index` | Interview Number | `number (integer)` | config | `1` |  | Which interview to work on, 1-based (1 = the first, 2 = the second, ...). Out-of-range fails with the actual count so you know the valid range. |
| `sourcePath` | Analysis Source Path | `text` | config | `analysis` |  | Dot-path into the upstream payload holding the analysis. Defaults to 'analysis' (what analyze-text emits). A JSON string is parsed automatically. |
| `listPath` | List Path | `text` | config | `interviews` |  | Dot-path inside the parsed analysis to the array to select from. Leave blank if the analysis itself is the array. |
| `assetId` | Asset ID | `text` | config | `{{nodes.manual_trigger.output.asset_id}}` |  | The asset the interview came from; used for source_asset_id and the deterministic external_id. Pre-filled for a trigger aliased 'manual_trigger' — point it at your own trigger alias if it differs. Leaving it empty yields an empty external_id, so the interview cannot be de-duplicated on a re-run. Falls back to inputs.data.asset_id then inputs.data.detail.asset_id. |
| `nameTemplate` | Name Template | `text` | config | `Interview {index} — {start_time}` |  | Template composing the interview entity's name (the model output carries no name). Tokens: {index}, {start_time}, {end_time}, {conversation_type}, {asset_id}, {first_topic}, {topic_1}. |
| `failOnMissing` | Fail When List Missing | `boolean` | config | `true` |  | Treat 'no list found at the configured paths' as a failure. Turn off to skip the step instead so a run that also does other work can continue. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Picks ONE item (by 1-based position) out of a list inside an upstream LLM |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
