# Summarize Interview Segments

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
