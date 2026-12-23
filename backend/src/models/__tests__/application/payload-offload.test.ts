/**
 * Oversized execution payloads leave the event and go to S3.
 */
import { afterEach, describe, expect, it, vi } from 'vitest';
import {
    _setS3Client,
    offloadIfOversized,
    PAYLOAD_INLINE_BUDGET_BYTES,
    payloadKey,
} from '../../application/payload-offload.js';

const big = 'x'.repeat(PAYLOAD_INLINE_BUDGET_BYTES + 10);
const attribution = {
    promptId: 'p-1',
    promptVersion: '1.0.0',
    compiledPrompt: { messages: [{ role: 'user', parts: [{ type: 'text', text: big }] }], estimatedTokens: 1, hash: 'h' },
    promptVariables: { topic: 'cats' },
    contentDigest: 'sha256:abc',
};

afterEach(() => {
    _setS3Client(null);
    delete process.env.RUNTIME_DATA_BUCKET;
});

describe('offloadIfOversized', () => {
    it('leaves a small payload inline and untouched', async () => {
        const small = { ...attribution, compiledPrompt: { messages: [], estimatedTokens: 0, hash: 'h' } };
        expect(await offloadIfOversized(small, { tenantId: 't', invocationId: 'i' })).toBe(small);
    });

    it('writes an oversized payload under the executions prefix and points at it', async () => {
        const send = vi.fn(async (_command: { input: Record<string, unknown> }) => ({}));
        _setS3Client({ send } as never);
        const out = await offloadIfOversized(attribution, { tenantId: 't-1', invocationId: 'inv-1', bucket: 'payloads' });

        expect(out).toEqual({
            promptId: 'p-1',
            promptVersion: '1.0.0',
            contentDigest: 'sha256:abc',
            payloadRef: 's3://payloads/prompts/t-1/p-1/inv-1.json',
        });
        const input = send.mock.calls[0]![0].input;
        expect(input.Bucket).toBe('payloads');
        expect(input.Key).toBe(payloadKey('t-1', 'p-1', 'inv-1'));
        const body = JSON.parse(input.Body as string);
        expect(body.variables).toEqual({ topic: 'cats' });
        expect(body.compiledPrompt.messages[0].parts[0].text).toHaveLength(big.length);
    });

    it('records the hash only, and says so, when no bucket is configured', async () => {
        const out = await offloadIfOversized(attribution, { tenantId: 't-1', invocationId: 'inv-1' });
        expect(out).toEqual({
            promptId: 'p-1',
            promptVersion: '1.0.0',
            contentDigest: 'sha256:abc',
            payloadTruncated: true,
        });
    });
});
