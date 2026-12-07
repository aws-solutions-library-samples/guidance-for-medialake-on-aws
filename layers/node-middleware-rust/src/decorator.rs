//! Full node-handler decorator (Rust) — the Lambda-tier middleware lifecycle.
//!
//! Ported from `node_middleware.decorator`. `run_node` implements the whole
//! contract so a Rust node author writes only the business logic:
//!
//! 1. Parse the SFN event (`{context, ...}`; flat form supported for manual
//!    invokes) and resolve identity + `execution_prefix` + correlation id.
//! 2. Emit `NodeRunStarted` to EventBridge (source `media-lake.pipelines`).
//! 3. Read `input.json` from the execution prefix into a [`NodeInput`]
//!    (missing file → empty input, as for a wave-1 node).
//! 4. Call the user handler with `(ctx, input)`.
//! 5. On success: write `output.json` (node-IO envelope) + `metadata.json`,
//!    emit `NodeRunCompleted(status=succeeded)`, return
//!    `{payload_uri, status, correlation_id}` to SFN.
//! 6. On error: classify into the taxonomy, write `error.json`, emit
//!    `NodeRunCompleted(status=failed)` best-effort, and return a
//!    `lambda_runtime::Diagnostic` whose `errorType` is the taxonomy class
//!    name so SFN Retry/Catch matches it (no exception path returns success).
//!
//! Feature-gated behind `runtime` (S3 + EventBridge + async + Diagnostic).

#![cfg(feature = "runtime")]

use std::future::Future;

use sha2::Digest;

use serde_json::{json, Map, Value};

use crate::canonical_json::sha256_digest;
use crate::context::{NodeContext, NodeInput, NodeOutput};
use crate::errors::NodeError;
use crate::events::{error_block_from, NodeRunCompleted, NodeRunStarted, PipelineIdentity};
use crate::s3_keys;

/// Config resolved from the SFN `context` block + environment.
pub struct RunConfig {
    pub data_bucket: String,
    pub region: Option<String>,
    /// The EventBridge bus lineage events are published to. Defaults to
    /// `default` when the env var is unset.
    pub event_bus_name: String,
    /// The EventsV2 bus ARN (`EVENT_BUS_ARN`). When it names a V2 bus, lineage
    /// goes there with an event group and a dedup key (see [`v2_system_metadata`]).
    pub event_bus_arn: Option<String>,
}

impl RunConfig {
    /// Resolve from the environment (the provisioner injects these).
    pub fn from_env() -> Self {
        RunConfig {
            data_bucket: std::env::var("PIPELINE_DATA_BUCKET")
                .or_else(|_| std::env::var("DATA_BUCKET"))
                .unwrap_or_default(),
            region: std::env::var("AWS_REGION").ok(),
            event_bus_name: std::env::var("PIPELINE_EVENT_BUS_NAME")
                .or_else(|_| std::env::var("EVENT_BUS_NAME"))
                .unwrap_or_else(|_| "default".to_string()),
            event_bus_arn: std::env::var("EVENT_BUS_ARN")
                .ok()
                .filter(|arn| arn.contains(":event-busv2/")),
        }
    }
}

/// Parse the SFN event into `(context, task_root)`. Accepts both the wrapped
/// `{context: {...}}` shape and the flat shape (manual/direct invoke).
pub fn parse_context(event: &Value) -> Map<String, Value> {
    match event.get("context") {
        Some(Value::Object(m)) => m.clone(),
        _ => event.as_object().cloned().unwrap_or_default(),
    }
}

fn ctx_str(ctx: &Map<String, Value>, key: &str) -> String {
    ctx.get(key)
        .and_then(Value::as_str)
        .unwrap_or_default()
        .to_string()
}

