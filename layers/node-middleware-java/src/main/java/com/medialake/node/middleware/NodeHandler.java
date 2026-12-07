package com.medialake.node.middleware;

import com.amazonaws.services.lambda.runtime.Context;
import com.amazonaws.services.lambda.runtime.RequestStreamHandler;
import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.node.JsonNodeFactory;
import com.fasterxml.jackson.databind.node.ObjectNode;
import software.amazon.awssdk.core.sync.RequestBody;
import software.amazon.awssdk.core.ResponseBytes;
import software.amazon.awssdk.services.eventbridge.EventBridgeClient;
import software.amazon.awssdk.services.eventbridge.model.PutEventsRequestEntry;
import software.amazon.awssdk.services.eventbridge.model.PutEventsResponse;
import software.amazon.awssdk.services.eventbridgev2.EventBridgeV2Client;
import software.amazon.awssdk.services.eventbridgev2.model.PutEventsSystemMetadata;
import software.amazon.awssdk.services.s3.S3Client;
import software.amazon.awssdk.services.s3.model.GetObjectRequest;
import software.amazon.awssdk.services.s3.model.GetObjectResponse;
import software.amazon.awssdk.services.s3.model.PutObjectRequest;

import java.io.InputStream;
import java.io.OutputStream;
import java.nio.charset.StandardCharsets;
import java.time.Instant;
import java.util.function.BiFunction;

/**
 * The full Lambda-tier node decorator for Java (analog of the Python
 * {@code @node_handler} and the Rust {@code decorator::run_node}).
 *
 * <p>A Java node subclasses this and implements {@link #handle}. The base
 * {@link #handleRequest} runs the whole lifecycle: parse the SFN {@code
 * {context}} event, emit {@code NodeRunStarted}, read {@code input.json}, call
 * {@code handle}, write {@code output.json}+{@code metadata.json}, emit {@code
 * NodeRunCompleted}, and write only {@code {payload_uri,status,correlation_id}}
 * to the output stream. On failure it writes {@code error.json}, emits {@code
 * NodeRunCompleted(failed)}, and throws the taxonomy exception so the Lambda
 * {@code errorType} is the wire name Step Functions matches.
 *
 * <p>Lambda handler string: {@code <YourNode>::handleRequest}.
 */
public abstract class NodeHandler implements RequestStreamHandler {

    private static final ObjectMapper MAPPER = new ObjectMapper();
    private static final JsonNodeFactory F = JsonNodeFactory.instance;

    // Lazily-created clients (shared across warm invokes).
    private volatile S3Client s3;
    private volatile EventBridgeClient eb;
    private volatile EventBridgeV2Client ebV2;

    /** The node's business logic. Return a {@link NodeOutput} or throw {@link NodeError}. */
    protected abstract NodeOutput handle(NodeContext ctx, NodeInput input) throws NodeError;

    private S3Client s3() {
        if (s3 == null) { synchronized (this) { if (s3 == null) s3 = S3Client.create(); } }
        return s3;
    }

    private EventBridgeV2Client ebV2() {
        if (ebV2 == null) { synchronized (this) { if (ebV2 == null) ebV2 = EventBridgeV2Client.create(); } }
        return ebV2;
    }

    /** The EventsV2 bus ARN in EVENT_BUS_ARN, or "" for the classic transport. */
    static String v2BusArn(String raw) {
        return raw != null && raw.contains(":event-busv2/") ? raw : "";
    }

