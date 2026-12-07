# Face Plan

`face-plan` · latest **1.0.0** · runs as `lambda`

> Builds the frame manifest and the probe plan for the native face pipeline.

Plans the face-detection probe windows. Reads the extracted frames, groups them
into detection windows for `face-detect`, and writes the window plan as an
artifact. Consumes `frameIntervalSec` from `frame-extract-plan` so a frame ordinal
can be converted to a timestamp.

| | |
|---|---|
| Lambda profile | `VCPU_1` (1769 MB, ~1.00 vCPU) |
| Declared timeout | 35 s (overrides the profile) |
| Architecture | arm64 |

### Cost Optimization and Performance

#### Why this node was profiled

It previously declared `lambda_profile: API`, resolving to 256 MB (~0.15 vCPU) —
a profile whose 35 s timeout derives from API Gateway's 29 s limit and has no
bearing on a node invoked by Step Functions.

At 256 MB roughly 8 s per fresh container went on boto3 client construction,
credential resolution and TLS handshakes, against a 200 ms init, for a node whose
own work is reading a manifest and writing one.

**`Max Memory Used` never exceeded 140 MB at any size tested.** Memory is not the
constraint; because Lambda allocates CPU in proportion to memory (1769 MB = one
vCPU, linear), memory is simply the CPU dial.

#### Test setup

| | |
|---|---|
| Environment | Test deployment, `us-east-1`, resource prefix `ml2` |
| Pipeline | `Face-Appearances-Vid2` (`<pipeline-id>`) |
| Asset | `regress-realface-vid.mp4` (`<asset-id>`) |
| Asset duration | 4 s, 1 photographic face, 864x1080 proxy |
| Upstream input | frames extracted at 1 fps off the registered `proxy/viewing` |
| Work performed | read frame manifest, group into probe windows, write plan to S3 |

A deliberately **different pipeline and different asset** from the other two nodes
benchmarked (`frame-extract-plan`, `shot-plan`, both on `Shot-Detection-V2`), so
agreement between them is evidence about the shared middleware rather than about
one code path or one input.

The asset was purpose-built for this work. The pre-existing
`regress-faces-portrait.mp4` fixture runs clean but yields zero detections,
because its content is a flat vector cartoon that Rekognition's face detector does
not recognise — so it could never distinguish a working detection path from a
broken one. `regress-realface-vid.mp4` is a 4 s clip generated from
`regress-real-face.jpg` and does produce detections (4 across 4 frames, clustered
to 1 person).

Measured by direct Lambda invocation with the exact Step Functions payload,
parsing the CloudWatch `REPORT` line, rather than end-to-end runs (which vary by
several seconds at identical configuration).

**Design: randomized blocks.** 6 blocks x 12 (node x memory) cells shuffled per
block against a fixed seed, with a discarded warm-up pass. 648 usable samples
across the three nodes, 0 discarded.

#### Results

Cold (n=6 per rung) — the governing case, since this node runs once per execution:

| Memory | vCPU | median | mean | stdev | p95 | min–max | GB-s | $/100k |
|---|---|---|---|---|---|---|---|---|
| 512 MB | 0.29 | 5027 ms | 5081 | 135 | 5300 | 4950–5300 | 2.636 | $3.51 |
| 1024 MB | 0.58 | 2777 ms | 2772 | 55 | 2829 | 2685–2829 | 3.036 | $4.05 |
| **1769 MB** | **1.00** | **1892 ms** | 1940 | 141 | 2135 | 1791–2135 | 3.687 | $4.92 |
| 2560 MB | 1.45 | 1968 ms | 1987 | 129 | 2145 | 1850–2145 | 5.587 | $7.45 |

Warm (n=48 per rung):

| Memory | vCPU | median | mean | stdev | p95 | min–max | GB-s | $/100k |
|---|---|---|---|---|---|---|---|---|
| 512 MB | 0.29 | 634 ms | 652 | 65 | 782 | 565–784 | 0.317 | $0.42 |
| 1024 MB | 0.58 | 605 ms | 611 | 63 | 717 | 517–825 | 0.606 | $0.81 |
| **1769 MB** | **1.00** | **588 ms** | 595 | 63 | 711 | 471–731 | 1.017 | $1.36 |
| 2560 MB | 1.45 | 575 ms | 598 | 73 | 718 | 520–968 | 1.438 | $1.92 |

Marginal cost per second of latency bought, per 1000 invocations:

| Step | Cold | Warm |
|---|---|---|
| 512 -> 1024 | **$0.00237** | $0.13469 |
| 1024 -> 1769 | $0.00982 | $0.32229 |
| 1769 -> 2560 | no gain (-76 ms) | $0.41891 |

#### Conclusions

