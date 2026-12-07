//! Reference Rust pipeline node — `echo-rs`.
//!
//! Proves the end-to-end Rust node path: `provided.al2023` custom runtime, a
//! `bootstrap` binary built by the zip buildspec's Rust branch, provisioned by
//! the provisioner with `Handler=bootstrap`. It echoes its input and
//! demonstrates using the shared node middleware (canonical-JSON replay digest,
//! the node context, and the error taxonomy).

use lambda_runtime::{run, service_fn, tracing, Diagnostic, LambdaEvent};
use medialake_node_middleware::{canonical_json, sha256_digest, NodeContext, NodeError};
use serde_json::{json, Value};

#[tokio::main]
async fn main() -> Result<(), lambda_runtime::Error> {
    tracing::init_default_subscriber();
    run(service_fn(handler)).await
}

// Returning `Diagnostic` as the error makes Lambda serialise `errorType` as the
// node error-taxonomy class name (e.g. NodeContractError), which is what Step
// Functions Retry/Catch ErrorEquals matches. A bare Box<dyn Error> would
// serialise the Rust type name and break the retry contract.
async fn handler(event: LambdaEvent<Value>) -> Result<Value, Diagnostic> {
    let (payload, _ctx) = event.into_parts();

    // Identity is injected as env vars by the provisioner.
    let node_ctx = NodeContext::from_identity_env();

    // Demonstrate the replay-critical middleware: a canonical digest of the
    // input, byte-identical to the Python/JS middleware for the same value.
    let input_digest = sha256_digest(&payload);

    // A trivial contract check to exercise the error taxonomy: reject a
    // non-object payload as a deterministic contract error (never retried).
    // The NodeError -> Diagnostic conversion (middleware `lambda` feature)
    // surfaces "NodeContractError" as the Lambda errorType.
    if !payload.is_object() && !payload.is_null() {
        return Err(NodeError::Contract("echo-rs expects a JSON object input".to_string()).into());
    }

    Ok(json!({
        "status": "processed",
        "handle": "success",
        "echo": payload,
        "inputDigest": input_digest,
        "canonicalInput": canonical_json(&payload),
        "node": {
            "type": node_ctx.node_type,
            "alias": node_ctx.node_alias,
            "pipelineId": node_ctx.pipeline_id,
        }
    }))
}
