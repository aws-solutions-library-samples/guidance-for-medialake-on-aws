//! ECS Fargate runtime adapter for Rust pipeline nodes (Tier 2).
//!
//! The container-side half of the `ecs_fargate` execution pattern, ported from
//! the Python `node_middleware.ecs_entrypoint`. The language-agnostic contract
//! is documented in `openwiki/concepts/node-middleware.md`.
//!
//! This module is split into:
//! * **pure helpers** (always compiled, unit-tested): exit codes, the
//!   env/dispatch contract parse, taxonomy error-name mapping, token-dead
//!   detection, and Step Functions field limits; and
//! * the **async `run` driver** (behind the `ecs` feature) that wires those
//!   helpers to the AWS SDK — loads the event from S3, starts the heartbeat
//!   loop, invokes the node, and redeems the task token.

use serde_json::Value;

use crate::errors::NodeError;

// ---------------------------------------------------------------------------
// Exit codes (sysexits.h — meaningful in ECS stopped-task views).
// ---------------------------------------------------------------------------
pub const EXIT_OK: i32 = 0;
/// EX_SOFTWARE: node raised; failure delivered to SFN.
pub const EXIT_NODE_FAILED: i32 = 70;
/// EX_UNAVAILABLE: could not deliver any result to SFN.
pub const EXIT_SIGNAL_LOST: i32 = 69;
/// EX_CONFIG: env/dispatch contract broken.
pub const EXIT_BAD_CONTRACT: i32 = 78;

/// Default heartbeat cadence when `NODE_HEARTBEAT_INTERVAL_SECONDS` is unset.
pub const DEFAULT_HEARTBEAT_INTERVAL_SECONDS: u64 = 60;

/// SendTaskFailure field limits (Step Functions API).
pub const SFN_ERROR_MAX_LEN: usize = 256;
pub const SFN_CAUSE_MAX_LEN: usize = 32_768;

/// SFN error codes that mean "the waiting state is gone" — the token can never
/// be redeemed, so the only correct move is to stop burning compute.
pub const TOKEN_DEAD_ERRORS: &[&str] = &["TaskTimedOut", "InvalidToken", "TaskDoesNotExist"];

/// Whether a `SendTaskHeartbeat` error code means the token is permanently dead.
pub fn is_token_dead(error_code: &str) -> bool {
    TOKEN_DEAD_ERRORS.contains(&error_code)
}

/// Broken adapter environment contract (NOT a node contract error).
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct AdapterError(pub String);

impl std::fmt::Display for AdapterError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        write!(f, "adapter contract error: {}", self.0)
    }
}
impl std::error::Error for AdapterError {}

/// The dispatch source, resolved from the environment per the contract.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum DispatchSource {
    /// Inline event JSON (`NODE_EVENT_JSON`) — wins over the URI.
    Inline(String),
    /// `s3://` URI of dispatch.json (`NODE_DISPATCH_URI`).
    S3Uri(String),
}

/// Resolve where the event comes from. `NODE_EVENT_JSON` wins over the URI;
/// a broken contract (neither present) is an `AdapterError` → exit 78.
pub fn resolve_dispatch_source(
    node_event_json: Option<&str>,
    node_dispatch_uri: Option<&str>,
) -> Result<DispatchSource, AdapterError> {
    if let Some(json) = node_event_json.filter(|s| !s.is_empty()) {
        return Ok(DispatchSource::Inline(json.to_string()));
    }
    if let Some(uri) = node_dispatch_uri.filter(|s| !s.is_empty()) {
        return Ok(DispatchSource::S3Uri(uri.to_string()));
    }
    Err(AdapterError(
        "neither NODE_EVENT_JSON nor NODE_DISPATCH_URI is set".to_string(),
    ))
}

/// The reconstructed Lambda-style event.
#[derive(Debug, Clone)]
pub struct DispatchEvent {
    pub context: Value,
    pub task_token: String,
}

/// Parse `dispatch.json` (or `NODE_EVENT_JSON`) into a [`DispatchEvent`].
pub fn parse_event(raw: &str) -> Result<DispatchEvent, AdapterError> {
    let value: Value =
        serde_json::from_str(raw).map_err(|e| AdapterError(format!("dispatch JSON parse: {e}")))?;
    let task_token = value
        .get("taskToken")
        .and_then(Value::as_str)
        .filter(|s| !s.is_empty())
        .ok_or_else(|| AdapterError("dispatch event missing taskToken".to_string()))?
        .to_string();
    let context = value.get("context").cloned().unwrap_or(Value::Null);
    Ok(DispatchEvent { context, task_token })
}

/// Parse an `s3://bucket/key` URI into `(bucket, key)`.
pub fn parse_s3_uri(uri: &str) -> Result<(String, String), AdapterError> {
    let rest = uri
        .strip_prefix("s3://")
        .ok_or_else(|| AdapterError(format!("not an s3:// URI: {uri}")))?;
    let (bucket, key) = rest
        .split_once('/')
        .ok_or_else(|| AdapterError(format!("s3 URI has no key: {uri}")))?;
    if bucket.is_empty() || key.is_empty() {
        return Err(AdapterError(format!("s3 URI missing bucket or key: {uri}")));
    }
    Ok((bucket.to_string(), key.to_string()))
}

