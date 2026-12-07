//! NodeRun lineage events (EventBridge) — Rust port of the Python `events`.
//!
//! Produces the `{detail-type, source, detail}` envelopes for
//! `NodeRunStarted` / `NodeRunCompleted`, matching
//! `contracts/events/node-run-*.schema.json` byte-shape. `source` is the
//! const `media-lake.pipelines`. Pipeline identity carries exactly one of
//! `pipelineVersion` / `draftId` (join invariant).
//!
//! The pure builders here are validated against the shipped JSON schema in
//! CI; the actual `PutEvents` call lives in the `ecs`/lambda drivers (feature
//! `ecs`) so this module compiles with no AWS dependency.

use serde_json::{json, Map, Value};

/// EventBridge `source` for the NodeRun lineage family (schema `const`).
pub const LINEAGE_EVENT_SOURCE: &str = "media-lake.pipelines";

/// Pipeline identity `{pipelineId, manifestDigest, pipelineVersion?|draftId?}`.
///
/// Exactly one of `pipeline_version` / `draft_id` is set. Use
/// [`PipelineIdentity::versioned`] / [`PipelineIdentity::draft`] so the
/// invariant holds by construction.
#[derive(Debug, Clone)]
pub struct PipelineIdentity {
    pub pipeline_id: String,
    pub manifest_digest: String,
    pub pipeline_version: Option<Value>,
    pub draft_id: Option<String>,
}

impl PipelineIdentity {
    pub fn versioned(pipeline_id: &str, manifest_digest: &str, version: impl Into<Value>) -> Self {
        Self {
            pipeline_id: pipeline_id.to_string(),
            manifest_digest: manifest_digest.to_string(),
            pipeline_version: Some(version.into()),
            draft_id: None,
        }
    }

    pub fn draft(pipeline_id: &str, manifest_digest: &str, draft_id: &str) -> Self {
        Self {
            pipeline_id: pipeline_id.to_string(),
            manifest_digest: manifest_digest.to_string(),
            pipeline_version: None,
            draft_id: Some(draft_id.to_string()),
        }
    }

    pub fn to_value(&self) -> Value {
        let mut m = Map::new();
        m.insert("pipelineId".into(), json!(self.pipeline_id));
        m.insert("manifestDigest".into(), json!(self.manifest_digest));
        if let Some(v) = &self.pipeline_version {
            m.insert("pipelineVersion".into(), v.clone());
        }
        if let Some(d) = &self.draft_id {
            m.insert("draftId".into(), json!(d));
        }
        Value::Object(m)
    }
}

fn put_opt(detail: &mut Map<String, Value>, key: &str, value: Option<Value>) {
    if let Some(v) = value {
        if !v.is_null() {
            detail.insert(key.to_string(), v);
        }
    }
}

/// `NodeRunStarted` — emitted when a middleware-wrapped invocation begins.
#[derive(Debug, Clone)]
pub struct NodeRunStarted {
    pub tenant_id: String,
    pub node_run_id: String,
    pub node_instance_id: String,
    pub pipeline_run_id: String,
    pub node_id: String,
    pub node_version: String,
    pub pipeline: PipelineIdentity,
    pub started_at: String,
    pub correlation_id: Option<String>,
    pub step_name: Option<String>,
    pub attempt: Option<i64>,
    pub retry_count: Option<i64>,
    pub log_group: Option<String>,
    pub log_stream: Option<String>,
    pub lambda_request_id: Option<String>,
    pub execution_mode: Option<String>,
}

impl NodeRunStarted {
    pub fn to_detail(&self) -> Value {
        let mut d = Map::new();
        d.insert("tenant_id".into(), json!(self.tenant_id));
        d.insert("node_run_id".into(), json!(self.node_run_id));
        d.insert("node_instance_id".into(), json!(self.node_instance_id));
        d.insert("pipeline_run_id".into(), json!(self.pipeline_run_id));
        d.insert("node_id".into(), json!(self.node_id));
        d.insert("node_version".into(), json!(self.node_version));
        d.insert("pipeline".into(), self.pipeline.to_value());
        d.insert("started_at".into(), json!(self.started_at));
        if let Some(c) = &self.correlation_id {
            d.insert("correlation_id".into(), json!(c));
        }
        put_opt(&mut d, "step_name", self.step_name.clone().map(Value::from));
        put_opt(
            &mut d,
            "execution_mode",
            self.execution_mode.clone().map(Value::from),
        );
        put_opt(&mut d, "attempt", self.attempt.map(Value::from));
        put_opt(&mut d, "retry_count", self.retry_count.map(Value::from));
        put_opt(&mut d, "log_group", self.log_group.clone().map(Value::from));
        put_opt(
            &mut d,
            "log_stream",
            self.log_stream.clone().map(Value::from),
        );
        put_opt(
            &mut d,
            "lambda_request_id",
            self.lambda_request_id.clone().map(Value::from),
        );
        Value::Object(d)
    }

