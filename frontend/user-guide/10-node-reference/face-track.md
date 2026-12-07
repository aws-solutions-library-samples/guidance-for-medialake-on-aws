# Face Track

`face-track` · latest **1.0.0** · runs as `lambda`

> Turns per-window detections into tracks: one person's continuous presence within one shot.

Turns per-window detections into tracks: one person's continuous presence within one shot. Cut detection runs first, from the per-frame difference hashes face-detect already computed, because it bounds everything after it — without cuts a track continues across a shot change and two different people who stand in the same part of frame become one track and then one identity. Tracks are then assembled by greedy IoU within shots, which is sufficient at one frame per second because consecutive detections of one person overlap heavily and detections of different people rarely do; genuine ambiguity is resolved later by vector similarity in face-cluster, a better signal than geometry. Pose gating partitions rather than filters, so a track with only profile shots still yields a best frame — losing a person entirely is worse than showing a reviewer an imperfect crop. Quality ranking is RELATIVE within the asset and has no absolute floor: absolute sharpness and brightness windows were removed after measurement on a two-hour broadcast where the sharpness floor rejected 86.8% of faces and the brightness ceiling rejected 98-100% of the lightest-lit people's faces while passing 89% of a dark-skinned anchor's. Do not reintroduce an absolute quality gate here; it is a measured fairness liability, not a theoretical one.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `window_results` |  | The map-items result of face-detect — one entry per window, each carrying its detect artifact reference. An empty list is treated as a broken wire, not as an asset with no faces. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `tracks` |  | tracks is the reference to the immutable track artifact — one row per track with its frame span, sampled screen time, pose-ok count and ranked best frames. track_count, cut_count and detection_count describe what was assembled. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `assetId` | Asset ID | `text` | config |  |  | Falls back to the asset id carried on the map-items result entries. |
| `frameIntervalSec` | Frame Interval (seconds) | `number` | config | `1` |  | Sampling interval, used to convert a track's sampled frame count into screen time. Screen time counts SAMPLED frames rather than the span between first and last: a track that skipped frames was not on screen during the gap, and charging it for that time would inflate the rollups that decide who a video is about. |
| `cutHashDistance` | Cut Hash Distance | `number (integer)` | config | `22` |  | Difference-hash bit distance (of 64) at which the picture is treated as a new shot. Lower splits more aggressively — safer, since an over-split track is repaired by clustering while an under-split one merges two people. |
| `trackIouThreshold` | Track IoU Threshold | `number` | config | `0.3` |  | Box overlap required to continue a track into the next sampled frame. |
| `trackMaxFrameGap` | Track Max Frame Gap | `number (integer)` | config | `2` |  | Sampled frames a track may skip and still continue. At one frame per second a person turning away for two seconds is the same person; a longer gap starts merging people who happen to stand in the same place at different times. |
| `bestFramesPerTrack` | Best Frames Per Track | `number (integer)` | config | `10` |  | Ranked best frames retained per track. Ten is what the celebrity plurality vote needs and the ceiling on what a reviewer is shown; more would grow the artifact with no consumer. |
| `detectionArtifacts` | Detection Artifacts | `json` | config |  |  | Explicit list of detect-artifact references, for driving this node outside the normal map-items wiring. |
| `mapManifestUri` | Map Manifest URI | `text` | config |  |  | s3:// URI of the map-items run manifest whose chunk outputs hold the per-window detect references. Falls back to the manifest_uri on this node's input, which is what a map-items step reports — that node keeps per-chunk outputs out of its own output on purpose, so the manifest is the only way to reach them. |
| `shotBoundaries` | Shot Boundary Frames | `text` | config |  |  | Comma-separated shot-start frame numbers, normally wired from shot-detect's shot_boundaries output (PersonaIdentity §4.5). They are UNIONED into the same cut set the dHash detector produces, and assemble_tracks already terminates every open track at a cut — so containment needs no new mechanism. Unioned rather than substituted because the two detectors fail in opposite directions: dHash misses a cut between two similarly-lit shots, and the shot lane can be coarser than the frame grid. A MISSED cut is the expensive direction — it lets two people standing in the same part of frame become one track and then one identity — while an extra cut only splits one person's presence into two tracks, which the cluster step reunites by vector similarity. Absent boundaries change nothing: shots stay OPTIONAL for faces. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Turns per-window detections into tracks: one person's continuous presence |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
