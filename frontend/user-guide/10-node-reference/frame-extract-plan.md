# Frame Extract Plan

`frame-extract-plan` · latest **1.0.0** · runs as `lambda`

> Splits a video into extraction windows for a 'map-items' fan-out over 'extract-frames', which is what removes the ~2-hour ceiling a single invocation has.

Plans the frame-extraction windows for a video analysis run. Resolves the asset's
registered `proxy/viewing` representation as its subject, reads the probed
duration, and fans the timeline out into windows for `extract-frames` to decode.

Emits `frame_interval_seconds` (= 1/fps) alongside the rate, because `face-plan`,
`face-track` and `face-name` need the interval to turn a frame ordinal into a
timestamp. A rate here and an interval configured separately there are two values
that must agree, and a mismatch shifts every result by a constant factor with
nothing failing anywhere.

| | |
|---|---|
| Lambda profile | `VCPU_1` (1769 MB, ~1.00 vCPU) |
| Declared timeout | 35 s (overrides the profile) |
| Architecture | arm64 |
| Consumes | `subject: required`, accepts `proxy/viewing` then `source/original` |

### Cost Optimization and Performance

#### Why this node was profiled

It previously declared `lambda_profile: API`. That profile's 35 s timeout is API
Gateway's 29 s integration limit plus buffer — a number with no meaning for a node
invoked by Step Functions — and its memory resolved to 256 MB, roughly 0.15 vCPU.

The symptom was a ~10 s state doing a few seconds of work. Decomposing one
invocation's CloudWatch `REPORT` at 256 MB:

```
+0.20s  START            (Init Duration: 200 ms)
+5.30s  handler's first log line
+0.17s  EMF metrics
+4.03s  END
```

~5.3 s before the handler produced anything and ~4.0 s after it had finished,
against a 200 ms init. Init being small is the tell: this was never a cold-start
problem. It was boto3 client construction, credential resolution and TLS
handshakes to S3, EventBridge and the Asset Service, all executing at 0.15 vCPU.

**`Max Memory Used` never exceeded 140 MB at any size tested.** Memory is not the
constraint for this node; it is purely a CPU dial, because Lambda allocates CPU in
proportion to memory (1769 MB = exactly one vCPU, scaling linearly).

#### Test setup

| | |
|---|---|
| Environment | Test deployment, `us-east-1`, resource prefix `ml2` |
| Pipeline | `Shot-Detection-V2` (`<pipeline-id>`) |
| Asset | `regress-shots-fivecut.mp4` (`<asset-id>`) |
| Asset duration | 10 s, 5 shot changes |
| Subject resolved | `proxy/viewing`, 1920x1080 H.264 |
| Work performed | resolve subject, read duration, plan 1 window, write plan artifact to S3 |

Measured by invoking the node Lambda directly with the exact payload Step
Functions sends (lifted from `taskScheduledEventDetails.parameters`) and parsing
`Duration` / `Billed Duration` / `Init Duration` out of the `REPORT` line. Direct
invocation rather than end-to-end pipeline runs, because end-to-end totals for
this pipeline vary 53.9–60.2 s at identical configuration — too noisy to resolve a
single state.

**Design: randomized blocks.** 6 blocks x 12 (node x memory) cells, cells shuffled
within each block against a fixed seed, preceded by a discarded warm-up pass. An
earlier monotonic sweep (512 -> 1024 -> 1769 -> 2560, once) could not separate a
memory effect from drift correlated with time, and its very first sample landed
4929 ms on a rung whose median is ~1990 ms. 648 usable samples, 0 discarded.

Updating `MemorySize` replaces the execution environment, so invocation #1 after
each update is a guaranteed cold start and the rest reuse that container. Cold and
warm are labelled from the presence of `Init Duration`, and a mislabelled sample is
marked rather than averaged in.

#### Results

Cold (n=6 per rung) — the case that governs this node, since a planner runs once
per pipeline execution:

| Memory | vCPU | median | mean | stdev | p95 | min–max | GB-s | $/100k |
|---|---|---|---|---|---|---|---|---|
| 512 MB | 0.29 | 5243 ms | 5300 | 212 | 5662 | 5063–5662 | 2.743 | $3.66 |
| 1024 MB | 0.58 | 2958 ms | 3046 | 226 | 3494 | 2888–3494 | 3.207 | $4.28 |
| **1769 MB** | **1.00** | **2531 ms** | 2546 | 306 | 2938 | 2169–2938 | 4.822 | $6.43 |
| 2560 MB | 1.45 | 1991 ms | 1984 | 189 | 2199 | 1743–2199 | 5.605 | $7.47 |

Warm (n=48 per rung):

| Memory | vCPU | median | mean | stdev | p95 | min–max | GB-s | $/100k |
|---|---|---|---|---|---|---|---|---|
| 512 MB | 0.29 | 817 ms | 832 | 59 | 922 | 740–1019 | 0.409 | $0.55 |
| 1024 MB | 0.58 | 704 ms | 718 | 62 | 854 | 599–903 | 0.705 | $0.94 |
| **1769 MB** | **1.00** | **685 ms** | 695 | 72 | 777 | 621–1063 | 1.184 | $1.58 |
| 2560 MB | 1.45 | 656 ms | 667 | 48 | 772 | 577–818 | 1.641 | $2.19 |

