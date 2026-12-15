//! MediaLake node middleware — Rust port.
//!
//! The node contract for Rust pipeline nodes. This crate provides the load-bearing,
//! cross-runtime-critical pieces:
//!
//! * [`canonical_json`] — byte-exact canonical JSON + `sha256:<hex>` digests,
//!   gated by the shared parity vectors in
//!   `contracts/replay/canonical-json-vectors.json`.
//! * [`replay`] — the replay digest identity set (step/config/input digests and
//!   the composite step replay key).
//! * [`errors`] — the six-class error taxonomy wire contract.
//! * [`context`] — the node execution context + input/output types.
//! * [`ecs_entrypoint`] — the ECS Fargate container adapter (task-token
//!   heartbeat + redemption). Pure contract helpers are always compiled; the
//!   async AWS-SDK driver is behind the `ecs` feature.
//!
//! Subsequent phases extend this with richer S3 helpers and lineage/metering
//! event emission.

pub mod canonical_json;
pub mod context;
#[cfg(feature = "runtime")]
pub mod decorator;
pub mod ecs_entrypoint;
pub mod errors;
pub mod events;
pub mod lineage;
pub mod replay;
pub mod s3_keys;

pub use canonical_json::{canonical_json, sha256_digest};
pub use context::{NodeContext, NodeInput, NodeOutput};
pub use errors::{NodeError, CONTRACT_ERROR_CLASSES};
pub use events::{
    ModelInvocation, NodeRunCompleted, NodeRunStarted, PipelineIdentity, LINEAGE_EVENT_SOURCE,
};
pub use replay::{
    declared_input_set_digest, drop_ephemeral, normalize_inline_input, normalize_s3_input,
    resolved_step_config_digest, step_digest, step_replay_key, EPHEMERAL_FIELDS,
};