/// The Step Functions `error` name + capped `cause` for a node failure.
///
/// The `error` name is the taxonomy wire name the ASL `ErrorEquals` blocks
/// match, so retry semantics equal a Lambda node raising the same class.
pub fn failure_signal(err: &NodeError) -> (String, String) {
    let mut error = err.error_type().to_string();
    error.truncate(SFN_ERROR_MAX_LEN);
    let mut cause = err.message().to_string();
    if cause.len() > SFN_CAUSE_MAX_LEN {
        // Truncate on a char boundary.
        let mut end = SFN_CAUSE_MAX_LEN;
        while !cause.is_char_boundary(end) {
            end -= 1;
        }
        cause.truncate(end);
    }
    (error, cause)
}

/// The heartbeat cadence from the environment (default 60s).
pub fn heartbeat_interval_seconds(env_value: Option<&str>) -> u64 {
    env_value
        .and_then(|s| s.parse::<u64>().ok())
        .filter(|n| *n > 0)
        .unwrap_or(DEFAULT_HEARTBEAT_INTERVAL_SECONDS)
}

/// The exit code for a completed run.
pub fn exit_code_for(delivered: bool, node_failed: bool) -> i32 {
    match (delivered, node_failed) {
        (true, false) => EXIT_OK,
        (true, true) => EXIT_NODE_FAILED,
        (false, _) => EXIT_SIGNAL_LOST,
    }
}

// ---------------------------------------------------------------------------
// Async driver — behind the `ecs` feature (pulls in tokio + AWS SDK).
// ---------------------------------------------------------------------------
#[cfg(feature = "ecs")]
pub mod driver {
    //! The async ECS adapter driver. A node's `main` calls
    //! [`run`] with its handler closure; the driver owns the transport.

    use super::*;
    use std::future::Future;
    use std::sync::Arc;
    use tokio::sync::Notify;

    /// Load the event JSON for the resolved dispatch source.
    pub async fn load_event_raw(
        source: &DispatchSource,
        s3: &aws_sdk_s3::Client,
    ) -> Result<String, AdapterError> {
        match source {
            DispatchSource::Inline(json) => Ok(json.clone()),
            DispatchSource::S3Uri(uri) => {
                let (bucket, key) = parse_s3_uri(uri)?;
                let obj = s3
                    .get_object()
                    .bucket(bucket)
                    .key(key)
                    .send()
                    .await
                    .map_err(|e| AdapterError(format!("get dispatch.json: {e}")))?;
                let bytes = obj
                    .body
                    .collect()
                    .await
                    .map_err(|e| AdapterError(format!("read dispatch.json body: {e}")))?
                    .into_bytes();
                String::from_utf8(bytes.to_vec())
                    .map_err(|e| AdapterError(format!("dispatch.json not utf-8: {e}")))
            }
        }
    }

    /// Run one node execution and redeem the task token.
    ///
    /// `handler` receives the reconstructed node context and returns either a
    /// success `Value` (sent via SendTaskSuccess) or a [`NodeError`] (sent via
    /// SendTaskFailure with the taxonomy name). Returns the process exit code.
    pub async fn run<H, Fut>(handler: H) -> i32
    where
        H: FnOnce(Value) -> Fut,
        Fut: Future<Output = Result<Value, NodeError>>,
    {
        let source = match resolve_dispatch_source(
            std::env::var("NODE_EVENT_JSON").ok().as_deref(),
            std::env::var("NODE_DISPATCH_URI").ok().as_deref(),
        ) {
            Ok(s) => s,
            Err(e) => {
                eprintln!("{e}");
                return EXIT_BAD_CONTRACT;
            }
        };

        let config =
            aws_config::load_defaults(aws_config::BehaviorVersion::latest()).await;
        let s3 = aws_sdk_s3::Client::new(&config);
        let sfn = Arc::new(aws_sdk_sfn::Client::new(&config));

        let raw = match load_event_raw(&source, &s3).await {
            Ok(r) => r,
            Err(e) => {
                eprintln!("{e}");
                return EXIT_BAD_CONTRACT;
            }
        };
        let event = match parse_event(&raw) {
            Ok(ev) => ev,
            Err(e) => {
                eprintln!("{e}");
                return EXIT_BAD_CONTRACT;
            }
        };

        // Heartbeat loop: pumps SendTaskHeartbeat; on a token-dead response it
        // terminates the whole container (this process is PID 1) because the
        // token can never be redeemed and continuing is pure spend.
        let interval =
            heartbeat_interval_seconds(std::env::var("NODE_HEARTBEAT_INTERVAL_SECONDS").ok().as_deref());
        let stop = Arc::new(Notify::new());
        let hb_token = event.task_token.clone();
        let hb_sfn = sfn.clone();
        let hb_stop = stop.clone();
        let heartbeat = tokio::spawn(async move {
            let mut ticker = tokio::time::interval(std::time::Duration::from_secs(interval));
            loop {
                tokio::select! {
                    _ = hb_stop.notified() => break,
                    _ = ticker.tick() => {
                        if let Err(err) = hb_sfn
                            .send_task_heartbeat()
                            .task_token(hb_token.clone())
                            .send()
                            .await
                        {
                            let code = service_error_code(&err);
                            if let Some(code) = code {
                                if is_token_dead(&code) {
                                    eprintln!("task token dead ({code}); terminating container");
                                    std::process::exit(EXIT_SIGNAL_LOST);
                                }
                            }
                            // Transient heartbeat error: log and keep pumping.
                            eprintln!("heartbeat error (continuing): {err}");
                        }
                    }
                }
            }
        });

        // Run the node.
        let outcome = handler(event.context.clone()).await;
        stop.notify_one();
        let _ = heartbeat.await;

        match outcome {
            Ok(output) => {
                let output_str = output.to_string();
                match sfn
                    .send_task_success()
                    .task_token(event.task_token.clone())
                    .output(output_str)
                    .send()
                    .await
                {
                    Ok(_) => exit_code_for(true, false),
                    Err(e) => {
                        eprintln!("SendTaskSuccess failed: {e}");
                        EXIT_SIGNAL_LOST
                    }
                }
            }
            Err(node_err) => {
                let (error, cause) = failure_signal(&node_err);
                match sfn
                    .send_task_failure()
                    .task_token(event.task_token.clone())
                    .error(error)
                    .cause(cause)
                    .send()
                    .await
                {
                    Ok(_) => exit_code_for(true, true),
                    Err(e) => {
                        eprintln!("SendTaskFailure failed: {e}");
                        EXIT_SIGNAL_LOST
                    }
                }
            }
        }
    }

