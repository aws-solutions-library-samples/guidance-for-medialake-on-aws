package com.medialake.node.echo;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.JsonNodeFactory;
import com.fasterxml.jackson.databind.node.ObjectNode;
import com.medialake.node.middleware.CanonicalJson;
import com.medialake.node.middleware.NodeContext;
import com.medialake.node.middleware.NodeError;
import com.medialake.node.middleware.NodeHandler;
import com.medialake.node.middleware.NodeInput;
import com.medialake.node.middleware.NodeOutput;

/**
 * Reference Java pipeline node — {@code echo-java}.
 *
 * <p>Extends the middleware {@link NodeHandler}, which runs the full lifecycle
 * (read input.json, emit NodeRunStarted, call {@link #handle}, write
 * output.json/metadata.json, emit NodeRunCompleted, return the SFN pointer).
 * The node author writes only {@link #handle}.
 *
 * <p>Lambda handler string: {@code com.medialake.node.echo.Handler::handleRequest}.
 */
public final class Handler extends NodeHandler {

    private static final JsonNodeFactory F = JsonNodeFactory.instance;

    @Override
    protected NodeOutput handle(NodeContext ctx, NodeInput input) throws NodeError {
        // Exercise the error taxonomy: reject non-object input data.
        if (input.data.isTextual()) {
            throw NodeError.contract("echo-java expects object input data");
        }
        ObjectNode data = F.objectNode();
        data.set("echo", input.data);
        data.put("inputDigest", CanonicalJson.sha256Digest(input.data));
        ObjectNode node = F.objectNode();
        node.put("type", ctx.nodeType);
        node.put("alias", ctx.nodeAlias);
        data.set("node", node);
        return new NodeOutput(data, "success");
    }
}
