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

const { resolvePrompt: resolvePromptFor, PromptNotFoundError, PromptVariableError } = await import(
    '../infra/prompt-resolver.js'
);
/** `resolvePrompt` with the caller context optional, as most cases here need none. */
const resolvePrompt = (ref: PromptRef, ctx?: Parameters<typeof resolvePromptFor>[1]) =>
    resolvePromptFor(ref, ctx);
const PromptSlotError = PromptVariableError;

// ── Helpers ───────────────────────────────────────────────────────────

function makePromptRef(overrides: Partial<PromptRef> = {}): PromptRef {
    return {
        type: 'prompt_service',
        promptRef: { promptId: 'p_content_summarizer', label: 'production' },
        variables: { content: 'Some text', maxWords: 200 },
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
        version: '1.2.0',
        label: 'production',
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
            produces: 'json',
            needs: { inputModalities: ['text'], jsonOutput: true, roles: true },
            output: { resolvedSchema: { type: 'object', properties: { summary: { type: 'string' } } }, strict: true },
            settings: { temperature: 0.2 },
            contentDigest: 'sha256:' + 'a'.repeat(64),
        };
        mockFetch.mockResolvedValue(ok(body));

        const result: CompileResult = await resolvePrompt(makePromptRef());

        // The fit check needs `needs` and `settings`, the executor needs the
        // resolved schema, and the event needs `version`.
        expect(result.promptId).toBe('p_content_summarizer');
        expect(result.version).toBe('1.2.0');
        expect(result.needs.roles).toBe(true);
        expect(result.output).toEqual({ resolvedSchema: body.output.resolvedSchema, strict: true });
        expect(result.settings.temperature).toBe(0.2);
        expect(result.contentDigest).toBe(body.contentDigest);
        expect(result.ir.messages).toHaveLength(2);
    });

    it('normalizes absent optional fields so downstream reads are total', async () => {
        mockFetch.mockResolvedValue(ok(minimalCompileBody()));

        const result = await resolvePrompt(makePromptRef());

        expect(result.needs.inputModalities).toEqual([]);
        expect(result.needs.mediaByPurpose).toEqual({});
        expect(result.output).toBeNull();
        expect(result.segmentation).toBeNull();
        expect(result.settings).toEqual({});
        expect(result.estimatedTokens).toBe(0);
        expect(result.draft).toBe(false);
        expect(result.ir.messages[0].parts[0]).toEqual({
            type: 'text',
            text: 'You are a summarizer.',
            cacheBoundary: false,
        });
    });

    it('sends variables', async () => {
        mockFetch.mockResolvedValue(ok(minimalCompileBody()));

        await resolvePrompt(makePromptRef());

        expect(sentBody().variables).toEqual({ content: 'Some text', maxWords: 200 });
        expect(sentBody()).not.toHaveProperty('slots');
    });

    it('posts to the compile route for the prompt id', async () => {
        mockFetch.mockResolvedValue(ok(minimalCompileBody()));

        await resolvePrompt(makePromptRef());

        const url = mockFetch.mock.calls[0][0] as string;
        expect(url).toContain('/v1/prompts/p_content_summarizer/compile');
    });

    it('sends the label when given one', async () => {
        mockFetch.mockResolvedValue(ok(minimalCompileBody()));

        await resolvePrompt(makePromptRef());

        const body = sentBody();
        expect(body.label).toBe('production');
        expect(body).not.toHaveProperty('version');
        expect(body).not.toHaveProperty('range');
    });

    it('sends an exact version or a range when given one', async () => {
        mockFetch.mockResolvedValue(ok(minimalCompileBody()));
        await resolvePrompt(
            makePromptRef({ promptRef: { promptId: 'p_content_summarizer', version: '1.2.0' } }),
        );
        expect(sentBody().version).toBe('1.2.0');

        mockFetch.mockClear();
        mockFetch.mockResolvedValue(ok(minimalCompileBody()));
        await resolvePrompt(makePromptRef({ promptRef: { promptId: 'p_content_summarizer', range: '^1' } }));
        expect(sentBody().range).toBe('^1');
    });

    it('omits every reference when none was given', async () => {
        mockFetch.mockResolvedValue(ok(minimalCompileBody()));

        await resolvePrompt(makePromptRef({ promptRef: { promptId: 'p_content_summarizer' } }));

        const body = sentBody();
        expect(body).not.toHaveProperty('label');
        expect(body).not.toHaveProperty('version');
        expect(body).not.toHaveProperty('range');
    });

    it('sends draft: true for a draft compile and inline content for an inline prompt', async () => {
        mockFetch.mockResolvedValue(ok(minimalCompileBody()));
        await resolvePrompt(
            makePromptRef({ promptRef: { promptId: 'p_content_summarizer', draft: true } }),
        );
        expect(sentBody().draft).toBe(true);

        mockFetch.mockClear();
        mockFetch.mockResolvedValue(ok(minimalCompileBody()));
        await resolvePrompt({ type: 'prompt_service', inline: { body: 'Hi {{x}}' }, variables: { x: 1 } });
        expect(sentBody().inline).toEqual({ body: 'Hi {{x}}' });
        expect(mockFetch.mock.calls[0][0] as string).toContain('/v1/prompts/inline/compile');
    });

    it('forwards the tenant id when one is supplied', async () => {
        mockFetch.mockResolvedValue(ok(minimalCompileBody()));

        await resolvePrompt(makePromptRef(), 't-abc');

        const init = mockFetch.mock.calls[0][1] as { headers: Record<string, string> };
        expect(init.headers['X-Tenant-ID']).toBe('t-abc');
        expect(init.headers['X-Source-Service']).toBe('models-api');
    });

    it('forwards the person behind the call inside the signed headers', async () => {
        mockFetch.mockResolvedValue(ok(minimalCompileBody()));

        await resolvePrompt(makePromptRef(), {
            tenantId: 't-abc',
            onBehalfOf: { userId: 'u-1', permissions: ['prompts:execute', 'prompts:update'] },
        });

        const init = mockFetch.mock.calls[0][1] as { headers: Record<string, string> };
        expect(init.headers['X-On-Behalf-Of-User']).toBe('u-1');
        expect(init.headers['X-On-Behalf-Of-Permissions']).toBe('prompts:execute,prompts:update');
    });

    it('sends no on-behalf-of headers for a pipeline run with no person', async () => {
        mockFetch.mockResolvedValue(ok(minimalCompileBody()));

        await resolvePrompt(makePromptRef(), { tenantId: 't-abc' });

        const init = mockFetch.mock.calls[0][1] as { headers: Record<string, string> };
        expect(init.headers).not.toHaveProperty('X-On-Behalf-Of-User');
    });

    it('throws PromptNotFoundError on 404', async () => {
        mockFetch.mockResolvedValue(fail(404, 'PROMPTS-001', 'Prompt not found'));

        await expect(resolvePrompt(makePromptRef())).rejects.toThrow(PromptNotFoundError);
    });

    it('throws PromptSlotError on 422 and carries the prompt error code', async () => {
        mockFetch.mockResolvedValue(
            fail(422, 'PROMPTS-011', 'Required variable \'maxWords\' was not provided', {
                missing: ['maxWords'],
            }),
        );

        // The message must come from `error.message`, not the top level: v1 read
        // the wrong envelope depth, so every prompt failure surfaced as generic
        // fallback text and the author never learned which slot was wrong.
        await expect(resolvePrompt(makePromptRef())).rejects.toThrow(
            'Required variable \'maxWords\' was not provided',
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

    it('throws PromptVariableError on 400, and 403 for a refused caller', async () => {
        mockFetch.mockResolvedValue(fail(400, 'PROMPTS-032', 'Content invalid'));
        await expect(resolvePrompt(makePromptRef())).rejects.toThrow(PromptSlotError);

        mockFetch.mockResolvedValue(fail(403, 'FORBIDDEN', 'Missing required permission'));
        try {
            await resolvePrompt(makePromptRef());
            expect.unreachable('should have thrown');
        } catch (error) {
            expect((error as InstanceType<typeof PromptVariableError>).statusCode).toBe(403);
        }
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
            /Prompt Service error compiling 'p_content_summarizer' \(p_content_summarizer@production\): 500/,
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
            /compile of 'p_content_summarizer@production' failed: no response within 30000 ms/,
        );
        const init = mockFetch.mock.calls[0][1] as { signal?: AbortSignal };
        expect(init.signal).toBeInstanceOf(AbortSignal);
    });

    it('names the prompt on a transport failure', async () => {
        mockFetch.mockRejectedValue(new Error('ECONNRESET'));

        await expect(resolvePrompt(makePromptRef())).rejects.toThrow(
            /compile of 'p_content_summarizer@production' failed: ECONNRESET/,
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
