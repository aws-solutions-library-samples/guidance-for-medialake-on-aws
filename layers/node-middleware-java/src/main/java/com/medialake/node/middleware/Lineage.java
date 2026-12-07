package com.medialake.node.middleware;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.ArrayNode;
import com.fasterxml.jackson.databind.node.JsonNodeFactory;
import com.fasterxml.jackson.databind.node.ObjectNode;
import java.util.HashSet;
import java.util.Set;

/**
 * Generation contributions carried on the node-IO envelope ({@code generation}).
 *
 * <p>Parity with {@code medialake_node_core.provenance} (Python) and {@code provenance.ts}
 * (JS). Each entry is a provenance-contract {@code generationContribution}: the Models
 * service's snapshot of what was called (prompt id/version/slug/name, model
 * id/coordinate/name), the node's role for it, and where in the run the call happened
 * ({@code hops}, {@code sourceStep}, {@code sourceNodeRunId}).
 *
 * <p>What a node's output carries is decided by its manifest {@code lineage.outputPolicy}:
 * {@code auto} (own calls, else inputs' one hop further), {@code append} (own and inputs'),
 * {@code pass_through} (inputs' only), {@code none}.
 */
public final class Lineage {
    public static final int MAX_ENVELOPE_GENERATION = 16;
    public static final String ASSURANCE_ASSERTED = "asserted";

    private static final String[] OPTIONAL_STRINGS = {
        "enforcementMode", "invokedAt", "sourceStep", "sourceNodeRunId", "promptAlias",
    };
    private static final JsonNodeFactory F = JsonNodeFactory.instance;

    private Lineage() {}

    private static String text(JsonNode node, String key) {
        JsonNode v = node == null ? null : node.get(key);
        if (v == null || !v.isTextual()) return null;
        String s = v.asText().trim();
        return s.isEmpty() ? null : s;
    }

    /** A {@code resourceSnapshot} with exactly the contract's keys, or null without an id. */
    static ObjectNode snapshot(JsonNode raw, String kind) {
        if (raw == null || !raw.isObject()) return null;
        String id = text(raw, "id");
        if (id == null) return null;
        ObjectNode out = F.objectNode();
        out.put("kind", kind);
        out.put("id", id);
        JsonNode name = raw.get("nameAtWrite");
        out.put("nameAtWrite", name != null && name.isTextual() ? name.asText() : "");
        JsonNode version = raw.get("version");
        if (version != null) {
            if (version.canConvertToInt() && !version.isBoolean()) out.put("version", version.asInt());
            else if (version.isTextual() && !version.asText().trim().isEmpty()) {
                String v = version.asText().trim();
                if (v.matches("\\d+")) out.put("version", Integer.parseInt(v));
                else out.put("version", v);
            }
        }
        String coordinate = text(raw, "coordinate");
        if (coordinate != null) out.put("coordinate", coordinate);
        return out;
    }

    /** A contract-shaped contribution, or null when it names no call. */
    public static ObjectNode normalizeContribution(JsonNode raw) {
        if (raw == null || !raw.isObject()) return null;
        String invocationId = text(raw, "invocationId");
        if (invocationId == null) invocationId = text(raw, "invocation_id");
        ObjectNode model = snapshot(raw.get("model"), "model");
        if (invocationId == null || model == null) return null;
        ObjectNode out = F.objectNode();
        String role = text(raw, "role");
        out.put("role", role == null ? "generation" : role);
        out.put("invocationId", invocationId);
        out.set("model", model);
        out.put("assurance", ASSURANCE_ASSERTED);
        ObjectNode prompt = snapshot(raw.get("prompt"), "prompt");
        if (prompt != null) out.set("prompt", prompt);
        for (String key : OPTIONAL_STRINGS) {
            String v = text(raw, key);
            if (v != null) out.put(key, v);
        }
        JsonNode hops = raw.get("hops");
        if (hops != null && hops.canConvertToInt() && hops.asInt() >= 0) out.put("hops", hops.asInt());
        JsonNode attestation = raw.get("attestation");
        if (attestation != null && attestation.isObject()
                && text(attestation, "scheme") != null && text(attestation, "signature") != null) {
            out.set("attestation", attestation.deepCopy());
            out.put("assurance", "attested".equals(text(raw, "assurance")) ? "attested" : ASSURANCE_ASSERTED);
        }
        return out;
    }