/// Build a [`NodeContext`] from the parsed SFN context block, falling back to
/// the identity env vars the provisioner injects.
pub fn build_context(ctx: &Map<String, Value>) -> NodeContext {
    let env = |k: &str| std::env::var(k).unwrap_or_default();
    let pick = |key: &str, env_key: &str| {
        let v = ctx_str(ctx, key);
        if v.is_empty() {
            env(env_key)
        } else {
            v
        }
    };
    NodeContext {
        pipeline_id: pick("pipeline_id", "PIPELINE_ID"),
        execution_id: ctx_str(ctx, "execution_id"),
        tenant_id: ctx_str(ctx, "tenant_id"),
        node_type: pick("node_type", "NODE_TYPE"),
        node_alias: pick("node_alias", "NODE_ALIAS"),
        instance_id: pick("instance_id", "NODE_INSTANCE_ID"),
        node_version: ctx_str(ctx, "version"),
        correlation_id: ctx_str(ctx, "correlation_id"),
        data_bucket: ctx_str(ctx, "data_bucket"),
        execution_prefix: ctx_str(ctx, "execution_prefix"),
        configuration: ctx.get("configuration").cloned().unwrap_or(Value::Null),
        // Filled by the handler through `record_model_invocation`; read back when
        // NodeRunCompleted and the output envelope's lineage are built.
        model_invocations: Default::default(),
    }
}

fn now_iso() -> String {
    // RFC3339 millis in UTC without pulling chrono: use SystemTime.
    let now = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .unwrap_or_default();
    let secs = now.as_secs();
    let millis = now.subsec_millis();
    // Minimal UTC formatting (days since epoch → Y-M-D) via a small algorithm.
    let (y, mo, d, h, mi, s) = civil_from_unix(secs);
    format!("{y:04}-{mo:02}-{d:02}T{h:02}:{mi:02}:{s:02}.{millis:03}Z")
}

// Howard Hinnant's civil-from-days algorithm (public domain), UTC.
fn civil_from_unix(secs: u64) -> (i64, u32, u32, u32, u32, u32) {
    let days = (secs / 86_400) as i64;
    let rem = secs % 86_400;
    let (h, mi, s) = (
        (rem / 3600) as u32,
        ((rem % 3600) / 60) as u32,
        (rem % 60) as u32,
    );
    let z = days + 719_468;
    let era = if z >= 0 { z } else { z - 146_096 } / 146_097;
    let doe = (z - era * 146_097) as i64;
    let yoe = (doe - doe / 1460 + doe / 36524 - doe / 146_096) / 365;
    let y = yoe + era * 400;
    let doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    let mp = (5 * doy + 2) / 153;
    let d = (doy - (153 * mp + 2) / 5 + 1) as u32;
    let mo = (if mp < 10 { mp + 3 } else { mp - 9 }) as u32;
    let y = if mo <= 2 { y + 1 } else { y };
    (y, mo, d, h, mi, s)
}

/// The SFN return envelope: only a pointer + status flow through
/// state, never the payload.
fn sfn_response(payload_uri: &str, status: &str, correlation_id: &str) -> Value {
    json!({
        "payload_uri": payload_uri,
        "status": status,
        "correlation_id": correlation_id,
    })
}

async fn get_json(s3: &aws_sdk_s3::Client, bucket: &str, key: &str) -> Option<Value> {
    let obj = s3.get_object().bucket(bucket).key(key).send().await.ok()?;
    let bytes = obj.body.collect().await.ok()?.into_bytes();
    serde_json::from_slice(&bytes).ok()
}

async fn put_json(
    s3: &aws_sdk_s3::Client,
    bucket: &str,
    key: &str,
    value: &Value,
) -> Result<(), String> {
    let body = serde_json::to_vec(value).map_err(|e| e.to_string())?;
    s3.put_object()
        .bucket(bucket)
        .key(key)
        .body(body.into())
        .content_type("application/json")
        .send()
        .await
        .map(|_| ())
        .map_err(|e| format!("put {key}: {e}"))
}

/// Lineage publisher: the classic client, plus the EventsV2 client and bus ARN
/// when `EVENT_BUS_ARN` names a V2 bus.
pub struct Publisher {
    classic: aws_sdk_eventbridge::Client,
    v2: Option<(aws_sdk_eventbridgev2::Client, String)>,
}

impl Publisher {
    fn new(aws: &aws_config::SdkConfig, config: &RunConfig) -> Self {
        Publisher {
            classic: aws_sdk_eventbridge::Client::new(aws),
            v2: config
                .event_bus_arn
                .clone()
                .map(|arn| (aws_sdk_eventbridgev2::Client::new(aws), arn)),
        }
    }
}