    pub fn to_envelope(&self) -> Value {
        json!({
            "detail-type": "NodeRunStarted",
            "source": LINEAGE_EVENT_SOURCE,
            "detail": self.to_detail(),
        })
    }
}

/// One generation contribution — the Rust peer of the Python/JS/Java middleware's
/// `model_invocations` entries (provenance contract `generationContribution`):
/// the Models service's snapshot of what was called plus the node's role for it.
/// Built with [`ModelInvocation::from_result`] off a Models response; a record
/// naming no invocation or no model identifies nothing and is dropped.
#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct ModelInvocation(pub Map<String, Value>);

impl ModelInvocation {
    /// From a contract-shaped contribution value (role defaults to `generation`).
    pub fn from_value(raw: &Value) -> Option<Self> {
        crate::lineage::normalize_contribution(raw).map(|mut c| {
            c.insert("hops".into(), json!(0));
            Self(c)
        })
    }

    /// From a Models service invoke/embed/job result: reads its `generation` snapshot.
    pub fn from_result(
        result: &Value,
        role: &str,
        prompt_id: Option<&str>,
        prompt_alias: Option<&str>,
    ) -> Option<Self> {
        crate::lineage::contribution_from_result(result, role, prompt_id, prompt_alias).map(Self)
    }

    /// A contribution names an invocation and a model.
    pub fn is_attributable(&self) -> bool {
        self.0.contains_key("invocationId") && self.0.contains_key("model")
    }

    pub fn to_value(&self) -> Value {
        Value::Object(self.0.clone())
    }
}

/// `NodeRunCompleted` — emitted when the invocation finishes. `status` is one
/// of `succeeded | failed | reused`; when `failed`, `error` carries a
/// structured node error whose `code` is a contract class name.
#[derive(Debug, Clone)]
pub struct NodeRunCompleted {
    pub tenant_id: String,
    pub node_run_id: String,
    pub node_instance_id: String,
    pub pipeline_run_id: String,
    pub node_id: String,
    pub node_version: String,
    pub pipeline: PipelineIdentity,
    pub status: String,
    pub completed_at: String,
    pub started_at: Option<String>,
    pub correlation_id: Option<String>,
    pub error: Option<Value>,
    pub duration_ms: Option<i64>,
    pub step_name: Option<String>,
    pub log_group: Option<String>,
    pub log_stream: Option<String>,
    pub lambda_request_id: Option<String>,
    /// Prompt/model attribution recorded via `NodeContext::record_model_invocation`.
    /// Omitted from the event when empty, exactly like the Python/JS middleware.
    pub model_invocations: Vec<ModelInvocation>,
}

impl NodeRunCompleted {
    pub fn to_detail(&self) -> Value {
        let mut d = Map::new();
        d.insert("tenant_id".into(), json!(self.tenant_id));
        d.insert("node_run_id".into(), json!(self.node_run_id));
        d.insert("node_instance_id".into(), json!(self.node_instance_id));
        d.insert("pipeline_run_id".into(), json!(self.pipeline_run_id));
        d.insert("node_id".into(), json!(self.node_id));
        d.insert("node_version".into(), json!(self.node_version));
        d.insert("pipeline".into(), self.pipeline.to_value());
        d.insert("status".into(), json!(self.status));
        d.insert("completed_at".into(), json!(self.completed_at));
        if let Some(c) = &self.correlation_id {
            d.insert("correlation_id".into(), json!(c));
        }
        put_opt(
            &mut d,
            "started_at",
            self.started_at.clone().map(Value::from),
        );
        put_opt(&mut d, "error", self.error.clone());
        put_opt(&mut d, "duration_ms", self.duration_ms.map(Value::from));
        put_opt(&mut d, "step_name", self.step_name.clone().map(Value::from));
        put_opt(&mut d, "log_group", self.log_group.clone().map(Value::from));
        put_opt(
            &mut d,
            "log_stream",
            self.log_stream.clone().map(Value::from),
        );
        put_opt(
            &mut d,
            "lambda_request_id",
            self.lambda_request_id.clone().map(Value::from),
        );
        let invocations: Vec<Value> = self
            .model_invocations
            .iter()
            .filter(|i| i.is_attributable())
            .map(ModelInvocation::to_value)
            .collect();
        if !invocations.is_empty() {
            d.insert("model_invocations".into(), Value::Array(invocations));
        }
        Value::Object(d)
    }

    pub fn to_envelope(&self) -> Value {
        json!({
            "detail-type": "NodeRunCompleted",
            "source": LINEAGE_EVENT_SOURCE,
            "detail": self.to_detail(),
        })
    }
}

/// Build a structured node error `detail.error` block for a failed completion,
/// conforming to `common.defs#/$defs/nodeError` (`code`, `message`,
/// `retryable`). `retryable` is derived from the taxonomy so it always agrees
/// with `contracts/errors/error-classes.json` — the schema requires agreement.
pub fn error_block_from(err: &crate::errors::NodeError) -> Value {
    json!({
        "code": err.error_type(),
        "message": err.message(),
        "retryable": err.retryable(),
    })
}

