package com.medialake.node.middleware;

/**
 * Contract error classes — the six-class wire taxonomy plus the
 * unclassified catch-all. The {@link #errorType()} name is what the Lambda
 * runtime serialises as {@code errorType} and what Step Functions
 * {@code Retry}/{@code Catch} {@code ErrorEquals} matches, so a Java node MUST
 * surface it exactly (via {@link #toLambdaException()}).
 *
 * <p>Mirrors {@code medialake_node_core.errors} and the Rust/TS twins.
 */
public final class NodeError extends RuntimeException {

    /** The taxonomy classes. */
    public enum Kind {
        THROTTLED("NodeThrottledError", true),
        TRANSIENT("NodeTransientError", true),
        PERMANENT("NodePermanentError", false),
        TIMEOUT("NodeTimeoutError", true),
        CONTRACT("NodeContractError", false),
        CREDENTIAL("NodeCredentialError", false),
        /** Unclassified catch-all — retryable, not one of the six contract classes. */
        EXECUTION("NodeExecutionError", true);

        public final String wireName;
        public final boolean retryable;

        Kind(String wireName, boolean retryable) {
            this.wireName = wireName;
            this.retryable = retryable;
        }
    }

    private final Kind kind;

    public NodeError(Kind kind, String message) {
        super(message);
        this.kind = kind;
    }

    public static NodeError throttled(String m) { return new NodeError(Kind.THROTTLED, m); }
    public static NodeError transient_(String m) { return new NodeError(Kind.TRANSIENT, m); }
    public static NodeError permanent(String m) { return new NodeError(Kind.PERMANENT, m); }
    public static NodeError timeout(String m) { return new NodeError(Kind.TIMEOUT, m); }
    public static NodeError contract(String m) { return new NodeError(Kind.CONTRACT, m); }
    public static NodeError credential(String m) { return new NodeError(Kind.CREDENTIAL, m); }
    public static NodeError execution(String m) { return new NodeError(Kind.EXECUTION, m); }

    public Kind kind() { return kind; }

    /** The wire {@code errorType} name Step Functions matches. */
    public String errorType() { return kind.wireName; }

    /** Whether the ASL retry contract treats this class as retryable. */
    public boolean retryable() { return kind.retryable; }

    /** Whether this is one of the six named contract classes (vs the catch-all). */
    public boolean classified() { return kind != Kind.EXECUTION; }

    /**
     * A RuntimeException whose simple class name equals {@link #errorType()}.
     * The Lambda Java runtime serialises the thrown exception's class name as
     * {@code errorType}, so throwing this makes Step Functions Retry/Catch
     * ErrorEquals match the taxonomy name — the Java analog of the Rust
     * Diagnostic conversion. A bare {@code NodeError} would serialise as
     * "NodeError", which no ErrorEquals block references.
     */
    public RuntimeException toLambdaException() {
        return LambdaErrorTypes.of(kind, getMessage());
    }

    /** The six contract class names in order (for tests/consumers). */
    public static final String[] CONTRACT_ERROR_CLASSES = {
        "NodeThrottledError", "NodeTransientError", "NodePermanentError",
        "NodeTimeoutError", "NodeContractError", "NodeCredentialError"
    };
}
