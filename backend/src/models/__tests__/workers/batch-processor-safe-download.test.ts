/**
 * Batch inference messages are caller JSON and may carry media parts by URL, so the
 * AI SDK must download them through the safe downloader, never its default fetch.
 *
 */

import { describe, expect, it, vi } from 'vitest';

const mockGenerateText = vi.fn();

vi.mock('ai', async (importOriginal) => ({
    ...(await importOriginal<typeof import('ai')>()),
    generateText: (...args: unknown[]) => mockGenerateText(...args),
}));
vi.mock('../../domain/catalog-resolver.js', () => ({
    resolveModelReference: vi.fn(async () => ({ credentials: undefined, metadata: {} })),
}));
vi.mock('../../infra/provider-adapters.js', () => ({ toAiSdkModel: vi.fn(() => ({})) }));

const { processBatchInference } = await import('../../workers/async-job-worker/batch-processor.js');
const { safeAiSdkDownload } = await import('../../infra/ai-sdk-download.js');

describe('processBatchInference media download', () => {
    it('passes safeAiSdkDownload as experimental_download for every input', async () => {
        mockGenerateText.mockResolvedValue({ text: 'ok', usage: { inputTokens: 1, outputTokens: 1 } });

        await processBatchInference({
            jobId: 'job-1',
            tenantId: 't',
            userId: 'u',
            logicalModelId: 'm',
            provider: 'bedrock',
            providerModelId: 'anthropic.claude-3-haiku',
            region: 'us-east-1',
            requestPayload: {
                inputs: [
                    {
                        messages: [
                            {
                                role: 'user',
                                content: [{ type: 'image', image: 'https://10.0.0.1/secret.png' }],
                            },
                        ],
                    },
                    { messages: [{ role: 'user', content: 'hi' }] },
                ],
            },
        } as never);

        expect(mockGenerateText).toHaveBeenCalledTimes(2);
        for (const [args] of mockGenerateText.mock.calls) {
            expect(args).toMatchObject({ experimental_download: safeAiSdkDownload });
        }
    });
});
