package com.medialake.node.middleware;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertNotEquals;
import static org.junit.jupiter.api.Assertions.assertTrue;

import com.fasterxml.jackson.databind.node.JsonNodeFactory;
import com.fasterxml.jackson.databind.node.ObjectNode;
import org.junit.jupiter.api.Test;

/** EventsV2 transport selection and NodeRun group/dedup keys (parity with Python/JS/Rust). */
class EventsV2Test {

    private static ObjectNode envelope(String detailType, String run) {
        ObjectNode env = JsonNodeFactory.instance.objectNode();
        env.put("source", "media-lake.pipelines");
        env.put("detail-type", detailType);
        ObjectNode detail = env.putObject("detail");
        detail.put("tenant_id", "t-1");
        detail.put("pipeline_run_id", run);
        detail.put("node_run_id", "nr-1");
        return env;
    }

    @Test
    void onlyAV2ArnSelectsEventsV2() {
        String arn = "arn:aws:events:us-east-1:123456789012:event-busv2/bus/abcdefghijklmnopqrstuvwxy";
        assertEquals(arn, NodeHandler.v2BusArn(arn));
        assertEquals("", NodeHandler.v2BusArn("arn:aws:events:us-east-1:1:event-bus/x"));
        assertEquals("", NodeHandler.v2BusArn(null));
    }

    @Test
    void groupsByPipelineRun() {
        String[] meta = NodeHandler.v2SystemMetadata(envelope("NodeRunStarted", "pr-1"));
        assertEquals("t-1:pipeline_run:pr-1", meta[0]);
        assertEquals(64, meta[1].length());
    }

    @Test
    void dedupBindsTheDetailType() {
        String a = NodeHandler.v2SystemMetadata(envelope("NodeRunStarted", "pr-1"))[1];
        String b = NodeHandler.v2SystemMetadata(envelope("NodeRunCompleted", "pr-1"))[1];
        assertNotEquals(a, b);
        assertEquals(a, NodeHandler.v2SystemMetadata(envelope("NodeRunStarted", "pr-1"))[1]);
    }

    @Test
    void longGroupsAreBounded() {
        String group = NodeHandler.v2SystemMetadata(envelope("NodeRunStarted", "x".repeat(300)))[0];
        assertTrue(group.length() <= 128);
        assertTrue(group.startsWith("t-1:pipeline_run:h:"));
    }

    @Test
    void parityWithTheOtherMiddlewares() {
        // Same input as the Python/JS/Rust tests: the dedup key must be identical.
        String expected = sha256("media-lake.pipelines|NodeRunStarted|nr-1");
        assertEquals(expected, NodeHandler.v2SystemMetadata(envelope("NodeRunStarted", "pr-1"))[1]);
    }

    private static String sha256(String s) {
        try {
            byte[] d = java.security.MessageDigest.getInstance("SHA-256")
                    .digest(s.getBytes(java.nio.charset.StandardCharsets.UTF_8));
            StringBuilder h = new StringBuilder();
            for (byte x : d) h.append(String.format("%02x", x));
            return h.toString();
        } catch (Exception e) {
            throw new IllegalStateException(e);
        }
    }
}