    /**
     * EventsV2 group and dedup keys for a NodeRun envelope, matching the Python, JS
     * and Rust middlewares: grouped by the pipeline run within the tenant (one run's
     * NodeRun lifecycle stays ordered), deduplicated on
     * sha256("source|detail-type|node_run_id") so a retry is suppressed while
     * Started and Completed of one run never collide. Returns {group, dedup}.
     */
    static String[] v2SystemMetadata(JsonNode envelope) {
        JsonNode detail = envelope.path("detail");
        String source = envelope.path("source").asText("media-lake.pipelines");
        String detailType = envelope.path("detail-type").asText("");
        String tenant = detail.path("tenant_id").asText("_");
        String run = detail.hasNonNull("pipeline_run_id") ? detail.get("pipeline_run_id").asText()
                : detail.hasNonNull("execution_id") ? detail.get("execution_id").asText() : null;
        String unit = detail.hasNonNull("node_run_id") ? detail.get("node_run_id").asText() : detail.toString();
        String group = run != null ? tenant + ":pipeline_run:" + run : tenant + ":event:" + unit;
        if (group.length() > 128) {
            String t = tenant.length() > 40 ? tenant.substring(0, 40) : tenant;
            group = t + ":pipeline_run:h:" + sha256Hex(group).substring(0, 40);
        }
        return new String[] {group, sha256Hex(source + "|" + detailType + "|" + unit)};
    }

    private static String sha256Hex(String text) {
        try {
            byte[] digest = java.security.MessageDigest.getInstance("SHA-256")
                    .digest(text.getBytes(java.nio.charset.StandardCharsets.UTF_8));
            StringBuilder hex = new StringBuilder();
            for (byte b : digest) hex.append(String.format("%02x", b));
            return hex.toString();
        } catch (java.security.NoSuchAlgorithmException e) {
            throw new IllegalStateException(e);
        }
    }

    private EventBridgeClient eb() {
        if (eb == null) { synchronized (this) { if (eb == null) eb = EventBridgeClient.create(); } }
        return eb;
    }

    @Override
    public void handleRequest(InputStream in, OutputStream out, Context lambdaCtx) {
        JsonNode event;
        try {
            event = MAPPER.readTree(in);
        } catch (Exception e) {
            throw new NodeContractError("invalid event JSON: " + e.getMessage());
        }

        NodeContext ctx = buildContext(event);
        if (ctx.dataBucket.isEmpty()) {
            ctx.dataBucket = firstNonEmpty(System.getenv("PIPELINE_DATA_BUCKET"), System.getenv("DATA_BUCKET"));
        }
        if (ctx.correlationId.isEmpty()) {
            ctx.correlationId = "corr-" + CanonicalJson.sha256Digest(event).substring(7, 19);
        }
        String bus = firstNonEmpty(System.getenv("PIPELINE_EVENT_BUS_NAME"), System.getenv("EVENT_BUS_NAME"));
        if (bus.isEmpty()) bus = "default";

        String nodeRunId = "nr-" + CanonicalJson.sha256Digest(
                MAPPER.createArrayNode().add(ctx.instanceId).add(Instant.now().toString()))
                .substring(7, 33);

        String prefix = S3Keys.executionPrefix(
                ctx.executionPrefix.isEmpty() ? null : ctx.executionPrefix,
                ctx.tenantId, ctx.pipelineId, ctx.executionId);
        String bucket = ctx.dataBucket;

        JsonNode ctxBlock = parseContext(event);
        ObjectNode pipeline = Events.pipelineIdentityVersioned(
                ctx.pipelineId,
                text(ctxBlock, "manifest_digest"),
                ctxBlock.hasNonNull("pipeline_version") ? ctxBlock.get("pipeline_version").asInt() : "unknown");
        String startedAt = Instant.now().toString();
        String logGroup = System.getenv("AWS_LAMBDA_LOG_GROUP_NAME");
        String logStream = System.getenv("AWS_LAMBDA_LOG_STREAM_NAME");

        // NodeRunStarted (best effort).
        publish(bus, Events.nodeRunStarted(ctx, nodeRunId, pipeline.deepCopy(), startedAt, logGroup, logStream));

        // Read input.json.
        NodeInput input = readInput(bucket, S3Keys.inputKey(prefix, ctx.instanceId));

        long start = System.currentTimeMillis();
        BiFunction<String, ObjectNode, ObjectNode> mkCompleted = (status, error) -> Events.nodeRunCompleted(
                ctx, nodeRunId, pipeline.deepCopy(), status, startedAt, Instant.now().toString(),
                System.currentTimeMillis() - start, error, logGroup, logStream);

        try {
            NodeOutput output = handle(ctx, input);
            // output.json — node-IO envelope.
            String outputKey = S3Keys.outputKey(prefix, ctx.instanceId);
            String outputUri = S3Keys.s3Uri(bucket, outputKey);
            ObjectNode envelope = F.objectNode();
            envelope.set("data", output.data);
            envelope.put("source_instance_id", ctx.instanceId);
            envelope.put("source_handle", output.handle);
            envelope.set("artifacts", F.arrayNode());
            // Generation contributions travel with the payload, under the node's
            // manifest lineage.outputPolicy (see Lineage / NodeManifest).
            Lineage.stamp(envelope, ctx.modelInvocations(), input.generation,
                    input.generationTruncated, ctx.nodeAlias, nodeRunId, NodeManifest.lineageOutputPolicy());
            putJson(bucket, outputKey, envelope);

            ObjectNode metadata = F.objectNode();
            metadata.put("instance_id", ctx.instanceId);
            metadata.put("node_id", ctx.nodeType);
            metadata.put("version", ctx.nodeVersion);
            metadata.put("correlation_id", ctx.correlationId);
            metadata.put("node_run_id", nodeRunId);
            metadata.put("duration_ms", System.currentTimeMillis() - start);
            metadata.put("artifact_count", 0);
            metadata.set("artifacts", F.arrayNode());
            metadata.put("status", output.handleOrStatus());
            putJson(bucket, S3Keys.metadataKey(prefix, ctx.instanceId), metadata);

            publish(bus, mkCompleted.apply("succeeded", null));

            ObjectNode resp = F.objectNode();
            resp.put("payload_uri", outputUri);
            resp.put("status", "succeeded");
            resp.put("correlation_id", ctx.correlationId);
            out.write(MAPPER.writeValueAsBytes(resp));
        } catch (NodeError err) {
            writeErrorAndComplete(bucket, prefix, ctx, err, bus, mkCompleted);
            throw err.toLambdaException(); // errorType == taxonomy name
        } catch (Exception unexpected) {
            NodeError err = NodeError.execution(String.valueOf(unexpected.getMessage()));
            writeErrorAndComplete(bucket, prefix, ctx, err, bus, mkCompleted);
            throw err.toLambdaException();
        }
    }

