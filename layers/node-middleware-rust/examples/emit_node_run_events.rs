//! Emits sample NodeRunStarted + NodeRunCompleted envelopes (one JSON object
//! per line) so the cross-language schema-conformance check can validate the
//! Rust builders against contracts/events/node-run-*.schema.json.
//!
//! Run: `cargo run --example emit_node_run_events`

use medialake_node_middleware::errors::NodeError;
use medialake_node_middleware::events::{error_block_from, NodeRunCompleted, NodeRunStarted, PipelineIdentity};

fn main() {
    let started = NodeRunStarted {
        tenant_id: "tenant-9f2c1a44-7b1e-4d8a-9c3f-1a2b3c4d5e6f".into(),
        node_run_id: "nr-01J8ZK3XWQH5T2M9V6B7N4C8D1".into(),
        node_instance_id: "ni-echo-rs-01".into(),
        pipeline_run_id: "pr-01J8ZK3XV0AB2CD3EF4GH5JK6L".into(),
        node_id: "echo-rs".into(),
        node_version: "1.0.0".into(),
        pipeline: PipelineIdentity::versioned(
            "pl-7d4e2f10-93ab-4c5d-8e6f-0a1b2c3d4e5f",
            "sha256:4b7a9c1d2e3f405162738495a6b7c8d9e0f1a2b3c4d5e6f708192a3b4c5d6e7f",
            12,
        ),
        started_at: "2026-09-01T10:15:00.000Z".into(),
        correlation_id: Some("corr-2f9e8d7c-6b5a-4321-9876-fedcba098765".into()),
        step_name: Some("echo".into()),
        attempt: Some(0),
        retry_count: Some(0),
        log_group: Some("/aws/lambda/example-dev-pipe-echo-rs".into()),
        log_stream: Some("2026/09/01/[$LATEST]abc123".into()),
        lambda_request_id: Some("4b1e9d7c-2a3f-4c5d-8e6f-0a1b2c3d4e5f".into()),
        execution_mode: Some("production".into()),
    };
    let completed = NodeRunCompleted {
        tenant_id: "tenant-9f2c1a44-7b1e-4d8a-9c3f-1a2b3c4d5e6f".into(),
        node_run_id: "nr-01J8ZK3XWQH5T2M9V6B7N4C8D1".into(),
        node_instance_id: "ni-echo-rs-01".into(),
        pipeline_run_id: "pr-01J8ZK3XV0AB2CD3EF4GH5JK6L".into(),
        node_id: "echo-rs".into(),
        node_version: "1.0.0".into(),
        pipeline: PipelineIdentity::versioned(
            "pl-7d4e2f10-93ab-4c5d-8e6f-0a1b2c3d4e5f",
            "sha256:4b7a9c1d2e3f405162738495a6b7c8d9e0f1a2b3c4d5e6f708192a3b4c5d6e7f",
            12,
        ),
        status: "succeeded".into(),
        completed_at: "2026-09-01T10:15:01.000Z".into(),
        started_at: Some("2026-09-01T10:15:00.000Z".into()),
        correlation_id: Some("corr-2f9e8d7c-6b5a-4321-9876-fedcba098765".into()),
        error: None,
        duration_ms: Some(1000),
        step_name: Some("echo".into()),
        log_group: Some("/aws/lambda/example-dev-pipe-echo-rs".into()),
        log_stream: Some("2026/09/01/[$LATEST]abc123".into()),
        lambda_request_id: Some("4b1e9d7c-2a3f-4c5d-8e6f-0a1b2c3d4e5f".into()),
        model_invocations: vec![],
    };
    let failed = NodeRunCompleted {
        status: "failed".into(),
        error: Some(error_block_from(&NodeError::Contract(
            "echo-rs expects a JSON object input".into(),
        ))),
        ..completed.clone()
    };

    println!("{}", started.to_envelope());
    println!("{}", completed.to_envelope());
    println!("{}", failed.to_envelope());
}
