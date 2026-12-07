# News Person Faces

Face-based person identity for news interviews on video on demand (person-faces spec): who is on screen, and face evidence for naming the speakers, as another way
to track people beside the name cards and the transcript. Installed by
[News Persona Package](../../../packages/news-persona-package/README.md) 5.7.0 and later.

## When it starts, and why then

The trigger waits for five conditions on the asset: a viewing proxy, a transcript,
diarization, a Content Routing `editorialDomain` in `faces_editorial_domains` (default
`[news]`), and the `editorial.interviews-committed` marker. The
[routed interview pipeline](../news-interview-lower-third-routed-pipeline/README.md)
4.7.0 writes that marker as its **last** step, after the interview lane (whose rows carry
each participant's `name_on_screen` and `name_on_screen_origin`) and the participant
links. So when this pipeline starts, everything it reads exists. Each completed routed
run writes a new marker version and starts this pipeline again; the re-run replaces the
asset's previous faces in the face-cluster registry (`retire`), never adds to them.

## What it does

`presign-url` and `load-output` read the transcript turns; `frame-extract-plan`,
`extract-frames`, `face-plan`, `face-detect` and `face-track` find the faces;
`face-cluster` 1.2.0 groups them through a per-run collection the entities domain opens and
registers for teardown; `face-name` 1.4.0 runs the celebrity vote as evidence only;
[`assign-asset-faces`](../../../../nodes/assign-asset-faces/README.md) 1.0.0 decides who is
on screen and what the faces say about the speakers; `update-asset-metadata` writes the
`appearances.people` lane.

It is review-gated without waiting: an identify match between 85 and 99, a same-face
question, a card that disagrees with a face, a spoken name that disagrees with a face, all
become items in the identity review queue (`/review/identity`). The pipeline holds no task
token; decisions apply later and show on the asset through the faces labels read.

## The tenant face switch

| Mode | What runs |
|---|---|
| `off` | Nothing is clustered; the lane write is skipped. |
| `hour_only` | Faces are clustered and labelled for this asset only (`Face F{n}`); card + face pairs name faces on screen; no identify, no registry, nothing stored. |
| `persistent` | Global face ids (`Face {n}`), identify at 99 or more, card binding and enrollment, review items. |

## Variables

`faces_editorial_domains`, `frame_fps` (1), `extract_window_seconds` (300),
`extract_concurrency` (8), `max_concurrency` (8, caps Rekognition calls per asset),
`face_celebrity_evidence` (true).

## Frames come from the viewing proxy (1.0.1)

1.0.0 wired the frame plan after `load-output`, whose output carries the transcript's
`source_uri`. `frame-extract-plan` takes an upstream location as an explicit choice of
bytes, so every window pointed ffmpeg at `transcript.json` and the run failed in
`extract-frames` before any face was detected. 1.0.1 resolves the trigger's `proxy`
representation with its own `presign-url` step (`n_resolve_proxy`, video only), ahead of
the transcript, and passes its `uri` as the frame plan's `sourceUri`.

## Faces are identified and the lane is written (1.0.2)

1.0.2 runs [`assign-asset-faces`](../../../../nodes/assign-asset-faces/README.md) 1.0.1.
1.0.0 of that node failed on its last write, so no `appearances.people` lane was written,
and refused every crop on a sharpness floor that sampled proxy frames never reach, so no
face was identified or resolved in the face-cluster registry.

## Many faces per asset (1.0.3)

1.0.3 runs `assign-asset-faces` 1.0.2, which asks the face-cluster registry about at most 5
faces per call. With 1.0.2 an asset with 30 resolvable faces timed out at the API (29 s) and
one with more than 200 faces was refused, so none of their faces got a global face id.

## Starts on routing and the committed marker (1.0.4)

1.0.4 starts on two conditions: News routing and the `editorial.interviews-committed`
marker. Up to 1.0.3 it also waited for the proxy, transcript and diarization events. An
asset ingested before the pipeline was installed never sends those again, so re-running
Content Routing on it ran the interviews but never this pipeline. The interviews pipeline
that writes the marker already requires all three, and the proxy and transcript steps now
read the asset's current `proxy/viewing` and `text/transcript` representations instead of
the trigger's pinned versions. `assign-asset-faces` keys the speaker numbering of human
decisions by a hash of the transcript's turns, its fallback when no diarization version is
given.

## Deferred faces are sent again (1.0.5)

1.0.5 runs `assign-asset-faces` 1.0.3, which sends a face again when the registry defers
it with `mint_budget` (up to 3 more times) and sends card-named faces first. With 1.0.4,
five assets resolving at once met on the registry's mint lease, and one asset's three
card-named guests were deferred and never bound or enrolled.

## One run per interviews commit (1.0.6)

1.0.6 starts on the `editorial.interviews-committed` marker alone: one condition on the
namespace and one that its `producer` is a news interview pipeline, both seen in the same event.
1.0.5 also waited for the Content Routing decision, so re-running Content Routing on an asset
paired the new decision with the previous run's marker and started a run over the old
interviews, and the run after the new commit then replaced it. Content Routing still decides
which assets get here: the interviews pipeline that writes the marker starts only on the
editorial domains in `lower_third_routed_editorial_domains`. `faces_editorial_domains` is
removed.
