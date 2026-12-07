//! Node execution contract types (Rust port of `context.py`).
//!
//! `NodeContext` is injected into every handler: identity (pipeline / execution
//! / tenant / node / instance / version), correlation, resolved configuration,
//! and the S3 data-plane coordinates (`data_bucket` + `execution_prefix`) so
//! handlers never build S3 keys by hand. `NodeInput`/`NodeOutput` are the
//! handler's read/return payloads.

use std::sync::{Arc, Mutex};

use serde::{Deserialize, Serialize};
use serde_json::Value;

use crate::events::ModelInvocation;

/// The run's prompt/model attribution log.
///
/// Shared, not copied, across `NodeContext` clones: the decorator hands the
/// handler a clone and reads the log back when it builds `NodeRunCompleted`, so
/// a record made inside the handler must be visible to the decorator.
#[derive(Debug, Clone, Default)]
pub struct ModelInvocationLog(Arc<Mutex<Vec<ModelInvocation>>>);

impl ModelInvocationLog {
    pub fn push(&self, record: ModelInvocation) {
        if let Ok(mut log) = self.0.lock() {
            log.push(record);
        }
    }

    pub fn snapshot(&self) -> Vec<ModelInvocation> {
        self.0.lock().map(|log| log.clone()).unwrap_or_default()
    }
}

/// Identity + configuration injected into every node handler invocation.
#[derive(Debug, Clone, Default, Serialize, Deserialize)]
pub struct NodeContext {
    pub pipeline_id: String,
    pub execution_id: String,
    pub tenant_id: String,
    pub node_type: String,
    pub node_alias: String,
    pub instance_id: String,
    pub node_version: String,
    /// Correlation id threaded through lineage/metering events.
    #[serde(default)]
    pub correlation_id: String,
    /// Managed data-plane bucket for this run's artifacts.
    #[serde(default)]
    pub data_bucket: String,
    /// Execution-scoped key prefix under which output.json / metadata.json /
    /// artifacts/* are written.
    #[serde(default)]
    pub execution_prefix: String,
    /// The node's resolved configuration (after variable resolution).
    #[serde(default)]
    pub configuration: Value,
    /// Prompt/model attribution recorded by the handler; reported on
    /// `NodeRunCompleted.model_invocations`. Never (de)serialised with the
    /// context block.
    #[serde(skip)]
    pub model_invocations: ModelInvocationLog,
}

impl NodeContext {
    /// Record one contribution for this run's provenance — the Rust peer of Python
    /// `ctx.record_model_invocation` / JS `ctx.recordModelInvocation`. A record
    /// naming no invocation or no model is dropped.
    pub fn record_model_invocation(&self, record: ModelInvocation) {
        if record.is_attributable() {
            self.model_invocations.push(record);
        }
    }

    /// Record a contribution straight from a Models service result (its `generation`
    /// snapshot). `role` defaults to the node type. Returns the stored contribution.
    pub fn record_model_invocation_from_result(
        &self,
        result: &Value,
        role: Option<&str>,
        prompt_id: Option<&str>,
        prompt_alias: Option<&str>,
    ) -> Option<ModelInvocation> {
        let role = role
            .filter(|r| !r.is_empty())
            .map(str::to_string)
            .unwrap_or_else(|| {
                if self.node_type.is_empty() {
                    "generation".into()
                } else {
                    self.node_type.clone()
                }
            });
        let record = ModelInvocation::from_result(result, &role, prompt_id, prompt_alias)?;
        self.model_invocations.push(record.clone());
        Some(record)
    }

    /// Build the four identity env vars the provisioner injects, so a Rust
    /// handler can reconstruct context from the environment when needed.
    pub fn from_identity_env() -> Self {
        let get = |k: &str| std::env::var(k).unwrap_or_default();
        NodeContext {
            pipeline_id: get("PIPELINE_ID"),
            instance_id: get("NODE_INSTANCE_ID"),
            node_type: get("NODE_TYPE"),
            node_alias: get("NODE_ALIAS"),
            ..Default::default()
        }
    }
}

/// The deserialised payload a handler receives (from `input.json`).
#[derive(Debug, Clone, Default, Serialize, Deserialize)]
pub struct NodeInput {
    #[serde(default)]
    pub data: Value,
    #[serde(default)]
    pub source_instance_id: String,
    #[serde(default)]
    pub source_handle: String,
    #[serde(default)]
    pub artifacts: Value,
    /// Prompt/model lineage the upstream envelope carried (`generation`); see
    /// `crate::lineage`. Propagated to this node's output by the middleware.
    #[serde(default)]
    pub generation: Vec<Value>,
    #[serde(default)]
    pub generation_truncated: bool,
}

/// The structured return value for a handler; the middleware writes it to
/// `output.json` / `metadata.json` / `artifacts/*`.
#[derive(Debug, Clone, Default, Serialize, Deserialize)]
pub struct NodeOutput {
    #[serde(default)]
    pub data: Value,
    /// Output handle name (which downstream edge this result flows to).
    #[serde(default)]
    pub handle: String,
    #[serde(default)]
    pub metadata: Value,
}

impl NodeOutput {
    /// A success output on the default handle carrying `data`.
    pub fn success(data: Value) -> Self {
        NodeOutput {
            data,
            handle: "success".to_string(),
            metadata: Value::Null,
        }
    }

    /// The status recorded in metadata.json — the routing handle, or
    /// `"succeeded"` when unset.
    pub fn handle_or_status(&self) -> String {
        if self.handle.is_empty() {
            "succeeded".to_string()
        } else {
            self.handle.clone()
        }
    }
}
