//! NodeRun event conformance gate (Rust side).
//!
//! Validates the Rust event builders against the shipped
//! `contracts/events/node-run-*.schema.json`: `source`/`detail-type` consts,
//! every `required` field present in `detail`, the pipeline-identity
//! one-of-version/draft invariant, and the `nodeError` required shape
//! (`code`/`message`/`retryable`) on failed completions.
//!
//! This is the durable in-crate twin of the cross-language jsonschema check —
//! it caught the missing `retryable` field before deploy.

use std::path::PathBuf;

use medialake_node_middleware::errors::NodeError;
use medialake_node_middleware::events::{
    error_block_from, NodeRunCompleted, NodeRunStarted, PipelineIdentity,
};
use serde_json::Value;

fn schema(name: &str) -> Value {
    let mut p = PathBuf::from(env!("CARGO_MANIFEST_DIR"));
    p.pop();
    p.pop();
    p.push("contracts");
    p.push("events");
    p.push(name);
    let raw = std::fs::read_to_string(&p).unwrap_or_else(|e| panic!("read {}: {e}", p.display()));
    serde_json::from_str(&raw).expect("schema json")
}

fn required_detail_fields(sch: &Value) -> Vec<String> {
    sch["properties"]["detail"]["required"]
        .as_array()
        .expect("detail.required")
        .iter()
        .map(|v| v.as_str().unwrap().to_string())
        .collect()
}

fn assert_const(sch: &Value, key: &str, envelope: &Value) {
    let expected = &sch["properties"][key]["const"];
    assert_eq!(&envelope[key], expected, "{key} const mismatch");
}

fn sample_started() -> NodeRunStarted {
    NodeRunStarted {
        tenant_id: "t1".into(),
        node_run_id: "nr-1".into(),
        node_instance_id: "ni-1".into(),
        pipeline_run_id: "pr-1".into(),
        node_id: "echo-rs".into(),
        node_version: "1.0.0".into(),
        pipeline: PipelineIdentity::versioned("pl-1", "sha256:abc", 12),
        started_at: "2026-09-01T00:00:00.000Z".into(),
        correlation_id: Some("corr-1".into()),
        step_name: Some("echo".into()),
        attempt: Some(0),
        retry_count: Some(0),
        log_group: Some("/aws/lambda/x".into()),
        log_stream: Some("s".into()),
        lambda_request_id: Some("req-1".into()),
        execution_mode: Some("production".into()),
    }
}

fn sample_completed(status: &str, error: Option<Value>) -> NodeRunCompleted {
    NodeRunCompleted {
        tenant_id: "t1".into(),
        node_run_id: "nr-1".into(),
        node_instance_id: "ni-1".into(),
        pipeline_run_id: "pr-1".into(),
        node_id: "echo-rs".into(),
        node_version: "1.0.0".into(),
        pipeline: PipelineIdentity::versioned("pl-1", "sha256:abc", 12),
        status: status.into(),
        completed_at: "2026-09-01T00:00:01.000Z".into(),
        started_at: Some("2026-09-01T00:00:00.000Z".into()),
        correlation_id: Some("corr-1".into()),
        error,
        duration_ms: Some(1000),
        step_name: Some("echo".into()),
        log_group: Some("/aws/lambda/x".into()),
        log_stream: Some("s".into()),
        lambda_request_id: Some("req-1".into()),
        model_invocations: vec![],
    }
}

#[test]
fn started_envelope_satisfies_schema_requireds_and_consts() {
    let sch = schema("node-run-started.schema.json");
    let env = sample_started().to_envelope();
    assert_const(&sch, "source", &env);
    assert_const(&sch, "detail-type", &env);
    for f in required_detail_fields(&sch) {
        assert!(
            env["detail"].get(&f).is_some(),
            "NodeRunStarted missing required detail field: {f}"
        );
    }
    // Exactly one of pipelineVersion / draftId.
    let p = &env["detail"]["pipeline"];
    assert!(p.get("pipelineVersion").is_some() ^ p.get("draftId").is_some());
}

#[test]
fn completed_succeeded_satisfies_schema_requireds() {
    let sch = schema("node-run-completed.schema.json");
    let env = sample_completed("succeeded", None).to_envelope();
    assert_const(&sch, "source", &env);
    assert_const(&sch, "detail-type", &env);
    for f in required_detail_fields(&sch) {
        assert!(
            env["detail"].get(&f).is_some(),
            "NodeRunCompleted missing required detail field: {f}"
        );
    }
}

#[test]
fn completed_failed_error_block_has_required_node_error_shape() {
    // common.defs nodeError requires code + message + retryable.
    let err = NodeError::Contract("bad".into());
    let env = sample_completed("failed", Some(error_block_from(&err))).to_envelope();
    let e = &env["detail"]["error"];
    assert_eq!(e["code"], "NodeContractError");
    assert!(e.get("message").is_some());
    assert_eq!(e["retryable"], false, "retryable must reflect the taxonomy");

    // A retryable class must serialise retryable=true.
    let env2 = sample_completed(
        "failed",
        Some(error_block_from(&NodeError::Transient("boom".into()))),
    )
    .to_envelope();
    assert_eq!(env2["detail"]["error"]["retryable"], true);
}