/// Build a structured node error block from explicit parts. `retryable` is
/// required by the contract, so callers must supply it (prefer
/// [`error_block_from`], which derives it from the taxonomy).
pub fn error_block(code: &str, message: &str, retryable: bool) -> Value {
    json!({ "code": code, "message": message, "retryable": retryable })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn started_envelope_has_const_source_and_type() {
        let ev = NodeRunStarted {
            tenant_id: "t1".into(),
            node_run_id: "nr-1".into(),
            node_instance_id: "ni-1".into(),
            pipeline_run_id: "pr-1".into(),
            node_id: "echo-rs".into(),
            node_version: "1.0.0".into(),
            pipeline: PipelineIdentity::versioned("pl-1", "sha256:abc", 3),
            started_at: "2026-09-01T00:00:00.000Z".into(),
            correlation_id: Some("corr-1".into()),
            step_name: Some("echo".into()),
            attempt: Some(0),
            retry_count: Some(0),
            log_group: None,
            log_stream: None,
            lambda_request_id: None,
            execution_mode: Some("production".into()),
        };
        let env = ev.to_envelope();
        assert_eq!(env["source"], "media-lake.pipelines");
        assert_eq!(env["detail-type"], "NodeRunStarted");
        assert_eq!(env["detail"]["pipeline"]["pipelineVersion"], 3);
        // draftId must be absent when versioned.
        assert!(env["detail"]["pipeline"].get("draftId").is_none());
    }

    #[test]
    fn completed_failed_carries_error_block() {
        let ev = NodeRunCompleted {
            tenant_id: "t1".into(),
            node_run_id: "nr-1".into(),
            node_instance_id: "ni-1".into(),
            pipeline_run_id: "pr-1".into(),
            node_id: "echo-rs".into(),
            node_version: "1.0.0".into(),
            pipeline: PipelineIdentity::versioned("pl-1", "sha256:abc", 3),
            status: "failed".into(),
            completed_at: "2026-09-01T00:00:01.000Z".into(),
            started_at: Some("2026-09-01T00:00:00.000Z".into()),
            correlation_id: None,
            error: Some(error_block_from(&crate::errors::NodeError::Contract(
                "bad input".into(),
            ))),
            duration_ms: Some(1000),
            step_name: None,
            log_group: None,
            log_stream: None,
            lambda_request_id: None,
            model_invocations: vec![],
        };
        let env = ev.to_envelope();
        assert_eq!(env["detail"]["status"], "failed");
        assert_eq!(env["detail"]["error"]["code"], "NodeContractError");
        assert_eq!(env["detail"]["error"]["retryable"], false);
        assert!(env["detail"].get("model_invocations").is_none());
    }

    #[test]
    fn completed_carries_attributable_model_invocations_only() {
        let ev = NodeRunCompleted {
            tenant_id: "t1".into(),
            node_run_id: "nr-1".into(),
            node_instance_id: "ni-1".into(),
            pipeline_run_id: "pr-1".into(),
            node_id: "analyze-rs".into(),
            node_version: "1.0.0".into(),
            pipeline: PipelineIdentity::versioned("pl-1", "sha256:abc", 3),
            status: "succeeded".into(),
            completed_at: "2026-09-01T00:00:01.000Z".into(),
            started_at: None,
            correlation_id: None,
            error: None,
            duration_ms: None,
            step_name: None,
            log_group: None,
            log_stream: None,
            lambda_request_id: None,
            model_invocations: vec![
                ModelInvocation::from_value(&json!({
                    "role": "summary",
                    "invocationId": "inv-1",
                    "model": {"id": "pegasus1.5", "coordinate": "twelvelabs/pegasus1.5"},
                    "prompt": {"id": "news-summary", "version": 3},
                }))
                .unwrap(),
                // Prompt-less model call: attributed by model alone.
                ModelInvocation::from_value(&json!({
                    "invocationId": "inv-2",
                    "model": {"id": "transcribe", "coordinate": "aws/transcribe"},
                }))
                .unwrap(),
                // Names nothing: dropped.
                ModelInvocation::default(),
            ],
        };
        let detail = &ev.to_envelope()["detail"];
        let invocations = detail["model_invocations"].as_array().unwrap();
        assert_eq!(invocations.len(), 2);
        assert_eq!(invocations[0]["prompt"]["id"], "news-summary");
        assert_eq!(invocations[0]["prompt"]["version"], 3);
        assert_eq!(invocations[0]["assurance"], "asserted");
        assert_eq!(invocations[0]["invocationId"], "inv-1");
        assert!(invocations[1].get("prompt").is_none());
        assert_eq!(invocations[1]["model"]["coordinate"], "aws/transcribe");
    }
}
