# Echo (Rust, full middleware)

`echo-full-rs` · latest **1.0.0** · runs as `lambda`

> Reference Rust node using the FULL middleware decorator: reads input.json from the execution prefix, emits NodeRunStarted, runs the handler, writes output.json (node-IO envelope) + metadata.json,…

Reference Rust node using the FULL middleware decorator: reads input.json from the execution prefix, emits NodeRunStarted, runs the handler, writes output.json (node-IO envelope) + metadata.json, emits NodeRunCompleted to EventBridge, and returns {payload_uri, status, correlation_id} to Step Functions. On failure it writes error.json and surfaces the taxonomy errorType (NodeContractError, ...) so SFN Retry/Catch matches. Built x86_64 (native on the zip build host).

## Inputs

| Handle | Types | Description |
|---|---|---|
| `input` |  | Any JSON object payload; echoed back with a canonical digest. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `success` |  | The input data plus its canonical digest, written to output.json. |
| `failure` |  | Emitted when input data is not an object (NodeContractError). |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Reference Rust node using the FULL middleware decorator: reads input.json |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
