package com.medialake.node.middleware;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertNull;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.JsonNodeFactory;
import com.fasterxml.jackson.databind.node.ObjectNode;
import org.junit.jupiter.api.Test;

/**
 * {@code NodeContext.recordModelInvocation*} → {@code NodeRunCompleted.model_invocations}.
 *
 * Parity with the Python/JS middleware: contributions in the provenance contract's
 * shape, a record naming no call is dropped, and the field is omitted when nothing
 * was recorded.
 */
class ModelInvocationTest {

    private static JsonNode completed(NodeContext ctx) {
        return Events.nodeRunCompleted(
                        ctx, "nr-1", JsonNodeFactory.instance.objectNode(), "succeeded",
                        null, "2026-09-01T00:00:01.000Z", 1, null, null, null)
                .get("detail");
    }

    @Test
    void recordedContributionsRideTheCompletedEvent() {
        NodeContext ctx = new NodeContext();
        ctx.nodeType = "analyze-video";
        ctx.recordModelInvocation(LineageTest.contribution("inv-1", 3));
        ObjectNode modelOnly = JsonNodeFactory.instance.objectNode();
        modelOnly.put("invocationId", "inv-2");
        modelOnly.putObject("model").put("id", "transcribe").put("coordinate", "aws/transcribe");
        ctx.recordModelInvocation(modelOnly);
        assertNull(ctx.recordModelInvocation(JsonNodeFactory.instance.objectNode()));

        JsonNode invocations = completed(ctx).get("model_invocations");
        assertEquals(2, invocations.size());
        assertEquals("p", invocations.get(0).get("prompt").get("id").asText());
        assertEquals(0, invocations.get(0).get("hops").asInt());
        assertEquals("inv-1", invocations.get(0).get("invocationId").asText());
        assertEquals("asserted", invocations.get(0).get("assurance").asText());
        assertFalse(invocations.get(1).has("prompt"));
        assertEquals("analyze-video", invocations.get(1).get("role").asText());
        assertEquals("aws/transcribe", invocations.get(1).get("model").get("coordinate").asText());
    }

    @Test
    void omittedWhenNothingRecorded() {
        assertFalse(completed(new NodeContext()).has("model_invocations"));
    }
}
