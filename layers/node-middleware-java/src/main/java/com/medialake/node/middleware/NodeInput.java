package com.medialake.node.middleware;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.ArrayNode;
import com.fasterxml.jackson.databind.node.JsonNodeFactory;

/** The deserialised payload a handler receives (from input.json). */
public final class NodeInput {
    public JsonNode data = JsonNodeFactory.instance.nullNode();
    public String sourceInstanceId = "trigger";
    public String sourceHandle = "";
    public JsonNode artifacts = JsonNodeFactory.instance.nullNode();
    /** Prompt/model lineage the upstream envelope carried ({@code generation}); see {@link Lineage}. */
    public ArrayNode generation = JsonNodeFactory.instance.arrayNode();
    public boolean generationTruncated = false;
}
