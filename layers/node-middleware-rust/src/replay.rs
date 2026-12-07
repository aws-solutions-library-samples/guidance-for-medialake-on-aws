//! Replay digest identity set — Rust port of `canonical_json`'s digest helpers.
//!
//! Mirrors the Python `resolved_step_config_digest`, `declared_input_set_digest`,
//! `step_digest`, and `step_replay_key`. All digests are `sha256:<hex>` over the
//! canonical JSON encoding, so they are byte-identical across runtimes.

use serde_json::{json, Map, Value};

use crate::canonical_json::sha256_digest;

/// Ephemeral fields dropped before hashing — camelCase + snake_case.
pub const EPHEMERAL_FIELDS: &[&str] = &[
    "requestId",
    "request_id",
    "traceId",
    "trace_id",
    "debugRunId",
    "debug_run_id",
    "retryCount",
    "retry_count",
    "retry_attempt",
    "retryAttempt",
    "lambdaRequestId",
    "lambda_request_id",
    "xrayTraceId",
    "xray_trace_id",
    "correlationId",
    "correlation_id",
    "executionId",
    "execution_id",
    "executionPrefix",
    "execution_prefix",
    "pathPrefix",
    "path_prefix",
];

fn is_ephemeral(key: &str) -> bool {
    EPHEMERAL_FIELDS.contains(&key)
}

/// Recursively drop ephemeral fields from objects before hashing.
pub fn drop_ephemeral(value: &Value) -> Value {
    match value {
        Value::Object(map) => {
            let mut out = Map::new();
            for (k, v) in map {
                if !is_ephemeral(k) {
                    out.insert(k.clone(), drop_ephemeral(v));
                }
            }
            Value::Object(out)
        }
        Value::Array(arr) => Value::Array(arr.iter().map(drop_ephemeral).collect()),
        other => other.clone(),
    }
}

/// digest of the fully-resolved step config, ephemeral fields dropped.
pub fn resolved_step_config_digest(resolved_config: &Value) -> String {
    sha256_digest(&drop_ephemeral(resolved_config))
}

/// Normalize an S3/essence artifact input (decision A).
pub fn normalize_s3_input(role: &str, s3_uri: &str, algorithm: &str, value: &str, content_type: &str) -> Value {
    json!({
        "role": role,
        "s3Uri": s3_uri,
        "checksum": {"algorithm": algorithm, "value": value},
        "contentType": content_type,
    })
}

/// Normalize an inline control-flow input (`text`/`json`/`any` handles).
pub fn normalize_inline_input(role: &str, value: &Value) -> Value {
    json!({"role": role, "kind": "inline", "valueDigest": sha256_digest(value)})
}

/// digest over the declared input set, sorted by role (decision A).
pub fn declared_input_set_digest(normalized_inputs: &[Value]) -> String {
    let mut ordered: Vec<Value> = normalized_inputs.to_vec();
    ordered.sort_by(|a, b| {
        let ra = a.get("role").and_then(Value::as_str).unwrap_or("");
        let rb = b.get("role").and_then(Value::as_str).unwrap_or("");
        ra.encode_utf16()
            .collect::<Vec<u16>>()
            .cmp(&rb.encode_utf16().collect::<Vec<u16>>())
    });
    sha256_digest(&Value::Array(ordered))
}

/// the authoritative step identity digest (includes the code digest).
#[allow(clippy::too_many_arguments)]
pub fn step_digest(
    step_name: &str,
    node_id: &str,
    node_version: &str,
    runtime: &str,
    handler_identity: &str,
    code_package_digest: &str,
    replay_schema_version: &str,
    output_contract_version: &str,
) -> String {
    sha256_digest(&json!({
        "stepName": step_name,
        "nodeId": node_id,
        "nodeVersion": node_version,
        "runtime": runtime,
        "handlerIdentity": handler_identity,
        "codePackageDigest": code_package_digest,
        "replaySchemaVersion": replay_schema_version,
        "outputContractVersion": output_contract_version,
    }))
}

/// the composite, asset-centric step replay key (decision 1).
#[allow(clippy::too_many_arguments)]
pub fn step_replay_key(
    tenant_id: &str,
    environment_id: &str,
    asset_id: &str,
    asset_checksum: &str,
    pipeline_digest: &str,
    step_name: &str,
    step_digest: &str,
    resolved_step_config_digest: &str,
    declared_input_set_digest: &str,
    allow_reuse: bool,
) -> String {
    sha256_digest(&json!({
        "tenantId": tenant_id,
        "environmentId": environment_id,
        "assetId": asset_id,
        "assetChecksum": asset_checksum,
        "pipelineDigest": pipeline_digest,
        "stepName": step_name,
        "stepDigest": step_digest,
        "resolvedStepConfigDigest": resolved_step_config_digest,
        "declaredInputSetDigest": declared_input_set_digest,
        "allowReuse": allow_reuse,
    }))
}
