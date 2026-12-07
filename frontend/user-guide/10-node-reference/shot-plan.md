# Shot Plan

`shot-plan` · latest **1.0.0** · runs as `lambda`

> Builds the coarse embedding grid and the embed batches for native shot detection (PersonaIdentity §4.1).

Plans the embedding batches for shot detection. Reads the frame manifest produced
by `extract-frames`, groups frames into batches for `shot-embed`, and writes the
batch plan as an artifact.

| | |
|---|---|
| Lambda profile | `VCPU_1` (1769 MB, ~1.00 vCPU) |
| Declared timeout | 35 s (overrides the profile) |
| Architecture | arm64 |

### Cost Optimization and Performance

#### Why this node was profiled

It previously declared `lambda_profile: API`, resolving to 256 MB (~0.15 vCPU).
That profile's 35 s timeout is API Gateway's 29 s integration limit plus buffer,
which is meaningless for a node invoked by Step Functions.

The node is orchestration — read a manifest, group items, write a manifest — and
was taking ~10 s in the pipeline. Almost none of that was its own work: at 256 MB
roughly 8 s per fresh container went on boto3 client construction, credential
resolution and TLS handshakes, against a 200 ms init.

**`Max Memory Used` never exceeded 140 MB at any size tested**, so memory is not
the constraint. Lambda allocates CPU in proportion to memory (1769 MB = exactly one
vCPU, linear), which makes memory the only available CPU dial.

#### Test setup

| | |
|---|---|
| Environment | Test deployment, `us-east-1`, resource prefix `ml2` |
| Pipeline | `Shot-Detection-V2` (`<pipeline-id>`) |
| Asset | `regress-shots-fivecut.mp4` (`<asset-id>`) |
| Asset duration | 10 s, 5 shot changes |
| Upstream input | frame manifest from `extract-frames`, 4 fps off the 1080p proxy |
| Work performed | read frame manifest, group into batches, write batch plan to S3 |

Measured by invoking the node Lambda directly with the exact payload Step
Functions sends, parsing the CloudWatch `REPORT` line. Direct invocation rather
than end-to-end runs, because end-to-end totals for this pipeline vary
53.9–60.2 s at identical configuration.

**Design: randomized blocks.** 6 blocks x 12 (node x memory) cells shuffled per
block against a fixed seed, with a discarded warm-up pass first. Replaces an
earlier monotonic sweep that could not distinguish a memory effect from
time-correlated drift. 648 usable samples across three nodes, 0 discarded.

#### Results

Cold (n=6 per rung) — the governing case, since this node runs once per execution:

| Memory | vCPU | median | mean | stdev | p95 | min–max | GB-s | $/100k |
|---|---|---|---|---|---|---|---|---|
| 512 MB | 0.29 | 5079 ms | 5130 | 160 | 5428 | 4981–5428 | 2.665 | $3.55 |
| 1024 MB | 0.58 | 2699 ms | 2667 | 94 | 2740 | 2495–2740 | 2.929 | $3.91 |
| **1769 MB** | **1.00** | **1942 ms** | 2048 | 206 | 2367 | 1877–2367 | 3.801 | $5.07 |
| 2560 MB | 1.45 | 1618 ms | 1653 | 112 | 1809 | 1549–1809 | 4.569 | $6.09 |

Warm (n=48 per rung):

| Memory | vCPU | median | mean | stdev | p95 | min–max | GB-s | $/100k |
|---|---|---|---|---|---|---|---|---|
| 512 MB | 0.29 | 634 ms | 636 | 72 | 722 | 542–971 | 0.317 | $0.42 |
| 1024 MB | 0.58 | 561 ms | 567 | 49 | 649 | 477–763 | 0.561 | $0.75 |
| **1769 MB** | **1.00** | **564 ms** | 570 | 57 | 672 | 482–749 | 0.976 | $1.30 |
| 2560 MB | 1.45 | 516 ms | 527 | 46 | 594 | 436–675 | 1.292 | $1.72 |

Marginal cost per second of latency bought, per 1000 invocations:

| Step | Cold | Warm |
|---|---|---|
| 512 -> 1024 | **$0.00148** | $0.04456 |
| 1024 -> 1769 | $0.01537 | no gain (-3 ms) |
| 1769 -> 2560 | $0.03166 | $0.08815 |

#### Conclusions

**512 -> 1024 is the decisive step**: 2.38 s saved per cold invocation at $0.0015
per second — the cheapest step measured on any of the three nodes.

**1024 -> 1769 is worth taking here**, unlike on the warm axis: a further 757 ms
cold at $0.015 per second saved. Warm, the same step is a *regression within
noise* (-3 ms) while costing 74% more per invocation, which is the clearest single
illustration that the right rung depends on whether a node's invocations are
predominantly cold or warm.

**1769 -> 2560 is not worth taking.** 323 ms for +45% memory, at double the unit
cost of the previous step, and the effect does not reproduce across the other two
nodes (`face-plan` gets slower).

This node showed the tightest cold variance of the three at 1024 MB (stdev 94 ms),
which makes its curve the most trustworthy of the set.

#### What is left

Cold floors near 1900 ms and warm near 520–560 ms, both largely memory-insensitive
above the knee — network round trips for the manifest read and the artifact write.
Shrinking that needs process-level boto3 client reuse in the
`node-middleware-python` layer rather than more CPU.

#### Reproducing

The profile is `compute.profile` in `node-manifest.json`; `compute.memory_mb`,
`compute.timeout_seconds` and `compute.ephemeral_mb` override individual
dimensions and are clamped to Lambda's limits. A profile change reaches a deployed
pipeline only after that pipeline is redeployed.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `frames_output` |  | Output from the upstream frame-extraction step, carrying the frame-sequence prefix and the source frame rate. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `embed_plan` |  | batches[] is the map-items payload — one entry per shot-embed invocation, each with its frame keys and its global first coarse index. frame_stride and source_fps are what shot-detect converts coarse indices back to source frames with. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `framesPrefix` | Frames Prefix | `text` | config |  |  | s3:// URI of the frame-sequence output directory. Falls back to the upstream step's frames_prefix. No default — a guessed prefix lists nothing and reports an empty asset, which reads as 'this video has no frames' rather than 'the wiring is wrong'. |
| `sourceFps` | Extracted Frame Rate | `number` | config |  |  | The rate the frames IN THE PREFIX represent — one frame per second of source means 1.0, NOT the source video's 30.0. The two readings differ by the extraction interval, and using the source rate would give a stride of 8 over frames already a second apart: an 8-second grid and a lane of shots nobody cut. Required, not defaulted: a wrong rate does not error, it changes the grid density, and every threshold was calibrated at 4 fps. |
| `frameKeys` | Explicit Frame Keys | `json` | config |  |  | An ordered list of S3 keys to use instead of listing the prefix. Two uses: a caller that already knows the keys pays for no listing, and a re-drive gets exactly the frames the first run saw. |
| `acknowledgeUncalibratedGrid` | Acknowledge Uncalibrated Grid | `boolean` | config | `false` |  | Proceed when the extracted frames are sparser than the 4 fps grid every distance threshold was calibrated on. Needed because this repo's managed frame-sequence output floors at 1 fps (frame_interval_seconds min=1), so a pipeline built on it CANNOT reach the calibrated grid. An uncalibrated grid does not error — it OVER-CUTS, applying the same cosine threshold to four times as much content change per pair, with no symptom in the output. The flag exists so that is a recorded decision rather than an accident; a hard refusal would make shot detection unreachable instead of merely uncalibrated. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Builds the coarse embedding grid and the embed batches for native shot |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