    private void writeErrorAndComplete(String bucket, String prefix, NodeContext ctx, NodeError err,
                                       String bus, BiFunction<String, ObjectNode, ObjectNode> mkCompleted) {
        ObjectNode errorJson = F.objectNode();
        errorJson.put("code", err.errorType());
        errorJson.put("message", err.getMessage());
        errorJson.put("retryable", err.retryable());
        errorJson.put("classified", err.classified());
        try {
            putJson(bucket, S3Keys.errorKey(prefix, ctx.instanceId), errorJson);
        } catch (Exception ignore) { /* best effort */ }
        publish(bus, mkCompleted.apply("failed", Events.errorBlock(err)));
    }

    // ---- Event/context helpers ----

    static JsonNode parseContext(JsonNode event) {
        JsonNode c = event.get("context");
        return (c != null && c.isObject()) ? c : event;
    }

    static NodeContext buildContext(JsonNode event) {
        JsonNode c = parseContext(event);
        NodeContext ctx = new NodeContext();
        ctx.pipelineId = pick(c, "pipeline_id", "PIPELINE_ID");
        ctx.executionId = text(c, "execution_id");
        ctx.tenantId = text(c, "tenant_id");
        ctx.nodeType = pick(c, "node_type", "NODE_TYPE");
        ctx.nodeAlias = pick(c, "node_alias", "NODE_ALIAS");
        ctx.instanceId = pick(c, "instance_id", "NODE_INSTANCE_ID");
        ctx.nodeVersion = text(c, "version");
        ctx.correlationId = text(c, "correlation_id");
        ctx.dataBucket = text(c, "data_bucket");
        ctx.executionPrefix = text(c, "execution_prefix");
        if (c.has("configuration")) ctx.configuration = c.get("configuration");
        return ctx;
    }

