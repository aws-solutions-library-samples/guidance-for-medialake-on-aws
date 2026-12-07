package com.medialake.node.middleware;

/** Credential/secret resolution or authorization failure — never retried. */
public final class NodeCredentialError extends RuntimeException {
    public NodeCredentialError(String message) { super(message); }
}