async fn publish_envelope(eb: &Publisher, bus: &str, envelope: &Value) -> Result<(), String> {
    if let Some((client, arn)) = &eb.v2 {
        return publish_envelope_v2(client, arn, envelope).await;
    }
    publish_envelope_classic(&eb.classic, bus, envelope).await
}

/// EventsV2 group and dedup keys for a NodeRun envelope, matching the Python and
/// JS middlewares: grouped by the pipeline run within the tenant (one run's NodeRun
/// lifecycle stays ordered), deduplicated on sha256(`source|detail-type|node_run_id`)
/// so a retry is suppressed while Started and Completed of one run never collide.
pub fn v2_system_metadata(envelope: &Value) -> (String, String) {
    let detail = &envelope["detail"];
    let source = envelope["source"].as_str().unwrap_or("media-lake.pipelines");
    let detail_type = envelope["detail-type"].as_str().unwrap_or("");
    let tenant = detail["tenant_id"].as_str().unwrap_or("_");
    let run = detail["pipeline_run_id"]
        .as_str()
        .or_else(|| detail["execution_id"].as_str());
    let unit = detail["node_run_id"]
        .as_str()
        .map(str::to_string)
        .unwrap_or_else(|| detail.to_string());
    let mut group = match run {
        Some(run) => format!("{tenant}:pipeline_run:{run}"),
        None => format!("{tenant}:event:{unit}"),
    };
    if group.len() > 128 {
        let digest = hex::encode(sha2::Sha256::digest(group.as_bytes()));
        let tenant: String = tenant.chars().take(40).collect();
        group = format!("{tenant}:pipeline_run:h:{}", &digest[..40]);
    }
    let dedup = hex::encode(sha2::Sha256::digest(
        format!("{source}|{detail_type}|{unit}").as_bytes(),
    ));
    (group, dedup)
}

async fn publish_envelope_v2(
    client: &aws_sdk_eventbridgev2::Client,
    arn: &str,
    envelope: &Value,
) -> Result<(), String> {
    let (group, dedup) = v2_system_metadata(envelope);
    let metadata = aws_sdk_eventbridgev2::types::PutEventsSystemMetadata::builder()
        .event_group_id(group)
        .deduplication_id(dedup)
        .build();
    let entry = aws_sdk_eventbridgev2::types::PutEventsRequestEntry::builder()
        .source(envelope["source"].as_str().unwrap_or("media-lake.pipelines"))
        .detail_type(envelope["detail-type"].as_str().unwrap_or(""))
        .detail(envelope["detail"].to_string())
        .system_metadata(metadata)
        .build()
        .map_err(|e| e.to_string())?;
    let resp = client
        .put_events()
        .event_bus_arn(arn)
        .entries(entry)
        .send()
        .await
        .map_err(|e| e.to_string())?;
    // V2 reports per entry; an ErrorCode is a rejection, DEDUPLICATED a success.
    if let Some(rejected) = resp.entries().iter().find(|e| e.error_code().is_some()) {
        return Err(format!("PutEvents (EventsV2) failed: {rejected:?}"));
    }
    Ok(())
}

async fn publish_envelope_classic(
    eb: &aws_sdk_eventbridge::Client,
    bus: &str,
    envelope: &Value,
) -> Result<(), String> {
    let entry = aws_sdk_eventbridge::types::PutEventsRequestEntry::builder()
        .source(
            envelope["source"]
                .as_str()
                .unwrap_or("media-lake.pipelines"),
        )
        .detail_type(envelope["detail-type"].as_str().unwrap_or(""))
        .detail(envelope["detail"].to_string())
        .event_bus_name(bus)
        .build();
    let resp = eb
        .put_events()
        .entries(entry)
        .send()
        .await
        .map_err(|e| e.to_string())?;
    if resp.failed_entry_count() > 0 {
        return Err(format!("PutEvents failed: {:?}", resp.entries()));
    }
    Ok(())
}

