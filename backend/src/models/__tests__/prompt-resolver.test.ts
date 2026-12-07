/**
 * Unit tests for infra/prompt-resolver.ts — Prompt Service v2 integration.
 *
 * Covers: full CompileResult passthrough, `slots` (not `variables`) on the wire,
 * alias/version selection, error-envelope mapping, and missing endpoint.
 *
 */

import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import type { PromptRef } from '../domain/models.js';
import type { CompileResult } from '../domain/prompt-ir.js';

// ── Mocks ─────────────────────────────────────────────────────────────

// Mock SigV4 signer to pass through headers
vi.mock('@smithy/signature-v4', () => ({
    SignatureV4: class {
        async sign(request: { headers: Record<string, string> }) {
            return { headers: { ...request.headers, Authorization: 'AWS4-HMAC-SHA256 signed' } };
        }
    },
}));

vi.mock('@aws-crypto/sha256-js', () => ({
    Sha256: class {},
}));

vi.mock('@aws-sdk/credential-provider-node', () => ({
    defaultProvider: () => async () => ({
        accessKeyId: 'test',
        secretAccessKey: 'test',
    }),
}));

const mockFetch = vi.fn();
vi.stubGlobal('fetch', mockFetch);

// ── Imports (after mocks) ─────────────────────────────────────────────

const { resolvePrompt, PromptNotFoundError, PromptSlotError } = await import(
    '../infra/prompt-resolver.js'
);

// ── Helpers ───────────────────────────────────────────────────────────

function makePromptRef(overrides: Partial<PromptRef> = {}): PromptRef {
    return {
        type: 'prompt_service',
        promptRef: { promptId: 'p_content_summarizer', alias: 'production' },
        slots: { content: 'Some text', maxWords: 200 },
        ...overrides,
    };
}

/**
 * A minimal compile body — deliberately missing every optional field, to prove
 * the resolver normalizes rather than handing `undefined` downstream. The Prompt
 * Service serializes with `exclude_none=True`, so this is the real shape a simple
 * prompt produces, not a contrived one.
 */
function minimalCompileBody() {
    return {
        promptId: 'p_content_summarizer',
        version: 3,
        category: 'chat',
        ir: {
            messages: [
                { role: 'system', parts: [{ type: 'text', text: 'You are a summarizer.' }] },
                { role: 'user', parts: [{ type: 'text', text: 'Summarize: Some text' }] },
            ],
        },
    };
}

/** Read the JSON body the resolver posted. */
function sentBody(): Record<string, unknown> {
    const init = mockFetch.mock.calls[0][1] as { body: string };
    return JSON.parse(init.body) as Record<string, unknown>;
}

/** Wrap in the `{ data, meta }` envelope `shared_utilities.json_response` emits. */
function ok(data: unknown) {
    return {
        ok: true,
        status: 200,
        json: async () => ({ data, meta: { timestamp: '2026-07-30T00:00:00Z' } }),
    };
}

/** Build the error envelope `_build_error_body` emits. */
function fail(status: number, code: string, message: string, details?: unknown) {
    return {
        ok: false,
        status,
        statusText: 'Error',
        json: async () => ({
            error: { code, message, ...(details ? { details } : {}) },
            meta: { timestamp: '2026-07-30T00:00:00Z' },
        }),
    };
}

// ── Tests ─────────────────────────────────────────────────────────────