    private static String text(JsonNode n, String key) {
        JsonNode v = n.get(key);
        return (v != null && v.isTextual()) ? v.textValue() : "";
    }

    private static String pick(JsonNode c, String key, String envKey) {
        String v = text(c, key);
        return v.isEmpty() ? NodeContext.env(envKey) : v;
    }

    private static String firstNonEmpty(String... xs) {
        for (String x : xs) if (x != null && !x.isEmpty()) return x;
        return "";
    }

    // ---- S3 / EventBridge I/O ----

    private NodeInput readInput(String bucket, String key) {
        NodeInput input = new NodeInput();
        try {
            ResponseBytes<GetObjectResponse> obj = s3().getObjectAsBytes(
                    GetObjectRequest.builder().bucket(bucket).key(key).build());
            JsonNode env = MAPPER.readTree(obj.asByteArray());
            if (env.isObject()) {
                if (env.has("data")) input.data = env.get("data");
                if (env.hasNonNull("source_instance_id")) input.sourceInstanceId = env.get("source_instance_id").asText();
                if (env.hasNonNull("source_handle")) input.sourceHandle = env.get("source_handle").asText();
                if (env.has("artifacts")) input.artifacts = env.get("artifacts");
                input.generation = Lineage.envelopeGeneration(env);
                input.generationTruncated = env.path("generation_truncated").asBoolean(false);
            }
        } catch (Exception e) {
            // Missing input.json -> empty input (wave-1 node).
        }
        return input;
    }

    private void putJson(String bucket, String key, JsonNode value) {
        try {
            byte[] body = MAPPER.writeValueAsBytes(value);
            s3().putObject(PutObjectRequest.builder().bucket(bucket).key(key)
                    .contentType("application/json").build(), RequestBody.fromBytes(body));
        } catch (Exception e) {
            throw new RuntimeException("put " + key + ": " + e.getMessage(), e);
        }
    }

    private void publish(String bus, JsonNode envelope) {
        String busArn = v2BusArn(System.getenv("EVENT_BUS_ARN"));
        if (!busArn.isEmpty()) {
            publishV2(busArn, envelope);
            return;
        }
        try {
            PutEventsRequestEntry entry = PutEventsRequestEntry.builder()
                    .source(envelope.get("source").asText())
                    .detailType(envelope.get("detail-type").asText())
                    .detail(envelope.get("detail").toString())
                    .eventBusName(bus)
                    .build();
            PutEventsResponse resp = eb().putEvents(b -> b.entries(entry));
            if (resp.failedEntryCount() != null && resp.failedEntryCount() > 0) {
                System.err.println("WARN PutEvents failed: " + resp.entries());
            }
        } catch (Exception e) {
            System.err.println("WARN lineage publish failed: " + e.getMessage());
        }
    }

    private void publishV2(String busArn, JsonNode envelope) {
        try {
            String[] meta = v2SystemMetadata(envelope);
            software.amazon.awssdk.services.eventbridgev2.model.PutEventsRequestEntry entry =
                    software.amazon.awssdk.services.eventbridgev2.model.PutEventsRequestEntry.builder()
                            .source(envelope.get("source").asText())
                            .detailType(envelope.get("detail-type").asText())
                            .detail(envelope.get("detail").toString())
                            .systemMetadata(PutEventsSystemMetadata.builder()
                                    .eventGroupId(meta[0]).deduplicationId(meta[1]).build())
                            .build();
            var resp = ebV2().putEvents(b -> b.eventBusArn(busArn).entries(entry));
            // V2 reports per entry; an ErrorCode is a rejection, DEDUPLICATED a success.
            resp.entries().stream().filter(e -> e.errorCode() != null).findFirst()
                    .ifPresent(e -> System.err.println("WARN PutEvents (EventsV2) failed: " + e));
        } catch (Exception e) {
            System.err.println("WARN lineage publish (EventsV2) failed: " + e.getMessage());
        }
    }
}
