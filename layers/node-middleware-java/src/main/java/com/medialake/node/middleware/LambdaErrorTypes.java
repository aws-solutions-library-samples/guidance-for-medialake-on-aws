package com.medialake.node.middleware;

/**
 * Factory mapping a {@link NodeError.Kind} to the concrete top-level exception
 * whose class name is the taxonomy wire name. See the individual
 * {@code Node*Error} classes for why the name matters (Step Functions
 * {@code ErrorEquals} matching).
 */
public final class LambdaErrorTypes {

    private LambdaErrorTypes() {}

    public static RuntimeException of(NodeError.Kind kind, String message) {
        switch (kind) {
            case THROTTLED: return new NodeThrottledError(message);
            case TRANSIENT: return new NodeTransientError(message);
            case PERMANENT: return new NodePermanentError(message);
            case TIMEOUT: return new NodeTimeoutError(message);
            case CONTRACT: return new NodeContractError(message);
            case CREDENTIAL: return new NodeCredentialError(message);
            case EXECUTION:
            default: return new NodeExecutionError(message);
        }
    }
}
