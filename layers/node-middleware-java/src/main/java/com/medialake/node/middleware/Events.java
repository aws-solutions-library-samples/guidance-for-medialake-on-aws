package com.medialake.node.middleware;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.ArrayNode;
import com.fasterxml.jackson.databind.node.JsonNodeFactory;
import com.fasterxml.jackson.databind.node.ObjectNode;

/**
 * NodeRun lineage event envelopes (EventBridge) — Java port matching
 * {@code contracts/events/node-run-*.schema.json}. {@code source} is the const
 * {@code media-lake.pipelines}. Pipeline identity carries exactly one of
 * {@code pipelineVersion} / {@code draftId}.
 *
 * <p>The failed-completion error block is built via {@link #errorBlock} which
 * always includes the schema-required {@code retryable} (derived from the
 * taxonomy) — the field the Rust round found missing.
 */
public final class Events {

    public static final String LINEAGE_EVENT_SOURCE = "media-lake.pipelines";
    private static final JsonNodeFactory F = JsonNodeFactory.instance;

    private Events() {}

    /** Pipeline identity {@code {pipelineId, manifestDigest, pipelineVersion|draftId}}. */
    public static ObjectNode pipelineIdentityVersioned(String pipelineId, String manifestDigest, Object version) {
        ObjectNode o = F.objectNode();
        o.put("pipelineId", pipelineId);
        o.put("manifestDigest", manifestDigest);
        if (version instanceof Integer) {
            o.put("pipelineVersion", (Integer) version);
        } else {
            o.put("pipelineVersion", String.valueOf(version));
        }
        return o;
    }

    public static ObjectNode pipelineIdentityDraft(String pipelineId, String manifestDigest, String draftId) {
        ObjectNode o = F.objectNode();
        o.put("pipelineId", pipelineId);
        o.put("manifestDigest", manifestDigest);
        o.put("draftId", draftId);
        return o;
    }

    /** {@code detail.error} block for a failed completion (code/message/retryable). */
    public static ObjectNode errorBlock(NodeError err) {
        ObjectNode o = F.objectNode();
        o.put("code", err.errorType());
        o.put("message", err.getMessage());
        o.put("retryable", err.retryable());
        return o;
    }

    /** Build the {@code NodeRunStarted} envelope. */
    public static ObjectNode nodeRunStarted(NodeContext ctx, String nodeRunId, ObjectNode pipeline,
                                            String startedAt, String logGroup, String logStream) {
        ObjectNode detail = F.objectNode();
        detail.put("tenant_id", ctx.tenantId);
        detail.put("node_run_id", nodeRunId);
        detail.put("node_instance_id", ctx.instanceId);
        detail.put("pipeline_run_id", ctx.executionId);
        detail.put("node_id", ctx.nodeType);
        detail.put("node_version", ctx.nodeVersion);
        detail.set("pipeline", pipeline);
        detail.put("started_at", startedAt);
        if (!ctx.correlationId.isEmpty()) {
            detail.put("correlation_id", ctx.correlationId);
        }
        if (!ctx.nodeAlias.isEmpty()) {
            detail.put("step_name", ctx.nodeAlias);
        }
        detail.put("attempt", 0);
        detail.put("retry_count", 0);
        detail.put("execution_mode", "production");
        if (logGroup != null) detail.put("log_group", logGroup);
        if (logStream != null) detail.put("log_stream", logStream);
        return envelope("NodeRunStarted", detail);
    }

    /** Build the {@code NodeRunCompleted} envelope. */
    public static ObjectNode nodeRunCompleted(NodeContext ctx, String nodeRunId, ObjectNode pipeline,
                                              String status, String startedAt, String completedAt,
                                              long durationMs, ObjectNode error,
                                              String logGroup, String logStream) {
        ObjectNode detail = F.objectNode();
        detail.put("tenant_id", ctx.tenantId);
        detail.put("node_run_id", nodeRunId);
        detail.put("node_instance_id", ctx.instanceId);
        detail.put("pipeline_run_id", ctx.executionId);
        detail.put("node_id", ctx.nodeType);
        detail.put("node_version", ctx.nodeVersion);
        detail.set("pipeline", pipeline);
        detail.put("status", status);
        detail.put("completed_at", completedAt);
        if (!ctx.correlationId.isEmpty()) {
            detail.put("correlation_id", ctx.correlationId);
        }
        if (startedAt != null) detail.put("started_at", startedAt);
        if (error != null) detail.set("error", error);
        detail.put("duration_ms", durationMs);
        if (!ctx.nodeAlias.isEmpty()) detail.put("step_name", ctx.nodeAlias);
        if (logGroup != null) detail.put("log_group", logGroup);
        if (logStream != null) detail.put("log_stream", logStream);
        // Omitted when empty, exactly like the Python/JS/Rust middleware.
        ArrayNode invocations = ctx.modelInvocations();
        if (invocations.size() > 0) detail.set("model_invocations", invocations);
        return envelope("NodeRunCompleted", detail);
    }

    private static ObjectNode envelope(String detailType, ObjectNode detail) {
        ObjectNode env = F.objectNode();
        env.put("detail-type", detailType);
        env.put("source", LINEAGE_EVENT_SOURCE);
        env.set("detail", detail);
        return env;
    }
}