/// Run one node execution end-to-end. `handler` receives `(ctx, input)` and
/// returns a [`NodeOutput`] on success or a [`NodeError`] on failure.
///
/// Returns the SFN response `Value` on success, or a
/// `lambda_runtime::Diagnostic` (errorType = taxonomy class) on failure.
pub async fn run_node<H, Fut>(
    event: Value,
    config: RunConfig,
    handler: H,
) -> Result<Value, lambda_runtime::Diagnostic>
where
    H: FnOnce(NodeContext, NodeInput) -> Fut,
    Fut: Future<Output = Result<NodeOutput, NodeError>>,
{
    let ctx_block = parse_context(&event);
    let mut ctx = build_context(&ctx_block);
    if ctx.data_bucket.is_empty() {
        ctx.data_bucket = config.data_bucket.clone();
    }
    if ctx.correlation_id.is_empty() {
        ctx.correlation_id = format!("corr-{}", &sha256_digest(&event)[7..19]);
    }
    // node_run_id — the lineage grain (one per invocation).
    let node_run_id = format!(
        "nr-{}",
        &sha256_digest(&json!([&ctx.instance_id, now_iso()]))[7..33]
    );

    let aws = aws_config::load_defaults(aws_config::BehaviorVersion::latest()).await;
    let s3 = aws_sdk_s3::Client::new(&aws);
    let eb = Publisher::new(&aws, &config);

    let prefix = s3_keys::execution_prefix(
        Some(ctx.execution_prefix.as_str()).filter(|s| !s.is_empty()),
        &ctx.tenant_id,
        &ctx.pipeline_id,
        &ctx.execution_id,
    );
    let bucket = ctx.data_bucket.clone();

    let pipeline = PipelineIdentity::versioned(
        &ctx.pipeline_id,
        &ctx_str(&ctx_block, "manifest_digest"),
        ctx_block
            .get("pipeline_version")
            .cloned()
            .unwrap_or(Value::String("unknown".into())),
    );
    let started_at = now_iso();
    let log_group = std::env::var("AWS_LAMBDA_LOG_GROUP_NAME").ok();
    let log_stream = std::env::var("AWS_LAMBDA_LOG_STREAM_NAME").ok();

    // NodeRunStarted (best effort; a lineage miss must not fail the run).
    let started = NodeRunStarted {
        tenant_id: ctx.tenant_id.clone(),
        node_run_id: node_run_id.clone(),
        node_instance_id: ctx.instance_id.clone(),
        pipeline_run_id: ctx.execution_id.clone(),
        node_id: ctx.node_type.clone(),
        node_version: ctx.node_version.clone(),
        pipeline: PipelineIdentity {
            pipeline_id: pipeline.pipeline_id.clone(),
            manifest_digest: pipeline.manifest_digest.clone(),
            pipeline_version: pipeline.pipeline_version.clone(),
            draft_id: None,
        },
        started_at: started_at.clone(),
        correlation_id: Some(ctx.correlation_id.clone()),
        step_name: Some(ctx.node_alias.clone()),
        attempt: Some(0),
        retry_count: Some(0),
        log_group: log_group.clone(),
        log_stream: log_stream.clone(),
        lambda_request_id: None,
        execution_mode: Some("production".to_string()),
    };
    if let Err(e) = publish_envelope(&eb, &config.event_bus_name, &started.to_envelope()).await {
        eprintln!("WARN NodeRunStarted publish failed: {e}");
    }

    // Read input.json (missing → empty input for a wave-1 node).
    let input_key = s3_keys::input_key(&prefix, &ctx.instance_id);
    let input = match get_json(&s3, &bucket, &input_key).await {
        Some(Value::Object(env)) => {
            let (generation, generation_truncated) = crate::lineage::envelope_generation(&env);
            NodeInput {
                data: env.get("data").cloned().unwrap_or(Value::Null),
                source_instance_id: env
                    .get("source_instance_id")
                    .and_then(Value::as_str)
                    .unwrap_or("trigger")
                    .to_string(),
                source_handle: env
                    .get("source_handle")
                    .and_then(Value::as_str)
                    .unwrap_or_default()
                    .to_string(),
                artifacts: env.get("artifacts").cloned().unwrap_or(Value::Null),
                generation,
                generation_truncated,
            }
        }
        _ => NodeInput {
            source_instance_id: "trigger".to_string(),
            ..Default::default()
        },
    };

    // 7 — run the handler and translate the outcome.
    let start = std::time::Instant::now();
    // The handler consumes its input; keep the lineage it carried for the output.
    let inherited_generation = input.generation.clone();
    let inherited_truncated = input.generation_truncated;
    let outcome = handler(ctx.clone(), input).await;
    let duration_ms = start.elapsed().as_millis() as i64;
    let completed_at = now_iso();

    let mk_completed = |status: &str, error: Option<Value>| NodeRunCompleted {
        tenant_id: ctx.tenant_id.clone(),
        node_run_id: node_run_id.clone(),
        node_instance_id: ctx.instance_id.clone(),
        pipeline_run_id: ctx.execution_id.clone(),
        node_id: ctx.node_type.clone(),
        node_version: ctx.node_version.clone(),
        pipeline: PipelineIdentity {
            pipeline_id: pipeline.pipeline_id.clone(),
            manifest_digest: pipeline.manifest_digest.clone(),
            pipeline_version: pipeline.pipeline_version.clone(),
            draft_id: None,
        },
        status: status.to_string(),
        completed_at: completed_at.clone(),
        started_at: Some(started_at.clone()),
        correlation_id: Some(ctx.correlation_id.clone()),
        error,
        duration_ms: Some(duration_ms),
        step_name: Some(ctx.node_alias.clone()),
        log_group: log_group.clone(),
        log_stream: log_stream.clone(),
        lambda_request_id: None,
        // Shared with the handler's clone of the context: whatever it recorded.
        model_invocations: ctx.model_invocations.snapshot(),
    };

    match outcome {
        Ok(output) => {
            // Write output.json (node-IO envelope) + metadata.json.
            let output_key = s3_keys::output_key(&prefix, &ctx.instance_id);
            let output_uri = s3_keys::s3_uri(&bucket, &output_key);
            let mut envelope = json!({
                "data": output.data,
                "source_instance_id": ctx.instance_id,
                "source_handle": output.handle,
                "artifacts": [],
            });
            // Generation contributions travel with the payload, under the node's
            // manifest lineage.outputPolicy (see crate::lineage).
            let own: Vec<Value> = ctx
                .model_invocations
                .snapshot()
                .iter()
                .map(|i| i.to_value())
                .collect();
            let (generation, truncated) = crate::lineage::output_generation(
                &own,
                &inherited_generation,
                inherited_truncated,
                &ctx.node_alias,
                &node_run_id,
                &crate::lineage::output_policy(),
            );
            crate::lineage::stamp_envelope(&mut envelope, generation, truncated);
            if let Err(e) = put_json(&s3, &bucket, &output_key, &envelope).await {
                // A write failure IS a node failure — classify and fall through.
                let err = NodeError::Transient(format!("failed to write output.json: {e}"));
                let _ = write_error_and_complete(
                    &s3,
                    &eb,
                    &bucket,
                    &prefix,
                    &ctx,
                    &config,
                    mk_completed,
                    &err,
                )
                .await;
                return Err(err.into());
            }
            let metadata = json!({
                "instance_id": ctx.instance_id,
                "node_id": ctx.node_type,
                "version": ctx.node_version,
                "correlation_id": ctx.correlation_id,
                "node_run_id": node_run_id,
                "duration_ms": duration_ms,
                "artifact_count": 0,
                "artifacts": [],
                "status": output.handle_or_status(),
            });
            let metadata_key = s3_keys::metadata_key(&prefix, &ctx.instance_id);
            let _ = put_json(&s3, &bucket, &metadata_key, &metadata).await;

            // NodeRunCompleted(succeeded).
            let completed = mk_completed("succeeded", None);
            if let Err(e) =
                publish_envelope(&eb, &config.event_bus_name, &completed.to_envelope()).await
            {
                eprintln!("WARN NodeRunCompleted publish failed: {e}");
            }
            Ok(sfn_response(&output_uri, "succeeded", &ctx.correlation_id))
        }
        Err(node_err) => {
            let _ = write_error_and_complete(
                &s3,
                &eb,
                &bucket,
                &prefix,
                &ctx,
                &config,
                mk_completed,
                &node_err,
            )
            .await;
            // Re-raise class-named so SFN Retry/Catch matches.
            Err(node_err.into())
        }
    }
}

