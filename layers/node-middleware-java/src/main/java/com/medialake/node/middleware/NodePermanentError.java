package com.medialake.node.middleware;

/** Deterministic business/input failure — never retried. */
public final class NodePermanentError extends RuntimeException {
    public NodePermanentError(String message) { super(message); }
}
