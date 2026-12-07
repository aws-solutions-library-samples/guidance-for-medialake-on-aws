# Echo (Rust)

`echo-rs` · latest **1.0.0** · runs as `lambda`

> Reference Rust pipeline node (ZIP).

Reference Rust pipeline node (ZIP). Echoes its input unchanged and returns a canonical-JSON SHA-256 digest of the payload, produced by the shared Rust node-middleware crate (byte-identical to the Python/JS middleware). Built x86_64 because the zip-build CodeBuild project is an x86_64 host that cannot cross-link arm64; arm64 Rust nodes must be packaging=container (built natively on the arm64 image project). Demonstrates the provided.al2023 + bootstrap zip path and the node error taxonomy.

## Inputs

| Handle | Types | Description |
|---|---|---|
| `input` |  | Any JSON payload; echoed back unchanged. |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `success` |  | The input payload plus its canonical digest. |
| `failure` |  | Emitted when the input is not a JSON object (contract error). |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Reference Rust pipeline node (ZIP). |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
