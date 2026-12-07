/**
 * Classifying AWS SDK errors.
 *
 * Dispatches on the SDK's error name and the transport's 429 / retryable-throttle
 * markers rather than on message text, which is each service's own and not stable.
 */

/** Whether an AWS SDK failure is the service saying "not now" rather than "no". */
export function isThrottlingError(error: unknown): boolean {
    if (!(error instanceof Error)) return false;
    if (
        error.name === 'ThrottlingException' ||
        error.name === 'TooManyRequestsException' ||
        error.name === 'ServiceQuotaExceededException'
    ) {
        return true;
    }
    const meta = (error as { $metadata?: { httpStatusCode?: number } }).$metadata;
    if (meta?.httpStatusCode === 429) return true;
    const retryable = (error as { $retryable?: { throttling?: boolean } }).$retryable;
    return retryable?.throttling === true;
}

/**
 * Whether a provider refused a SYNCHRONOUS call for rate or quota — nothing ran, so
 * trying the same call later cannot bill twice.
 *
 * Deliberately narrower than {@link isThrottlingError}: it matches the provider's
 * own refusal (an HTTP 429, or the AWS throttling exception names) and NOT the SDK's
 * generic `$retryable.throttling` flag, which an S3 `SlowDown` while STORING a
 * result also sets — re-running a generation because its output upload was
 * throttled would pay for the generation again. AI SDK retry wrappers are unwrapped
 * to the error that caused them.
 */
export function isProviderThrottle(error: unknown): boolean {
    let current: unknown = error;
    for (let depth = 0; depth < 3 && current instanceof Error; depth += 1) {
        const named = current.name;
        if (
            named === 'ThrottlingException' ||
            named === 'TooManyRequestsException' ||
            named === 'ServiceQuotaExceededException'
        ) {
            return true;
        }
        const fields = current as {
            statusCode?: unknown;
            throttled?: unknown;
            $metadata?: { httpStatusCode?: number };
            lastError?: unknown;
        };
        if (fields.throttled === true) return true;
        if (fields.statusCode === 429 || fields.$metadata?.httpStatusCode === 429) return true;
        // AI SDK `RetryError` carries the provider error it gave up on.
        current = fields.lastError;
    }
    return false;
}

/** {@link isProviderThrottle} with the provider's `Retry-After`, or `null` when it is not one. */
export function providerThrottle(error: unknown): { retryAfterSeconds?: number } | null {
    if (!isProviderThrottle(error)) return null;
    const after = (error as { retryAfterSeconds?: unknown }).retryAfterSeconds;
    return typeof after === 'number' && after > 0 ? { retryAfterSeconds: after } : {};
}