Marginal cost per second of latency bought, per 1000 invocations:

| Step | Cold | Warm |
|---|---|---|
| 512 -> 1024 | **$0.00271** | $0.03477 |
| 1024 -> 1769 | $0.05041 | $0.33375 |
| 1769 -> 2560 | $0.01933 | $0.21166 |

#### Conclusions

**Getting off 512 MB is the whole win.** 512 -> 1024 buys 2.28 s per cold
invocation at $0.0027 per second saved — an order of magnitude cheaper per unit
than any step above it, and consistent across all three nodes benchmarked.

**Warm is nearly memory-insensitive.** Across a 5x memory range warm latency
improves ~20%, and `1024 -> 1769` moves it 19 ms. A node whose invocations are
predominantly warm — a map processor called once per work item, rather than a
planner called once per run — should stay on `BACKGROUND` (1024 MB); paying for a
full vCPU there costs $0.33 per second saved.

**This node is the noisiest of the three at 1769 MB** (stdev 306 ms, spread
2169–2938, no single outlier), which is why its `1024 -> 1769` marginal cost looks
worse than its siblings'. `VCPU_1` is still the right rung: the absolute increment
is ~$0.00003 per pipeline execution, and the pooled cold curve across all three
planners falls to 0.41x of the 512 MB baseline at 1769 MB.

**Do not go above 1769 MB.** Returns past it are inconsistent — this node gains
540 ms, `shot-plan` gains 323 ms, `face-plan` gets *slower* — for +45% memory.

#### What is left

Cold bottoms out near 1900–2500 ms and warm near 600–700 ms, both largely
insensitive to memory above the knee. That residual is network round trips —
`resolve_subject`, the asset-detail fetch, the S3 artifact write — which CPU cannot
shrink. Reducing it needs process-level boto3 client reuse in the
`node-middleware-python` layer, where clients are currently cached per accessor
instance and so rebuilt on every fresh container. That is a layer change, not a
sizing one, and is not addressed here.

#### Reproducing

The profile is declared in `node-manifest.json` as `compute.profile`. A node may
override any single dimension with `compute.memory_mb`, `compute.timeout_seconds` or
`compute.ephemeral_mb`; all are clamped to Lambda's limits. Note that changing a
profile only reaches a deployed pipeline after that pipeline is redeployed —
`cdk deploy` republishes the node artifact but does not re-provision existing
per-pipeline Lambdas.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `source` |  | The upstream carrying both the video location and its duration. 'mediaconvert-proxy-finalize' emits 'output_location' and 'technical.duration_seconds', which is exactly the pair this node needs and the reason it sits after it. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `plan` |  | Carries 'windows' (the map items), 'frames_prefix' (the one prefix every window writes into and shot-plan lists), and the three numbers that DEFINE the frame ordinal: 'extracted_fps', 'window_seconds' and 'ordinal_margin'. The last two used to be internal, which was only safe for a consumer that LISTS the prefix; one that turns a time into a key by arithmetic needs them, and a copy it re-derives is a second place they can drift. |
| `failure` |  | Emitted when no source or no duration can be resolved, or when the window count exceeds the plan cap — which in practice means the duration was reported in the wrong unit rather than the asset being that long. |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `sourceUri` | Source Video URI | `text` | config | `` |  | s3:// URI every window extracts from. Leave empty to take it from the wired upstream. Point it at a viewing proxy, not an original. |
| `assetId` | Asset ID | `text` | config | `` |  | Scopes the shared frames prefix. Required rather than optional: every window must be handed the SAME prefix, or shot-plan lists only part of the grid and the lane describes a shorter video than the one that ran. |
| `fps` | Frames Per Second | `number` | config | `4` |  | Extraction rate, defaulting to 4 — taken from the algorithm's own COARSE_FPS constant rather than written here again. It also sets the ordinal block width per window, so it must match what 'extract-frames' is configured with; wire both from one variable. |
| `durationSeconds` | Duration (seconds) | `number` | config | `` |  | Asset duration. Empty reads 'technical.duration_seconds' from the upstream. If neither is available the node REFUSES rather than guessing: a wrong duration does not fail, it truncates the asset or fans out windows past its end. |
| `windowSeconds` | Window (seconds) | `number` | config | `300` |  | Content seconds per 'extract-frames' invocation, default 300. Sized against the DECODE budget rather than the frame count: the HEAVY profile allows 900 s, and five minutes of content plus its uploads finishes with wide margin even if a proxy decodes only at real time. Raising it risks the single failure this fan-out exists to avoid; lowering it only adds invocations. |
| `outputPrefix` | Output Prefix (override) | `text` | config | `` |  | Where every window's frames land, relative to the run's data bucket. Defaults to a per-asset, PER-NODE-INSTANCE path under the execution prefix: the instance is what keeps two extraction plans for one asset in one run apart, and the execution prefix is what makes the grid expire with the run rather than accumulating. Overriding this takes both guarantees away — two plans given the same literal prefix overwrite each other's frames, and a consumer that lists it reads a mixture of two rates. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Splits a video into extraction windows for a 'map-items' fan-out over |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
