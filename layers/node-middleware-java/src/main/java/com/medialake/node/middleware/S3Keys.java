package com.medialake.node.middleware;

/**
 * Canonical per-node S3 key builders (pure) — matches the Python/Rust layout:
 * {@code {execution_prefix}nodes/{instance_id}/{input|output|metadata|error}.json}.
 */
public final class S3Keys {

    private S3Keys() {}

    public static String executionPrefix(String explicit, String tenantId, String pipelineId, String executionId) {
        if (explicit != null && !explicit.isEmpty()) {
            return trimTrailingSlash(explicit) + "/";
        }
        return "executions/" + tenantId + "/" + pipelineId + "/" + executionId + "/";
    }

    public static String inputKey(String prefix, String instanceId) { return node(prefix, instanceId, "input.json"); }
    public static String outputKey(String prefix, String instanceId) { return node(prefix, instanceId, "output.json"); }
    public static String metadataKey(String prefix, String instanceId) { return node(prefix, instanceId, "metadata.json"); }
    public static String errorKey(String prefix, String instanceId) { return node(prefix, instanceId, "error.json"); }

    public static String s3Uri(String bucket, String key) { return "s3://" + bucket + "/" + key; }

    private static String node(String prefix, String instanceId, String file) {
        return prefix + "nodes/" + instanceId + "/" + file;
    }

    private static String trimTrailingSlash(String s) {
        int i = s.length();
        while (i > 0 && s.charAt(i - 1) == '/') {
            i--;
        }
        return s.substring(0, i);
    }
}
