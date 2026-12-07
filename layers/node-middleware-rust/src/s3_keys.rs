//! Canonical per-node S3 key builders (pure — no AWS).
//!
//! Mirrors `medialake_node_core.s3_helpers` path layout so a Rust node writes
//! the exact same keys a Python node does:
//!
//! * input:    `{execution_prefix}nodes/{instance_id}/input.json`
//! * output:   `{execution_prefix}nodes/{instance_id}/output.json`
//! * metadata: `{execution_prefix}nodes/{instance_id}/metadata.json`
//! * error:    `{execution_prefix}nodes/{instance_id}/error.json`
//!
//! The explicit `execution_prefix` from the SFN context wins; the derived
//! `executions/{tenant}/{pipeline}/{execution}/` form is the fallback.

/// The execution-scoped key prefix (no leading slash, single trailing `/`).
pub fn execution_prefix(
    explicit: Option<&str>,
    tenant_id: &str,
    pipeline_id: &str,
    execution_id: &str,
) -> String {
    if let Some(p) = explicit.filter(|s| !s.is_empty()) {
        format!("{}/", p.trim_end_matches('/'))
    } else {
        format!("executions/{tenant_id}/{pipeline_id}/{execution_id}/")
    }
}

fn node_key(prefix: &str, instance_id: &str, file: &str) -> String {
    format!("{prefix}nodes/{instance_id}/{file}")
}

pub fn input_key(prefix: &str, instance_id: &str) -> String {
    node_key(prefix, instance_id, "input.json")
}
pub fn output_key(prefix: &str, instance_id: &str) -> String {
    node_key(prefix, instance_id, "output.json")
}
pub fn metadata_key(prefix: &str, instance_id: &str) -> String {
    node_key(prefix, instance_id, "metadata.json")
}
pub fn error_key(prefix: &str, instance_id: &str) -> String {
    node_key(prefix, instance_id, "error.json")
}

/// `s3://{bucket}/{key}` for a built key.
pub fn s3_uri(bucket: &str, key: &str) -> String {
    format!("s3://{bucket}/{key}")
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn explicit_prefix_wins_and_normalizes() {
        let p = execution_prefix(Some("exec/abc"), "t", "pl", "ex");
        assert_eq!(p, "exec/abc/");
        assert_eq!(output_key(&p, "ni-1"), "exec/abc/nodes/ni-1/output.json");
    }

    #[test]
    fn derived_prefix_fallback() {
        let p = execution_prefix(None, "t1", "pl1", "ex1");
        assert_eq!(p, "executions/t1/pl1/ex1/");
        assert_eq!(input_key(&p, "ni-1"), "executions/t1/pl1/ex1/nodes/ni-1/input.json");
        assert_eq!(
            metadata_key(&p, "ni-1"),
            "executions/t1/pl1/ex1/nodes/ni-1/metadata.json"
        );
        assert_eq!(error_key(&p, "ni-1"), "executions/t1/pl1/ex1/nodes/ni-1/error.json");
    }
}