describe('resolvePrompt', () => {
    const originalEnv = process.env;

    beforeEach(() => {
        vi.clearAllMocks();
        process.env = {
            ...originalEnv,
            PLATFORM_API_BASE_URL: 'https://prompt.example.com/v1',
            AWS_REGION: 'us-east-1',
        };
    });

    afterEach(() => {
        process.env = originalEnv;
    });

    it('returns the whole CompileResult, not just its messages', async () => {
        const body = {
            ...minimalCompileBody(),
            capabilityRequirements: { needsRoles: true, needsMultimodal: true },
            outputContract: {
                jsonSchema: { type: 'object' },
                enforcementMode: 'native_structured_output',
                onUnsupported: 'degrade_to_prompt_instruction',
                passCount: 1,
            },
            resolvedOutputSchema: { type: 'object', properties: { summary: { type: 'string' } } },
            redactedSlots: ['content'],
        };
        mockFetch.mockResolvedValue(ok(body));

        const result: CompileResult = await resolvePrompt(makePromptRef());

        // The gates need `capabilityRequirements`, the executor needs
        // `resolvedOutputSchema`, and the event needs `version` — v1 returned a
        // bare message array and every one of those was unreachable.
        expect(result.promptId).toBe('p_content_summarizer');
        expect(result.version).toBe(3);
        expect(result.capabilityRequirements.needsRoles).toBe(true);
        expect(result.outputContract?.enforcementMode).toBe('native_structured_output');
        expect(result.resolvedOutputSchema).toEqual(body.resolvedOutputSchema);
        expect(result.redactedSlots).toEqual(['content']);
        expect(result.ir.messages).toHaveLength(2);
    });

    it('normalizes absent optional fields so downstream reads are total', async () => {
        mockFetch.mockResolvedValue(ok(minimalCompileBody()));

        const result = await resolvePrompt(makePromptRef());

        expect(result.capabilityRequirements.needsToolUse).toBe(false);
        expect(result.outputContract).toBeNull();
        expect(result.awaitingBindings).toEqual([]);
        expect(result.toolDefinitions).toEqual([]);
        expect(result.ir.entityAnchors).toEqual([]);
        expect(result.ir.estimatedTokens).toBe(0);
        expect(result.invocationContext.invocationMode).toBe('single_shot');
        expect(result.invocationContext.historyPolicy.kind).toBe('none');
    });

    it('sends slots, never variables', async () => {
        mockFetch.mockResolvedValue(ok(minimalCompileBody()));

        await resolvePrompt(makePromptRef());

        const body = sentBody();
        expect(body.slots).toEqual({ content: 'Some text', maxWords: 200 });
        // Template variables are frozen into the stored version at import time;
        // sending them at render time would be a category error.
        expect(body).not.toHaveProperty('variables');
    });

    it('posts to the compile route for the prompt id', async () => {
        mockFetch.mockResolvedValue(ok(minimalCompileBody()));

        await resolvePrompt(makePromptRef());

        const url = mockFetch.mock.calls[0][0] as string;
        expect(url).toContain('/v1/prompts/p_content_summarizer/compile');
    });

    it('sends alias when given an alias', async () => {
        mockFetch.mockResolvedValue(ok(minimalCompileBody()));

        await resolvePrompt(makePromptRef());

        const body = sentBody();
        expect(body.alias).toBe('production');
        expect(body).not.toHaveProperty('version');
    });

    it('sends version when given a pinned version', async () => {
        mockFetch.mockResolvedValue(ok(minimalCompileBody()));

        await resolvePrompt(
            makePromptRef({ promptRef: { promptId: 'p_content_summarizer', version: 7 } }),
        );

        const body = sentBody();
        expect(body.version).toBe(7);
        expect(body).not.toHaveProperty('alias');
    });

    it('omits both when neither alias nor version was given', async () => {
        mockFetch.mockResolvedValue(ok(minimalCompileBody()));

        await resolvePrompt(makePromptRef({ promptRef: { promptId: 'p_content_summarizer' } }));

        const body = sentBody();
        expect(body).not.toHaveProperty('alias');
        expect(body).not.toHaveProperty('version');
    });

    it('sends history only when the caller supplied turns', async () => {
        mockFetch.mockResolvedValue(ok(minimalCompileBody()));

        await resolvePrompt(makePromptRef({ history: [{ role: 'user', text: 'earlier' }] }));

        expect(sentBody().history).toEqual([{ role: 'user', text: 'earlier' }]);

        mockFetch.mockClear();
        mockFetch.mockResolvedValue(ok(minimalCompileBody()));
        await resolvePrompt(makePromptRef());
        expect(sentBody()).not.toHaveProperty('history');
    });

    it('forwards the tenant id when one is supplied', async () => {
        mockFetch.mockResolvedValue(ok(minimalCompileBody()));

        await resolvePrompt(makePromptRef(), 't-abc');

        const init = mockFetch.mock.calls[0][1] as { headers: Record<string, string> };
        expect(init.headers['X-Tenant-ID']).toBe('t-abc');
        expect(init.headers['X-Source-Service']).toBe('models-api');
    });

    it('throws PromptNotFoundError on 404', async () => {
        mockFetch.mockResolvedValue(fail(404, 'PROMPTS-001', 'Prompt not found'));

        await expect(resolvePrompt(makePromptRef())).rejects.toThrow(PromptNotFoundError);
    });

    it('throws PromptSlotError on 422 and carries the prompt error code', async () => {
        mockFetch.mockResolvedValue(
            fail(422, 'PROMPTS-011', 'Missing required slot: maxWords', {
                missing: ['maxWords'],
            }),
        );

        // The message must come from `error.message`, not the top level: v1 read
        // the wrong envelope depth, so every prompt failure surfaced as generic
        // fallback text and the author never learned which slot was wrong.
        await expect(resolvePrompt(makePromptRef())).rejects.toThrow(
            'Missing required slot: maxWords',
        );

        try {
            await resolvePrompt(makePromptRef());
            expect.unreachable('should have thrown');
        } catch (error) {
            expect(error).toBeInstanceOf(PromptSlotError);
            const slotError = error as InstanceType<typeof PromptSlotError>;
            expect(slotError.promptErrorCode).toBe('PROMPTS-011');
            expect(slotError.details).toEqual({ missing: ['maxWords'] });
        }
    });

    it('throws PromptSlotError on 400', async () => {
        mockFetch.mockResolvedValue(fail(400, 'PROMPTS-019', 'Slot-owned field'));

        await expect(resolvePrompt(makePromptRef())).rejects.toThrow(PromptSlotError);
    });

    it('throws when PLATFORM_API_BASE_URL is not set', async () => {
        delete process.env.PLATFORM_API_BASE_URL;

        await expect(resolvePrompt(makePromptRef())).rejects.toThrow(
            'PLATFORM_API_BASE_URL environment variable is not set',
        );
    });

    it('throws a generic error on unexpected status codes', async () => {
        mockFetch.mockResolvedValue(fail(500, 'INTERNAL_ERROR', 'Something went wrong'));

        await expect(resolvePrompt(makePromptRef())).rejects.toThrow(
            /Prompt Service error compiling 'p_content_summarizer' \(production\): 500/,
        );
    });

    it('refuses a success body without the `{ data }` envelope', async () => {
        mockFetch.mockResolvedValue({
            ok: true,
            status: 200,
            json: async () => ({ messages: [{ role: 'user', content: 'bare' }] }),
        });

        await expect(resolvePrompt(makePromptRef())).rejects.toThrow(/returned no `data` envelope/);
    });

    it('bounds the compile call with a timeout and names the prompt when it fires', async () => {
        // An unbounded fetch held the invocation until the worker's own deadline.
        const timeout = new Error('The operation was aborted due to timeout');
        timeout.name = 'TimeoutError';
        mockFetch.mockRejectedValue(timeout);

        await expect(resolvePrompt(makePromptRef())).rejects.toThrow(
            /compile of 'p_content_summarizer' \(production\) failed: no response within 30000 ms/,
        );
        const init = mockFetch.mock.calls[0][1] as { signal?: AbortSignal };
        expect(init.signal).toBeInstanceOf(AbortSignal);
    });

    it('names the prompt on a transport failure', async () => {
        mockFetch.mockRejectedValue(new Error('ECONNRESET'));

        await expect(resolvePrompt(makePromptRef())).rejects.toThrow(
            /compile of 'p_content_summarizer' \(production\) failed: ECONNRESET/,
        );
    });

    it('survives an error body that is not JSON', async () => {
        mockFetch.mockResolvedValue({
            ok: false,
            status: 502,
            statusText: 'Bad Gateway',
            json: async () => {
                throw new Error('not json');
            },
        });

        // A load balancer returning an HTML error page must not turn into an
        // unhandled parse failure that hides the real status.
        await expect(resolvePrompt(makePromptRef())).rejects.toThrow(/502|Bad Gateway/);
    });
});
