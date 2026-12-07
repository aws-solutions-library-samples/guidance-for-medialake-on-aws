/**
 * Token counts as the PROVIDER reported them, from an AI SDK `LanguageModelUsage`.
 *
 * The SDK's normalized `inputTokens` is not what this service bills on. From AI SDK 5
 * on it is the TOTAL input — for Amazon Bedrock that is uncached + cache-read +
 * cache-write — while the cost calculator prices uncached input at the input rate and
 * the cache tokens at their own rates. Taking the normalized total would bill every
 * cached token twice. The provider-native usage object (`usage.raw`) carries exactly
 * what the provider said, which is also what AI SDK 4 reported as
 * `promptTokens` / `completionTokens`:
 *
 * - Bedrock Converse: `inputTokens` (uncached only), `outputTokens`,
 *   `cacheReadInputTokens`, `cacheWriteInputTokens`;
 * - OpenAI-compatible Chat Completions: `prompt_tokens` (the provider's own input
 *   figure), `completion_tokens`.
 *
 * Counts the provider did not report stay `undefined`: an absent count means the
 * amount is unknown, never zero.
 */

/** The fields this service reads; matches the SDK's `LanguageModelUsage`. */
export interface SdkUsage {
    inputTokens?: number | undefined;
    outputTokens?: number | undefined;
    totalTokens?: number | undefined;
    inputTokenDetails?: { noCacheTokens?: number | undefined } | undefined;
    raw?: unknown;
}

export interface ProviderTokenCounts {
    promptTokens?: number;
    completionTokens?: number;
    totalTokens?: number;
    cacheReadTokens?: number;
    cacheWriteTokens?: number;
}

function count(value: unknown): number | undefined {
    return typeof value === 'number' && Number.isFinite(value) && value >= 0 ? value : undefined;
}

function defined<T extends object>(value: T): T {
    return Object.fromEntries(Object.entries(value).filter(([, v]) => v !== undefined)) as T;
}

/** The provider's own token counts for one call. */
export function providerTokenCounts(usage: SdkUsage | undefined | null): ProviderTokenCounts {
    if (!usage) return {};
    const raw = (usage.raw && typeof usage.raw === 'object' ? usage.raw : {}) as Record<
        string,
        unknown
    >;

    // Bedrock Converse.
    if (count(raw.inputTokens) !== undefined || count(raw.outputTokens) !== undefined) {
        return defined({
            promptTokens: count(raw.inputTokens),
            completionTokens: count(raw.outputTokens),
            totalTokens: count(raw.totalTokens),
            cacheReadTokens: count(raw.cacheReadInputTokens),
            cacheWriteTokens: count(raw.cacheWriteInputTokens),
        });
    }
    // OpenAI-compatible Chat Completions.
    if (count(raw.prompt_tokens) !== undefined || count(raw.completion_tokens) !== undefined) {
        return defined({
            promptTokens: count(raw.prompt_tokens),
            completionTokens: count(raw.completion_tokens),
            totalTokens: count(raw.total_tokens),
        });
    }
    // A provider that gave no raw usage: the normalized counts, uncached input first.
    return defined({
        promptTokens: count(usage.inputTokenDetails?.noCacheTokens) ?? count(usage.inputTokens),
        completionTokens: count(usage.outputTokens),
        totalTokens: count(usage.totalTokens),
    });
}