    /// Best-effort extraction of the service error code from an SDK error.
    fn service_error_code<E, R>(err: &aws_sdk_sfn::error::SdkError<E, R>) -> Option<String>
    where
        E: aws_sdk_sfn::error::ProvideErrorMetadata,
    {
        if let aws_sdk_sfn::error::SdkError::ServiceError(se) = err {
            se.err().code().map(|c| c.to_string())
        } else {
            None
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn dispatch_source_prefers_inline() {
        let s = resolve_dispatch_source(Some("{}"), Some("s3://b/k")).unwrap();
        assert_eq!(s, DispatchSource::Inline("{}".to_string()));
    }

    #[test]
    fn dispatch_source_falls_back_to_uri() {
        let s = resolve_dispatch_source(None, Some("s3://b/k")).unwrap();
        assert_eq!(s, DispatchSource::S3Uri("s3://b/k".to_string()));
    }

    #[test]
    fn dispatch_source_empty_is_broken_contract() {
        assert!(resolve_dispatch_source(Some(""), None).is_err());
        assert!(resolve_dispatch_source(None, Some("")).is_err());
        assert!(resolve_dispatch_source(None, None).is_err());
    }

    #[test]
    fn parse_event_extracts_token_and_context() {
        let raw = json!({"taskToken": "tok-123", "context": {"a": 1}}).to_string();
        let ev = parse_event(&raw).unwrap();
        assert_eq!(ev.task_token, "tok-123");
        assert_eq!(ev.context, json!({"a": 1}));
    }

    #[test]
    fn parse_event_requires_token() {
        let raw = json!({"context": {}}).to_string();
        assert!(parse_event(&raw).is_err());
    }

    #[test]
    fn s3_uri_parses() {
        assert_eq!(
            parse_s3_uri("s3://bucket/a/b/c.json").unwrap(),
            ("bucket".to_string(), "a/b/c.json".to_string())
        );
        assert!(parse_s3_uri("https://x").is_err());
        assert!(parse_s3_uri("s3://bucketonly").is_err());
    }

    #[test]
    fn token_dead_detection() {
        assert!(is_token_dead("TaskTimedOut"));
        assert!(is_token_dead("InvalidToken"));
        assert!(is_token_dead("TaskDoesNotExist"));
        assert!(!is_token_dead("ThrottlingException"));
    }

    #[test]
    fn failure_signal_uses_taxonomy_name_and_caps_cause() {
        let (error, cause) = failure_signal(&NodeError::Transient("boom".into()));
        assert_eq!(error, "NodeTransientError");
        assert_eq!(cause, "boom");
        let big = NodeError::Permanent("x".repeat(SFN_CAUSE_MAX_LEN + 100));
        let (_e, c) = failure_signal(&big);
        assert!(c.len() <= SFN_CAUSE_MAX_LEN);
    }

    #[test]
    fn heartbeat_interval_defaults_and_parses() {
        assert_eq!(heartbeat_interval_seconds(None), 60);
        assert_eq!(heartbeat_interval_seconds(Some("0")), 60);
        assert_eq!(heartbeat_interval_seconds(Some("nan")), 60);
        assert_eq!(heartbeat_interval_seconds(Some("30")), 30);
    }

    #[test]
    fn exit_codes() {
        assert_eq!(exit_code_for(true, false), EXIT_OK);
        assert_eq!(exit_code_for(true, true), EXIT_NODE_FAILED);
        assert_eq!(exit_code_for(false, false), EXIT_SIGNAL_LOST);
    }
}
