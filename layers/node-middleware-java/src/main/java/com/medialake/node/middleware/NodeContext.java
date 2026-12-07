package com.medialake.node.middleware;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.ArrayNode;
import com.fasterxml.jackson.databind.node.JsonNodeFactory;
import com.fasterxml.jackson.databind.node.ObjectNode;

/** Identity + configuration injected into every node handler invocation. */
public final class NodeContext {
    public String pipelineId = "";
    public String executionId = "";
    public String tenantId = "";
    public String nodeType = "";
    public String nodeAlias = "";
    public String instanceId = "";
    public String nodeVersion = "";
    public String correlationId = "";
    public String dataBucket = "";
    public String executionPrefix = "";
    public JsonNode configuration = JsonNodeFactory.instance.nullNode();

    /**
     * Generation contributions this run made through the Models Service (provenance
     * contract {@code generationContribution}), reported on {@code NodeRunCompleted}
     * as {@code model_invocations} and carried on the output envelope. The Java peer
     * of Python {@code ctx.record_model_invocation_from_result}.
     */
    private final ArrayNode modelInvocations = JsonNodeFactory.instance.arrayNode();

    /**
     * Record a contribution straight from a Models Service invoke/embed/job result:
     * reads its {@code generation} snapshot (what was called, as it was at that
     * moment). {@code role} defaults to the node type; {@code promptId} and
     * {@code promptAlias} may be null. Returns the contribution, or null when the
     * result carries nothing to attribute.
     */
    public synchronized ObjectNode recordModelInvocationFromResult(
            JsonNode result, String role, String promptId, String promptAlias) {
        String effectiveRole = isBlank(role) ? (isBlank(nodeType) ? "generation" : nodeType) : role;
        ObjectNode c = Lineage.contributionFromResult(result, effectiveRole, promptId, promptAlias);
        if (c == null) return null;
        modelInvocations.add(c);
        return c;
    }

    /**
     * Record a contract-shaped contribution directly. A record naming no invocation or
     * no model identifies nothing and is dropped. Returns the stored contribution or null.
     */
    public synchronized ObjectNode recordModelInvocation(JsonNode contribution) {
        ObjectNode raw = contribution != null && contribution.isObject() ? contribution.deepCopy() : null;
        if (raw != null && !raw.has("role") && !isBlank(nodeType)) raw.put("role", nodeType);
        ObjectNode c = Lineage.normalizeContribution(raw);
        if (c == null) return null;
        c.put("hops", 0);
        modelInvocations.add(c);
        return c;
    }

    /** A copy of the recorded invocations (empty when none were recorded). */
    public synchronized ArrayNode modelInvocations() {
        return modelInvocations.deepCopy();
    }

    private static boolean isBlank(String v) {
        return v == null || v.isEmpty();
    }


    /** Build from the four identity env vars the provisioner injects. */
    public static NodeContext fromEnv() {
        NodeContext c = new NodeContext();
        c.pipelineId = env("PIPELINE_ID");
        c.instanceId = env("NODE_INSTANCE_ID");
        c.nodeType = env("NODE_TYPE");
        c.nodeAlias = env("NODE_ALIAS");
        return c;
    }

    static String env(String k) {
        String v = System.getenv(k);
        return v == null ? "" : v;
    }
}