**This node draws the cleanest curve of the three** — cold stdev of 55 ms at
1024 MB and 141 ms at 1769 MB — and it is the one that most clearly bounds the
ladder: at 2560 MB it gets *slower* (1968 ms vs 1892 ms) while costing 52% more
per invocation. Whatever the remaining 1.9 s is, it is not CPU-bound.

**512 -> 1024 -> 1769 is monotonic and worthwhile**: 2.25 s then a further 0.88 s,
at $0.0024 and $0.0098 per second saved. `1024 -> 1769` is cheaper here than on
either sibling node, which is why `VCPU_1` is the right rung for the planners as a
group even though `frame-extract-plan` alone looks marginal.

**Never pay for memory on the warm axis for this node.** Every warm step costs
$0.13–0.42 per second saved for gains of 13–29 ms, all inside one standard
deviation.

#### A clean natural control

During deployment this node's two instances were briefly resized independently:
the `Face-Appearances-Vid2` copy had been re-provisioned at 1769 MB while the
`Face-Appearances-Img` copy was still at 256 MB. Both ran cold within the same
two-minute window on identical code:

| Instance | Memory | Cold duration |
|---|---|---|
| `<prefix>-<env>-pipe-<image-pipeline>-face_plan` | 256 MB | 10.2 s |
| `<prefix>-<env>-pipe-<video-pipeline>-face_plan` | 1769 MB | 2.4 s |

Redeploying the image pipeline then took its own copy to 2.8 s. Same handler, same
input shape, memory the only variable — 3.6x on one pipeline, 4.25x across the
pair.

#### What is left

Cold floors near 1900 ms and warm near 575–605 ms, both insensitive to memory
above the knee, and at 2560 MB cold regresses. That residual is network round
trips — the manifest read and the artifact write — and needs process-level boto3
client reuse in the `node-middleware-python` layer rather than more CPU.

#### Reproducing

The profile is `compute.profile` in `node-manifest.json`; `compute.memory_mb`,
`compute.timeout_seconds` and `compute.ephemeral_mb` override individual
dimensions, clamped to Lambda's limits. A profile change reaches a deployed
pipeline only after that pipeline is redeployed.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `frames_output` |  | Output from the upstream mediaconvert-submit step (or any step carrying asset_id plus the frame-sequence prefix). May also carry shot_boundaries when a shots lane has been produced. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `probe_plan` |  | windows[] is the map-items payload — one entry per detect invocation, each carrying its frame indices and keys. frames is the {uri, total_items, parts, sha256} reference to the immutable frames artifact. frame_count, window_count, skipped_frames and frame_interval_sec describe what was planned. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `assetId` | Asset ID | `text` | config |  |  | The asset being analysed. Falls back to inputs.data.detail.asset_id then inputs.data.asset_id. |
| `framesPrefix` | Frames Prefix | `text` | config |  |  | s3:// URI of the frame-sequence output directory. Falls back to the upstream step's frames_prefix, then to the common prefix of an upstream frame_manifest — the shape mediaconvert-proxy-finalize actually emits. No default — guessing a prefix would list something, find no frames, and report an empty asset. |
| `frameUris` | Explicit Frame URIs | `json` | config |  |  | An ordered list of s3:// URIs to use as the frame set, bypassing the prefix listing. This is how a single still image is analysed: a photograph is a one-frame timeline, but its key carries no frame number, so the listing path cannot see it at all. One bucket only, no repeated keys, and timestamps come from position in this list. |
| `frameIntervalSec` | Frame Interval (seconds) | `number` | config | `1` |  | Sampling interval the frames were extracted at, used to derive each frame's timestamp. Range 0.2–10. Note the managed mediaconvert-submit frame_sequence output takes an INTEGER interval_seconds with a minimum of 1, so anything denser than 1 fps must come from ffmpeg extraction instead. |
| `framesPerWindow` | Frames Per Window | `number (integer)` | config | `30` |  | How many frames one face-detect invocation packs into a single grid. Capped at 30 (6x5 at 320x216 within a 1920x1080 canvas): DetectFaces returns at most the 100 largest faces per image, so a denser grid loses faces in crowded windows with no error to show for it. |
| `shotBoundaries` | Shot Boundary Frames | `text` | config |  |  | Comma-separated shot-start frame indices, normally wired from a shots lane. When present the dense-skip predicate keeps only the opening frames of each shot. When absent every frame is probed. |
| `keepFramesPerShot` | Frames Kept Per Shot | `number (integer)` | config | `3` |  | How many opening frames of each shot survive the dense-skip predicate. First rather than evenly spaced: a shot's opening frames are where a new face enters, and someone present throughout is caught by the frames that are kept anyway. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Builds the frame manifest and the probe plan for the native face pipeline. |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
