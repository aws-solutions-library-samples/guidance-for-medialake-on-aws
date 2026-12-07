package com.medialake.node.middleware;

/**
 * Deterministic input/output contract violation — never retried.
 *
 * <p>Top-level so the AWS Lambda Java runtime serialises {@code errorType} as a
 * name a Step Functions {@code Retry}/{@code Catch} {@code ErrorEquals} block
 * can reference. The runtime reports the class's binary name
 * ({@code com.medialake.node.middleware.NodeContractError}); the ASL generator
 * emits the matching fully-qualified string (verified live before deploy).
 */
public final class NodeContractError extends RuntimeException {
    public NodeContractError(String message) { super(message); }
}
