//! Contract error classes + classifier.
//!
//! The error taxonomy is a wire contract (`contracts/errors/error-classes.json`):
//! six named classes with retryability. The class NAME is what Step Functions
//! matches in `Retry`/`Catch` `ErrorEquals` — the Lambda runtime serialises an
//! unhandled error's type name as `errorType`, and the ASL generator emits
//! per-class retry policy keyed off the same names. A Rust node therefore must
//! surface these exact names as its `errorType` so the SFN retry contract holds.
//!
//! Mirrors `medialake_node_core.errors` (Python) and the TS twin.

use std::fmt;

/// The six contract error classes plus the unclassified catch-all.
///
/// The `error_type()` string is the wire name Step Functions matches; it MUST
/// stay identical to the Python class names.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum NodeError {
    /// Rate-limited/throttled downstream — retry with long backoff.
    Throttled(String),
    /// Temporary infra/dependency failure — retry with standard params.
    Transient(String),
    /// Deterministic business/input failure — never retried.
    Permanent(String),
    /// Execution deadline exceeded — retryable.
    Timeout(String),
    /// Input/output contract violation — deterministic, never retried.
    Contract(String),
    /// Credential/secret resolution or authorization failure — never retried.
    Credential(String),
    /// Unclassified catch-all — retryable, capped at the platform default (3).
    Execution(String),
}

impl NodeError {
    /// The wire `errorType` name Step Functions matches in ErrorEquals.
    pub fn error_type(&self) -> &'static str {
        match self {
            NodeError::Throttled(_) => "NodeThrottledError",
            NodeError::Transient(_) => "NodeTransientError",
            NodeError::Permanent(_) => "NodePermanentError",
            NodeError::Timeout(_) => "NodeTimeoutError",
            NodeError::Contract(_) => "NodeContractError",
            NodeError::Credential(_) => "NodeCredentialError",
            NodeError::Execution(_) => "NodeExecutionError",
        }
    }

    /// Whether the ASL retry contract treats this class as retryable.
    pub fn retryable(&self) -> bool {
        matches!(
            self,
            NodeError::Throttled(_) | NodeError::Transient(_) | NodeError::Timeout(_) | NodeError::Execution(_)
        )
    }

    /// Whether this class is one of the six named contract classes (vs the
    /// honest unclassified catch-all).
    pub fn classified(&self) -> bool {
        !matches!(self, NodeError::Execution(_))
    }

    /// The human-readable message.
    pub fn message(&self) -> &str {
        match self {
            NodeError::Throttled(m)
            | NodeError::Transient(m)
            | NodeError::Permanent(m)
            | NodeError::Timeout(m)
            | NodeError::Contract(m)
            | NodeError::Credential(m)
            | NodeError::Execution(m) => m,
        }
    }
}

impl fmt::Display for NodeError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(f, "{}: {}", self.error_type(), self.message())
    }
}

impl std::error::Error for NodeError {}

/// The contract class names, in contract order.
pub const CONTRACT_ERROR_CLASSES: &[&str] = &[
    "NodeThrottledError",
    "NodeTransientError",
    "NodePermanentError",
    "NodeTimeoutError",
    "NodeContractError",
    "NodeCredentialError",
];

// ---------------------------------------------------------------------------
// Lambda-tier: surface the taxonomy name as the Lambda `errorType`.
// ---------------------------------------------------------------------------
#[cfg(any(feature = "lambda", feature = "runtime"))]
impl From<NodeError> for lambda_runtime::Diagnostic {
    /// Convert a NodeError into a Lambda `Diagnostic` whose `error_type` is the
    /// taxonomy class name. This is what Step Functions `Retry`/`Catch`
    /// `ErrorEquals` blocks match — a Rust node handler returning `NodeError`
    /// (via `?` into `lambda_runtime::Error`) surfaces the correct wire name,
    /// unlike a bare `Box<dyn Error>` which serialises the Rust type name.
    fn from(err: NodeError) -> Self {
        lambda_runtime::Diagnostic {
            error_type: err.error_type().to_string(),
            error_message: err.message().to_string(),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn error_type_names_match_contract() {
        assert_eq!(NodeError::Throttled("x".into()).error_type(), "NodeThrottledError");
        assert_eq!(NodeError::Permanent("x".into()).error_type(), "NodePermanentError");
        assert_eq!(NodeError::Execution("x".into()).error_type(), "NodeExecutionError");
    }

    #[test]
    fn retryability_matches_contract() {
        assert!(NodeError::Throttled("x".into()).retryable());
        assert!(NodeError::Transient("x".into()).retryable());
        assert!(NodeError::Timeout("x".into()).retryable());
        assert!(NodeError::Execution("x".into()).retryable());
        assert!(!NodeError::Permanent("x".into()).retryable());
        assert!(!NodeError::Contract("x".into()).retryable());
        assert!(!NodeError::Credential("x".into()).retryable());
    }

    #[test]
    fn execution_is_unclassified() {
        assert!(!NodeError::Execution("x".into()).classified());
        assert!(NodeError::Transient("x".into()).classified());
    }
}