#[allow(clippy::too_many_arguments)]
async fn write_error_and_complete(
    s3: &aws_sdk_s3::Client,
    eb: &Publisher,
    bucket: &str,
    prefix: &str,
    ctx: &NodeContext,
    config: &RunConfig,
    mk_completed: impl FnOnce(&str, Option<Value>) -> NodeRunCompleted,
    err: &NodeError,
) {
    // Write error.json (structured; classified flag mirrors the taxonomy).
    let error_json = json!({
        "code": err.error_type(),
        "message": err.message(),
        "retryable": err.retryable(),
        "classified": err.classified(),
    });
    let error_key = s3_keys::error_key(prefix, &ctx.instance_id);
    let _ = put_json(s3, bucket, &error_key, &error_json).await;

    // NodeRunCompleted(failed) with the required nodeError block.
    let completed = mk_completed("failed", Some(error_block_from(err)));
    if let Err(e) = publish_envelope(eb, &config.event_bus_name, &completed.to_envelope()).await {
        eprintln!("WARN NodeRunCompleted(failed) publish failed: {e}");
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn parse_context_handles_wrapped_and_flat() {
        let wrapped = json!({"context": {"pipeline_id": "pl-1"}, "other": 1});
        assert_eq!(parse_context(&wrapped).get("pipeline_id").unwrap(), "pl-1");
        let flat = json!({"pipeline_id": "pl-2"});
        assert_eq!(parse_context(&flat).get("pipeline_id").unwrap(), "pl-2");
    }

    #[test]
    fn build_context_prefers_event_over_env() {
        let ctx = parse_context(&json!({"context": {
            "pipeline_id": "pl-1", "tenant_id": "t-1", "instance_id": "ni-1",
            "node_type": "echo", "node_alias": "e", "execution_id": "ex-1",
            "version": "1.0.0", "execution_prefix": "p/", "correlation_id": "c-1"
        }}));
        let c = build_context(&ctx);
        assert_eq!(c.pipeline_id, "pl-1");
        assert_eq!(c.instance_id, "ni-1");
        assert_eq!(c.execution_prefix, "p/");
        assert_eq!(c.correlation_id, "c-1");
    }

    #[test]
    fn sfn_response_shape_is_pointer_only() {
        let r = sfn_response("s3://b/k/output.json", "succeeded", "corr-1");
        assert_eq!(r["payload_uri"], "s3://b/k/output.json");
        assert_eq!(r["status"], "succeeded");
        assert_eq!(r["correlation_id"], "corr-1");
        // No raw payload leaks into SFN state.
        assert!(r.get("data").is_none());
    }

    #[test]
    fn timestamp_is_rfc3339_utc_millis() {
        let ts = now_iso();
        // e.g. 2026-09-01T22:50:59.123Z
        assert!(ts.ends_with('Z'), "ts={ts}");
        assert_eq!(ts.len(), 24, "ts={ts}");
        assert_eq!(&ts[4..5], "-");
        assert_eq!(&ts[10..11], "T");
    }
}

#[cfg(test)]
mod eventsv2_tests {
    use super::v2_system_metadata;
    use serde_json::json;

    fn envelope(detail_type: &str, run: &str) -> serde_json::Value {
        json!({
            "source": "media-lake.pipelines",
            "detail-type": detail_type,
            "detail": {"tenant_id": "t-1", "pipeline_run_id": run, "node_run_id": "nr-1"},
        })
    }

    #[test]
    fn groups_by_pipeline_run() {
        let (group, dedup) = v2_system_metadata(&envelope("NodeRunStarted", "pr-1"));
        assert_eq!(group, "t-1:pipeline_run:pr-1");
        assert_eq!(dedup.len(), 64);
    }

    #[test]
    fn dedup_binds_the_detail_type() {
        let (_, a) = v2_system_metadata(&envelope("NodeRunStarted", "pr-1"));
        let (_, b) = v2_system_metadata(&envelope("NodeRunCompleted", "pr-1"));
        let (_, again) = v2_system_metadata(&envelope("NodeRunStarted", "pr-1"));
        assert_ne!(a, b);
        assert_eq!(a, again);
    }

    #[test]
    fn long_groups_are_bounded() {
        let (group, _) = v2_system_metadata(&envelope("NodeRunStarted", &"x".repeat(300)));
        assert!(group.len() <= 128);
        assert!(group.starts_with("t-1:pipeline_run:h:"));
    }
}
