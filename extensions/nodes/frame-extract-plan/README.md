# Frame Extract Plan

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

## Cost Optimization and Performance

### Why this node was profiled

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

### Test setup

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

### Results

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

### Conclusions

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

### What is left

Cold bottoms out near 1900–2500 ms and warm near 600–700 ms, both largely
insensitive to memory above the knee. That residual is network round trips —
`resolve_subject`, the asset-detail fetch, the S3 artifact write — which CPU cannot
shrink. Reducing it needs process-level boto3 client reuse in the
`node-middleware-python` layer, where clients are currently cached per accessor
instance and so rebuilt on every fresh container. That is a layer change, not a
sizing one, and is not addressed here.

### Reproducing

The profile is declared in `node-manifest.json` as `compute.profile`. A node may
override any single dimension with `compute.memory_mb`, `compute.timeout_seconds` or
`compute.ephemeral_mb`; all are clamped to Lambda's limits. Note that changing a
profile only reaches a deployed pipeline after that pipeline is redeployed —
`cdk deploy` republishes the node artifact but does not re-provision existing
per-pipeline Lambdas.
