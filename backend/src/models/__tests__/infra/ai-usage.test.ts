/**
 * The token counts this service bills on, read from an AI SDK 7 `LanguageModelUsage`.
 *
 * Since AI SDK 5 the normalized `inputTokens` is the TOTAL input, cache included, while
 * cache reads and writes are priced at their own rates. These tests pin that a cached
 * Bedrock prompt is not billed twice for the same tokens.
 */
import { describe, expect, it } from 'vitest';
import { providerTokenCounts } from '../../infra/ai-usage.js';

describe('providerTokenCounts', () => {
    it('bills a cached Bedrock prompt once: uncached input apart from cache read and write', () => {
        // What @ai-sdk/amazon-bedrock 5 returns for a Converse call that hit a cache
        // point: the normalized input is 100 + 2000 + 300.
        const counts = providerTokenCounts({
            inputTokens: 2400,
            outputTokens: 50,
            totalTokens: 2450,
            inputTokenDetails: { noCacheTokens: 100 },
            raw: {
                inputTokens: 100,
                outputTokens: 50,
                totalTokens: 2450,
                cacheReadInputTokens: 2000,
                cacheWriteInputTokens: 300,
            },
        });
        expect(counts).toEqual({
            promptTokens: 100,
            completionTokens: 50,
            totalTokens: 2450,
            cacheReadTokens: 2000,
            cacheWriteTokens: 300,
        });
    });

    it('records no cache usage when the provider reported none, rather than a measured zero', () => {
        const counts = providerTokenCounts({
            inputTokens: 10,
            outputTokens: 5,
            raw: { inputTokens: 10, outputTokens: 5 },
        });
        expect(counts).toEqual({ promptTokens: 10, completionTokens: 5 });
        expect(counts).not.toHaveProperty('cacheReadTokens');
    });

    it('reads an OpenAI-compatible provider from its own Chat Completions usage', () => {
        const counts = providerTokenCounts({
            inputTokens: 12,
            outputTokens: 6,
            raw: { prompt_tokens: 12, completion_tokens: 6, total_tokens: 18 },
        });
        expect(counts).toEqual({ promptTokens: 12, completionTokens: 6, totalTokens: 18 });
    });

    it('falls back to the normalized uncached input, never the cache-inclusive total', () => {
        const counts = providerTokenCounts({
            inputTokens: 2400,
            outputTokens: 50,
            inputTokenDetails: { noCacheTokens: 100 },
        });
        expect(counts.promptTokens).toBe(100);
        expect(counts.completionTokens).toBe(50);
    });

    it('leaves counts the provider did not report unknown, and ignores non-numbers', () => {
        expect(providerTokenCounts(undefined)).toEqual({});
        expect(providerTokenCounts({ raw: { inputTokens: 'lots', outputTokens: -1 } })).toEqual({});
    });
});
