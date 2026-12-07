package com.medialake.node.middleware;

/** Rate-limited/throttled downstream — retry with long backoff. */
public final class NodeThrottledError extends RuntimeException {
    public NodeThrottledError(String message) { super(message); }
}
