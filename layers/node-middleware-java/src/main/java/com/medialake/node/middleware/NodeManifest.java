package com.medialake.node.middleware;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import java.io.File;
import java.util.ArrayList;
import java.util.List;
import java.util.Set;

/**
 * The node's own {@code node-manifest.json}, as shipped beside its code (the build copies
 * it into the package root). Read once for the declarations that change runtime behaviour
 * — today {@code lineage.outputPolicy}. Absent manifest → defaults.
 * {@code NODE_LINEAGE_OUTPUT_POLICY} overrides. Parity with the Python/JS readers.
 */
public final class NodeManifest {
    public static final String MANIFEST_FILENAME = "node-manifest.json";
    public static final String POLICY_ENV = "NODE_LINEAGE_OUTPUT_POLICY";
    private static final Set<String> POLICIES = Set.of("auto", "append", "pass_through", "none");
    private static volatile JsonNode cached;

    private NodeManifest() {}

    private static List<File> candidates() {
        List<File> out = new ArrayList<>();
        for (String root : new String[] {
                System.getenv("NODE_MANIFEST_PATH"), System.getenv("LAMBDA_TASK_ROOT"), System.getProperty("user.dir")}) {
            if (root == null || root.isEmpty()) continue;
            File f = new File(root);
            out.add(f.getName().equals(MANIFEST_FILENAME) ? f : new File(f, MANIFEST_FILENAME));
        }
        return out;
    }

    /** The shipped manifest, or an empty object when none travels with this package. */
    public static JsonNode load() {
        JsonNode c = cached;
        if (c != null) return c;
        ObjectMapper mapper = new ObjectMapper();
        for (File f : candidates()) {
            try {
                if (f.isFile()) {
                    JsonNode node = mapper.readTree(f);
                    cached = node != null && node.isObject() ? node : mapper.createObjectNode();
                    return cached;
                }
            } catch (Exception ignored) {
                // try the next candidate
            }
        }
        cached = mapper.createObjectNode();
        return cached;
    }

    /** Test hook: forget the cached manifest. */
    static void reset() {
        cached = null;
    }

    /** {@code lineage.outputPolicy}: env override, manifest, else {@code auto}. */
    public static String lineageOutputPolicy() {
        String override = System.getenv(POLICY_ENV);
        if (override != null && POLICIES.contains(override.trim())) return override.trim();
        JsonNode policy = load().path("lineage").path("outputPolicy");
        return policy.isTextual() && POLICIES.contains(policy.asText()) ? policy.asText() : "auto";
    }
}
