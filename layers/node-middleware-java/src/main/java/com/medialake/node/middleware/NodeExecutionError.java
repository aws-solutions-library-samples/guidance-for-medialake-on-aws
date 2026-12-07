package com.medialake.node.middleware;

/** Unclassified catch-all — retryable, capped at the platform default (3). */
public final class NodeExecutionError extends RuntimeException {
    public NodeExecutionError(String message) { super(message); }
}
