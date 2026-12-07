//! Reference Rust node using the FULL middleware decorator — `echo-full-rs`.
//!
//! The Lambda entrypoint hands the raw SFN event to `decorator::run_node`,
//! which reads `input.json`, emits `NodeRunStarted`, calls this handler with
//! `(ctx, input)`, writes `output.json` + `metadata.json`, emits
//! `NodeRunCompleted`, and returns `{payload_uri, status, correlation_id}` to
//! Step Functions. The node author writes only `handle`.

use lambda_runtime::{run, service_fn, tracing, Diagnostic, LambdaEvent};
use medialake_node_middleware::context::{NodeContext, NodeInput, NodeOutput};
use medialake_node_middleware::decorator::{run_node, RunConfig};
use medialake_node_middleware::{sha256_digest, NodeError};
use serde_json::{json, Value};

#[tokio::main]
async fn main() -> Result<(), lambda_runtime::Error> {
    tracing::init_default_subscriber();
    run(service_fn(entry)).await
}

async fn entry(event: LambdaEvent<Value>) -> Result<Value, Diagnostic> {
    let (payload, _ctx) = event.into_parts();
    run_node(payload, RunConfig::from_env(), handle).await
}

/// The node's business logic: echo the input data + a canonical digest.
async fn handle(ctx: NodeContext, input: NodeInput) -> Result<NodeOutput, NodeError> {
    // A trivial contract check to exercise the taxonomy/error.json path.
    if input.data.is_string() {
        return Err(NodeError::Contract(
            "echo-full-rs expects object input data".to_string(),
        ));
    }
    let data = json!({
        "echo": input.data,
        "inputDigest": sha256_digest(&input.data),
        "node": { "type": ctx.node_type, "alias": ctx.node_alias },
    });
    Ok(NodeOutput {
        data,
        handle: "success".to_string(),
        metadata: Value::Null,
    })
}
