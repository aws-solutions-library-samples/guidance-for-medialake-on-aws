# Summarize Interview Segments

`summarize-interview-segments` · latest **1.0.0** · runs as `lambda`

> Writes a prose description of each interview a whole-asset partition found, and one sentence on each named participant, so the interview and its people are created with real descriptions.

Writes a prose description of every interview a whole-asset (VoD) partition found, and one
sentence on each named participant, with one model call per interview. Place it after
`merge-onscreen-names` and before `collect-entities` in a whole-asset interview chain such as
`news-interview-lower-third-routed-pipeline`.

The partition prompt keeps its prose short so one answer covers the whole programme, so an
interview's `boundary_reason` is a few words ("Turn to Columbia protests") and its people
carry no description. This node is the separate summary step, the VoD counterpart of
`summarize-live-interview`: the same prompt (`interview-summary-live-prompt`), transcript cut
and answer checks, on the partition's items rather than a live hour's outbox actions, and with
no pipeline state.

- **Input.** The partition document (`{items: [...], ...}`); `transcript` is the whole asset's
  cues, normally `{{nodes.load_output.output.transcript}}`. `onlyWhen` (default
  `{path: kind, equals: [interview]}`) picks the items to summarize.
- **The call.** Each interview's cues are labelled `Name (role, affiliation)` from its
  participants, the middle is cut past `maxTranscriptChars`, and every job is submitted before
  any is polled. A rejected answer is asked again at `retryReasoningEffort` up to
  `maxRetries`, within `budgetSeconds`. Only the accepted call is recorded as the step's model
  invocation.
- **Output.** The same document. Each interview item gains `description` (the summary, else
  its `boundary_reason`), `summary_status` and, when skipped, `summary_reason`. Each
  participant gains `description`: the sentence about them, else their stated role and
  affiliation. Map the item's `description` onto the interview and the participant's onto the
  person.
- **One sentence too many (1.0.1).** On the last attempt, an answer rejected only for
  `too_many_sentences` is cut to the limit and accepted when the cut passes every check.
- **Never fatal.** No transcript (`transcript_unavailable`), a failed or late job
  (`model_error`) or an answer still rejected (`summary_rejected`) keeps the short line. Only a
  bad configuration fails the step.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `analysis` *(required)* |  | The partition with its items (normally Merge On-Screen Names' analysis): each item has kind, start_time, end_time, subject, boundary_reason, participants, topics and locations. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `analysis` |  | The input document, unchanged except for the interview items and a summaries count. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `enabled` | Summarize Interviews | `boolean` | config | `true` |  | Off: no model call; every interview keeps its boundary_reason as its description and is marked skipped with reason disabled. |
| `transcript` | Transcript | `text` | config | `` |  | The whole asset's cues as JSON ({start_time, end_time, speaker_id, text}, hh:mm:ss.sss from the asset's start), normally Load Output's transcript. An interview with no cue in it is skipped with reason transcript_unavailable. |
| `listPath` | Items Key | `text` | config | `items` |  | The top-level key of the input that holds the items. |
| `onlyWhen` | Only When | `json` | config | `{"path": "kind", "equals": ["interview"]}` |  | Which items are interviews: {path, equals}. Blank summarizes every item. |
| `prompt` | Prompt | `prompt_reference` | config | `{"promptId": "", "alias": "latest"}` |  | The summary prompt, normally Interview Summary (Live) (interview-summary-live-prompt): one interview's cues in, a description and one sentence per named participant out. |
| `model` | Model | `model_reference` | config | `{"kind": "providerModel", "providerId": "bedrock", "provider…` |  | The model the summary calls. |
| `maxTokens` | Max Output Tokens | `number (integer)` | config | `16000` |  | Passed as input.maxTokens. It bounds reasoning and the answer together; 0 lets the provider decide. |
| `reasoningEffort` | Reasoning Effort | `select` | config | `medium` |  | The first attempt's reasoning effort, sent as input.reasoning.effort; None sends no reasoning setting. |
| `retryReasoningEffort` | Retry Reasoning Effort | `select` | config | `high` |  | The reasoning effort a rejected answer is asked again with. Only a rejected answer pays for it. |
| `maxRetries` | Maximum Retries | `number (integer)` | config | `1` |  | How many times a rejected answer is asked again before the interview is skipped with reason summary_rejected. |
| `maxTranscriptChars` | Max Transcript Characters | `number (integer)` | config | `120000` |  | The most transcript JSON sent per interview. Past it the middle of the interview is cut and a marker cue says how many cues are left out. |
| `budgetSeconds` | Time Budget (seconds) | `number` | config | `600` |  | Wall-clock time for every summary job and retry together. A job still running when it ends is skipped with reason model_error. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Writes a prose description of each interview a whole-asset partition |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
