# Echo (Java)

`echo-java` · latest **1.0.0** · runs as `lambda`

> Reference Java pipeline node on the java21 managed Lambda runtime.

Reference Java pipeline node on the java21 managed Lambda runtime. Extends the Java node-middleware NodeHandler: reads input.json, emits NodeRunStarted, runs the handler, writes output.json (node-IO envelope) + metadata.json, emits NodeRunCompleted, and returns {payload_uri, status, correlation_id}. On failure it writes error.json and surfaces the taxonomy errorType so Step Functions Retry/Catch matches. Canonical-JSON digests are byte-identical to the Python/JS/Rust middleware.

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
| `1.0.0` | 2026-11-30 | feature | Initial release. Reference Java pipeline node on the java21 managed Lambda runtime. |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
