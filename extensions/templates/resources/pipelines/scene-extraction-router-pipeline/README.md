# Scene Extraction — Routed

The unattended half of scene extraction: the same graph as **Scene Extraction — Episodic**,
started by the Content Routing labels instead of by hand. A `metadata-trigger` watches the
`analysis.content-routing` namespace and starts a run when an asset reaches production with
`editorialDomain = scripted` at a confidence of 0.9 or better.

**When it runs.** Routing itself fires once the asset has its filmstrip and its analysis
WAV, so this comes after it in the chain: ingest → Default Video → Analysis Audio → Content
Routing → here.
`rerun: once` means one start per asset, ever — a later re-write of the labels never starts
it again. Use the manual pipeline for a deliberate re-run.

**Why it is a separate pipeline.** `deploy_pipeline` refuses a graph in which a
`metadata-trigger` is not the only trigger node (PIPE_008), so a single body cannot offer
both entry points. The suite ships both and the body here is generated from the manual
one, which is what keeps the two graphs from drifting apart unnoticed.

**What it needs at import.** `content_routing_namespace_id` — the Content Routing schema's
**block id** in this deployment, not the string `analysis.content-routing`. The metadata
event carries whatever key the writer used, and `content-routing-pipeline` writes with
`{{ref:schema.content.routing}}`, which resolves to the id the import minted. So the Content
Routing Suite must be imported first, and the id read off it (Schemas → Content Routing).
A wrong id is not an error: it leaves an EventBridge rule that matches nothing and a
pipeline that never runs.

**Tuning.** Every knob is shared with the manual pipeline — variables are package-scoped,
so one value tunes both. The measured rationale for each default lives in
`episodic-scene-extraction-pipeline`'s manifest rather than being copied here.

## Choosing the filter

The default gate is one label with a floor: `editorialDomain = scripted` and
`editorialDomainConfidence >= 0.9`. That is deliberate.

Routing reports 98.4% weak-label accuracy on `editorialDomain` against 94.5% on
`programForm`, so the domain is the more reliable signal. And the errors are not
symmetrical: a false positive costs a whole run — $5.76 to $8.75 of model spend depending
on the vision model and frame width, 11 concurrent HEAVY functions, a 274-iteration
embedding fan-out — while a false negative is silent, the asset simply never getting
scenes with nothing reporting a failure.

The floor is 0.9 and not 0.95 because of a measurement, not a preference: the first real
asset through this pipeline, a 55-minute scripted programme, was labelled `scripted` with
`editorialDomainConfidence` exactly **0.9** after escalating to routing's second tier. At
0.95 it would never have started.

To narrow it further, add `programForm = long_form` to exclude short films and trailers, and
`productionStage = finished_program` to exclude rough cuts and raw footage. To widen it,
`editorialDomain in [scripted, factual]` brings in feature documentaries and factual series,
which also have scenes.

## Known limit

`Load Diarized Transcript` has `failOnEmpty: true`, and `load-output` raises on an absent
`speech.diarization` namespace *before* that flag is consulted — so an asset whose
diarization has not landed fails at that step, after the extraction and embedding fan-outs
have been paid for. Routing and diarization (Transcription & Diarization) both start on the
asset's analysis WAV, independently, so the two race, and `rerun: once` does not retry the
start. Until `load-output` can treat an absent namespace as "no transcript", expect this on
assets whose diarization is slower than their routing.
