//! Reference Rust ECS Fargate node — `echo-ecs-rs`.
//!
//! Proves the ECS adapter path: the container ENTRYPOINT is the middleware's ECS
//! adapter driver, which loads the dispatch event, pumps the task-token
//! heartbeat, runs this handler, and redeems the token via SendTaskSuccess /
//! SendTaskFailure. The handler itself is trivial (echo) — the point is the
//! transport contract, which is identical for any real Rust Fargate node.

use medialake_node_middleware::ecs_entrypoint::driver;
use medialake_node_middleware::{sha256_digest, NodeError};
use serde_json::{json, Value};

#[tokio::main]
async fn main() {
    // The adapter owns the whole lifecycle and returns the process exit code.
    let code = driver::run(handle).await;
    std::process::exit(code);
}

/// The node's work. Receives the reconstructed node context; returns a success
/// value (SendTaskSuccess output) or a taxonomy NodeError (SendTaskFailure).
async fn handle(context: Value) -> Result<Value, NodeError> {
    // A real node would resolve its subject/inputs from the context and do
    // heavy, long-running work here (the whole reason for the Fargate tier).
    if !context.is_object() && !context.is_null() {
        return Err(NodeError::Contract(
            "echo-ecs-rs expects an object context".to_string(),
        ));
    }
    Ok(json!({
        "status": "succeeded",
        "payload_uri": Value::Null,
        "correlation_id": context.get("correlation_id").cloned().unwrap_or(Value::Null),
        "echo": context.clone(),
        "contextDigest": sha256_digest(&context),
    }))
}
