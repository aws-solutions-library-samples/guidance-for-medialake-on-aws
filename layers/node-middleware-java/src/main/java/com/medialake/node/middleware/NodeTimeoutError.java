package com.medialake.node.middleware;

/** Execution deadline exceeded — retryable. */
public final class NodeTimeoutError extends RuntimeException {
    public NodeTimeoutError(String message) { super(message); }
}
