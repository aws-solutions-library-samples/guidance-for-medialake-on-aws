/**
 * Request-schema defaults that zod 4 would otherwise change silently.
 *
 * zod 4's `.default(value)` returns `value` as-is, without parsing it, so an object
 * defaulted to `{}` no longer receives its own fields' defaults. The schemas that rely
 * on that use `.prefault({})`, which parses like zod 3's `.default` did.
 */
import { describe, expect, it } from 'vitest';
import { CreateAliasSchema, CreateProviderSchema, InvokeRequestSchema } from '../../api/models.js';

describe('request schema defaults', () => {
    it('gives an alias without retryConfig the retry defaults, not an empty object', () => {
        const parsed = CreateAliasSchema.parse({
            aliasId: 'my-alias',
            displayName: 'My alias',
            capability: 'chat',
            routes: [{ target: { providerId: 'bedrock', providerModelId: 'm-1' } }],
        });
        expect(parsed.retryConfig).toEqual({
            maxRetries: 3,
            backoffMultiplier: 2,
            initialDelayMs: 1000,
        });
    });

    it('gives a provider without config autoSyncModels false, not an empty object', () => {
        const parsed = CreateProviderSchema.parse({
            displayName: 'P',
            type: 'bedrock',
        });
        expect(parsed.config).toEqual({ autoSyncModels: false });
    });

    it('accepts tool argument schemas and options as string-keyed records', () => {
        const result = InvokeRequestSchema.safeParse({
            model: 'm-1',
            input: {
                messages: [{ role: 'user', content: 'hi' }],
                tools: [{ name: 't', description: 'd', argumentsSchema: { type: 'object' } }],
            },
        });
        expect(result.success).toBe(true);
    });
});
