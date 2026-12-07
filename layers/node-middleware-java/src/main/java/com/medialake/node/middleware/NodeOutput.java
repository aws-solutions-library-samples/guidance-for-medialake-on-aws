package com.medialake.node.middleware;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.JsonNodeFactory;

/** The structured return value for a handler. */
public final class NodeOutput {
    public JsonNode data = JsonNodeFactory.instance.nullNode();
    /** Output routing handle (which downstream edge). */
    public String handle = "success";

    public NodeOutput() {}

    public NodeOutput(JsonNode data, String handle) {
        this.data = data;
        this.handle = handle;
    }

    public String handleOrStatus() {
        return (handle == null || handle.isEmpty()) ? "succeeded" : handle;
    }
}
