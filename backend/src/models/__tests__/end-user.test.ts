import { afterEach, describe, expect, it, vi } from 'vitest';
import { END_USER_FIELD, endUserFields, endUserId } from '../domain/end-user.js';
import type { ResolvedModel } from '../domain/models.js';

describe('endUserId', () => {
    it('is stable, prefixed and never the raw id', () => {
        const a = endUserId('tenant-1', 'user-1', '');
        expect(a).toMatch(/^mlu_[0-9a-f]{32}$/);
        expect(endUserId('tenant-1', 'user-1', '')).toBe(a);
        expect(a).not.toContain('user-1');
    });

    it('differs per tenant and per salt', () => {
        expect(endUserId('t1', 'u', '')).not.toBe(endUserId('t2', 'u', ''));
        expect(endUserId('t1', 'u', 's1')).not.toBe(endUserId('t1', 'u', 's2'));
    });

    it('is null without a user', () => {
        expect(endUserId('t1', '')).toBeNull();
        expect(endUserId('t1', undefined)).toBeNull();
    });
});

describe('endUserFields', () => {
    it("uses each provider's own field per surface", () => {
        expect(Object.keys(endUserFields('meta', 'images', 't', 'u'))).toEqual(['user']);
        expect(Object.keys(endUserFields('meta', 'responses', 't', 'u'))).toEqual([
            'safety_identifier',
        ]);
        expect(Object.keys(endUserFields('meta', 'chat', 't', 'u'))).toEqual(['safety_identifier']);
        expect(Object.keys(endUserFields('fireworks', 'chat', 't', 'u'))).toEqual(['user']);
    });

    it('sends nothing to a provider that does not declare support', () => {
        for (const p of ['bedrock', 'fal', 'higgsfield', 'elevenlabs', 'audioshake', 'custom']) {
            expect(END_USER_FIELD[p]).toBeUndefined();
            expect(endUserFields(p, 'chat', 't', 'u')).toEqual({});
        }
    });
});

describe('chat requests carry the field', () => {
    afterEach(() => vi.unstubAllGlobals());

    it('adds safety_identifier to a Meta chat completion body', async () => {
        const bodies: Record<string, unknown>[] = [];
        vi.stubGlobal(
            'fetch',
            vi.fn(async (_url: unknown, init?: RequestInit) => {
                bodies.push(JSON.parse(String(init?.body)));
                return new Response(
                    JSON.stringify({
                        id: 'x',
                        object: 'chat.completion',
                        created: 1,
                        model: 'muse-spark-1.3',
                        choices: [
                            {
                                index: 0,
                                message: { role: 'assistant', content: 'hi' },
                                finish_reason: 'stop',
                            },
                        ],
                        usage: { prompt_tokens: 1, completion_tokens: 1, total_tokens: 2 },
                    }),
                    { status: 200, headers: { 'content-type': 'application/json' } },
                );
            }),
        );
        const { toAiSdkModel } = await import('../infra/provider-adapters.js');
        const { generateText } = await import('ai');
        const model = toAiSdkModel(
            { providerId: 'meta', providerModelId: 'muse-spark-1.3' } as ResolvedModel,
            { apiKey: 'k' },
            { tenantId: 't-1', userId: 'u-1' },
        );
        await generateText({ model, prompt: 'hello' });
        expect(bodies[0].safety_identifier).toBe(endUserId('t-1', 'u-1'));
        expect(JSON.stringify(bodies[0])).not.toContain('u-1');
    });
});
