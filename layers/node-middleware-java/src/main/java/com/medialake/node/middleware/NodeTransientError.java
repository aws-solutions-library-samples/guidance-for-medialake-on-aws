package com.medialake.node.middleware;

/** Temporary infra/dependency failure — retry with standard params. */
public final class NodeTransientError extends RuntimeException {
    public NodeTransientError(String message) { super(message); }
}