    /**
     * A contribution from a Models service result: its {@code generation} snapshot, or
     * (for a result that predates it) {@code provider}/{@code diagnostics} identities only.
     */
    public static ObjectNode contributionFromResult(JsonNode result, String role, String promptId, String promptAlias) {
        if (result == null || !result.isObject()) return null;
        JsonNode generation = result.get("generation");
        if (generation != null && generation.isObject()) {
            ObjectNode raw = generation.deepCopy();
            raw.put("role", role);
            ObjectNode c = normalizeContribution(raw);
            if (c != null) {
                if (promptAlias != null && !promptAlias.isEmpty() && c.has("prompt")) c.put("promptAlias", promptAlias);
                c.put("hops", 0);
                return c;
            }
        }
        JsonNode provider = result.get("provider");
        JsonNode diagnostics = result.get("diagnostics");
        String invocationId = text(diagnostics, "invocationId");
        String providerId = text(provider, "id");
        if (providerId == null) providerId = text(provider, "providerId");
        String modelId = text(provider, "modelId");
        if (modelId == null) modelId = text(provider, "providerModelId");
        if (invocationId == null || modelId == null) return null;
        ObjectNode raw = F.objectNode();
        raw.put("role", role);
        raw.put("invocationId", invocationId);
        ObjectNode model = raw.putObject("model");
        model.put("id", modelId);
        model.put("coordinate", providerId == null ? modelId : providerId + "/" + modelId);
        String enforcement = text(diagnostics, "enforcementMode");
        if (enforcement != null) raw.put("enforcementMode", enforcement);
        raw.put("hops", 0);
        if (promptId != null && !promptId.isEmpty()) {
            ObjectNode prompt = raw.putObject("prompt");
            prompt.put("id", promptId);
            JsonNode version = diagnostics == null ? null : diagnostics.get("promptVersion");
            if (version != null) prompt.set("version", version);
        }
        ObjectNode c = normalizeContribution(raw);
        if (c != null && promptAlias != null && !promptAlias.isEmpty() && c.has("prompt")) c.put("promptAlias", promptAlias);
        return c;
    }

    /** The contributions carried on a node-IO envelope. */
    public static ArrayNode envelopeGeneration(JsonNode envelope) {
        ArrayNode out = F.arrayNode();
        JsonNode list = envelope == null ? null : envelope.get("generation");
        if (list != null && list.isArray()) {
            for (JsonNode item : list) {
                ObjectNode c = normalizeContribution(item);
                if (c != null) out.add(c);
            }
        }
        return out;
    }

    private static boolean addUnique(ArrayNode into, Set<String> seen, ObjectNode c) {
        if (!seen.add(c.get("invocationId").asText())) return false;
        into.add(c);
        return true;
    }

    /** Stamp {@code generation} / {@code generation_truncated} onto an output envelope. */
    public static void stamp(ObjectNode envelope, ArrayNode own, ArrayNode inherited,
                             boolean inheritedTruncated, String stepName, String nodeRunId, String policy) {
        String p = policy == null ? "auto" : policy;
        if (!p.equals("auto") && !p.equals("append") && !p.equals("pass_through") && !p.equals("none")) p = "auto";
        if (p.equals("none")) return;

        ArrayNode mine = F.arrayNode();
        Set<String> seenOwn = new HashSet<>();
        for (JsonNode item : own) {
            ObjectNode c = normalizeContribution(item);
            if (c == null) continue;
            c.put("hops", 0);
            if (stepName != null && !stepName.isEmpty()) c.put("sourceStep", stepName);
            if (nodeRunId != null && !nodeRunId.isEmpty()) c.put("sourceNodeRunId", nodeRunId);
            addUnique(mine, seenOwn, c);
        }

        ArrayNode records = F.arrayNode();
        boolean truncated = false;
        Set<String> seen = new HashSet<>();
        boolean useInherited = p.equals("pass_through") || p.equals("append") || (p.equals("auto") && mine.isEmpty());
        if (p.equals("append") || (p.equals("auto") && !mine.isEmpty())) {
            for (JsonNode c : mine) addUnique(records, seen, (ObjectNode) c);
        }
        if (useInherited) {
            truncated = inheritedTruncated;
            for (JsonNode item : inherited) {
                ObjectNode c = normalizeContribution(item);
                if (c == null) continue;
                c.put("hops", c.path("hops").asInt(0) + 1);
                addUnique(records, seen, c);
            }
        }
        if (records.size() > MAX_ENVELOPE_GENERATION) {
            while (records.size() > MAX_ENVELOPE_GENERATION) records.remove(records.size() - 1);
            truncated = true;
        }
        if (!records.isEmpty()) envelope.set("generation", records);
        if (truncated) envelope.put("generation_truncated", true);
    }

    /** {@code auto} policy overload. */
    public static void stamp(ObjectNode envelope, ArrayNode own, ArrayNode inherited,
                             boolean inheritedTruncated, String stepName, String nodeRunId) {
        stamp(envelope, own, inherited, inheritedTruncated, stepName, nodeRunId, "auto");
    }
}
