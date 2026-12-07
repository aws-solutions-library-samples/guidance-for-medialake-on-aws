/**
 * Unit tests for infra/contract-executor.ts — the five enforcement modes.
 *
 * The point of these tests is that the five modes are five genuinely different
 * mechanisms, not five labels for one call: a `native_tool_schema` request must
 * actually force a tool, and a `post_hoc_validate` request must actually retry
 * with the violations named. `MockLanguageModelV4` from `ai/test` lets us assert
 * on what the SDK was asked to do without a network call.
 *
 */

import { describe, it, expect, vi } from 'vitest';
import { jsonSchema, type ModelMessage } from 'ai';
import { MockLanguageModelV4 } from 'ai/test';
import type { ResolvedEnforcement } from '../../domain/destination-profile.js';
import type { OutputContract } from '../../domain/prompt-ir.js';
import {
    buildSchemaInstruction,
    executeWithContract,
    STRUCTURED_TOOL_NAME,
} from '../../infra/contract-executor.js';

// ── Fixtures ──────────────────────────────────────────────────────────

const SCHEMA: Record<string, unknown> = {
    type: 'object',
    properties: { title: { type: 'string' }, count: { type: 'integer' } },
    required: ['title', 'count'],
    additionalProperties: false,
};

const MESSAGES: ModelMessage[] = [{ role: 'user', content: 'Summarize.' }];

function makeContract(overrides: Partial<OutputContract> = {}): OutputContract {
    return {
        schemaRef: null,
        jsonSchema: SCHEMA,
        enforcementMode: 'native_structured_output',
        onUnsupported: 'reject_destination',
        passCount: 1,
        segmentDefinitions: [],
        ...overrides,
    };
}

function makeEnforcement(overrides: Partial<ResolvedEnforcement> = {}): ResolvedEnforcement {
    return {
        mode: 'native_structured_output',
        degraded: false,
        requestedMode: 'native_structured_output',
        retryOnViolation: false,
        ...overrides,
    };
}

/** The call options the SDK hands a model (AI SDK 7: `LanguageModelV4CallOptions`). */
type CallOptions = Parameters<MockLanguageModelV4['doGenerate']>[0];

/**
 * Usage as a provider reports it: normalized counts plus the provider-native `raw`
 * object, which is what the executor bills on (infra/ai-usage.ts).
 */
const USAGE = {
    inputTokens: { total: 10, noCache: 10, cacheRead: undefined, cacheWrite: undefined },
    outputTokens: { total: 4, text: 4, reasoning: undefined },
    raw: { inputTokens: 10, outputTokens: 4 },
};
const STOP = { unified: 'stop' as const, raw: 'end_turn' };

/**
 * A model that returns each supplied text in turn.
 *
 * A queue rather than a single value because the retry path is the interesting
 * one: it needs a bad first answer and a good second one.
 */
function textModel(...texts: string[]) {
    const seen: CallOptions[] = [];
    let index = 0;
    const doGenerate = vi.fn(async (options: CallOptions) => {
        seen.push(options);
        const text = texts[Math.min(index, texts.length - 1)]!;
        index += 1;
        return {
            content: [{ type: 'text' as const, text }],
            finishReason: STOP,
            usage: USAGE,
            warnings: [],
        };
    });
    const model = new MockLanguageModelV4({ doGenerate });
    return { model, seen, doGenerate };
}

/** A model that answers with one tool call carrying `args`. */
function toolCallModel(args: unknown, toolName = STRUCTURED_TOOL_NAME) {
    const seen: CallOptions[] = [];
    const doGenerate = vi.fn(async (options: CallOptions) => {
        seen.push(options);
        return {
            content: [
                {
                    type: 'tool-call' as const,
                    toolCallId: 'call_1',
                    toolName,
                    input: JSON.stringify(args),
                },
            ],
            finishReason: { unified: 'tool-calls' as const, raw: 'tool_use' },
            usage: USAGE,
            warnings: [],
        };
    });
    return { model: new MockLanguageModelV4({ doGenerate }), seen, doGenerate };
}

/**
 * A prompt-supplied tool, in the shape the SDK expects.
 *
 * `inputSchema` must be a `Schema` or a Zod type — a bare JSON Schema object gets
 * handed to `zodToJsonSchema` and throws, so wrap it with `jsonSchema()` exactly
 * as the executor does for the contract tool.
 */
function promptTool(description: string) {
    return {
        description,
        inputSchema: jsonSchema({ type: 'object', properties: {}, additionalProperties: true }),
    };
}

/** The prompt text the SDK actually sent, flattened for substring assertions. */
function promptText(options: CallOptions): string {
    return JSON.stringify(options.prompt);
}

// ── Schema instruction ────────────────────────────────────────────────

describe('buildSchemaInstruction', () => {
    it('embeds the schema and forbids markdown fences', () => {
        const instruction = buildSchemaInstruction(SCHEMA);
        expect(instruction).toContain('"required"');
        // Fenced output is the single most common reason a prompt-instructed
        // response fails to parse.
        expect(instruction).toContain('markdown fences');
    });
});

// ── native_structured_output ──────────────────────────────────────────

describe('native_structured_output', () => {
    it('returns the constrained object with one attempt and no violations', async () => {
        const { model } = textModel('{"title":"A","count":2}');
        const result = await executeWithContract({
            model,
            messages: MESSAGES,
            schema: SCHEMA,
            enforcement: makeEnforcement(),
            contract: makeContract(),
        });

        expect(result.object).toEqual({ title: 'A', count: 2 });
        expect(result.text).toBe('{"title":"A","count":2}');
        expect(result.enforcementApplied).toBe('native_structured_output');
        expect(result.violations).toEqual([]);
        expect(result.attempts).toBe(1);
        expect(result.usage).toEqual({ promptTokens: 10, completionTokens: 4, totalTokens: 14 });
    });

    it('asks the provider to constrain decoding rather than merely instructing', async () => {
        const { model, seen } = textModel('{"title":"A","count":2}');
        await executeWithContract({
            model,
            messages: MESSAGES,
            schema: SCHEMA,
            enforcement: makeEnforcement(),
            contract: makeContract(),
        });

        // This is what separates this mode from `prompt_instructed`.
        expect(seen[0]!.responseFormat?.type).toBe('json');
    });

    it('translates a non-conformant answer into a readable error, keeping the finish reason', async () => {
        // A bare rethrow of NoObjectGeneratedError loses the model's actual text,
        // which is the only useful diagnostic.
        const { model } = textModel('I would rather not.');
        await expect(
            executeWithContract({
                model,
                messages: MESSAGES,
                schema: SCHEMA,
                enforcement: makeEnforcement(),
                contract: makeContract(),
            }),
        ).rejects.toThrow(/schema-conformant object \(finishReason: stop\)/);
    });

    it('does not swallow an unrelated transport error', async () => {
        const model = new MockLanguageModelV4({
            doGenerate: async () => {
                throw new Error('connection reset');
            },
        });
        await expect(
            executeWithContract({
                model,
                messages: MESSAGES,
                schema: SCHEMA,
                enforcement: makeEnforcement(),
                contract: makeContract(),
            }),
        ).rejects.toThrow('connection reset');
    });

    it('accepts the compiled prompt\'s system messages and passes them to the model', async () => {
        // AI SDK 7 rejects `{ role: 'system' }` inside `messages` unless the call
        // allows it; the compiled prompt puts its system segments there.
        const { model, seen } = textModel('{"title":"A","count":2}');
        await executeWithContract({
            model,
            messages: [{ role: 'system', content: 'You are terse.' }, ...MESSAGES],
            schema: SCHEMA,
            enforcement: makeEnforcement(),
            contract: makeContract(),
        });
        expect(seen[0]!.prompt[0]).toEqual({ role: 'system', content: 'You are terse.' });
    });

    it('makes exactly one call when the first answer conforms', async () => {
        const { model, doGenerate } = textModel('{"title":"A","count":2}');
        const result = await executeWithContract({
            model,
            messages: MESSAGES,
            schema: SCHEMA,
            enforcement: makeEnforcement(),
            contract: makeContract(),
        });
        expect(doGenerate).toHaveBeenCalledTimes(1);
        expect(result.attempts).toBe(1);
    });

    // The provider's constrained decoding is a claim, not a guarantee: Nova Micro on
    // Bedrock answered `{}` to a schema with required properties, and the SDK's
    // `jsonSchema()` has no validator, so that empty object used to come back as the
    // conformant answer.
    it('retries an object missing required properties, naming what is missing', async () => {
        const { model, seen, doGenerate } = textModel('{}', '{"title":"A","count":2}');
        const result = await executeWithContract({
            model,
            messages: MESSAGES,
            schema: SCHEMA,
            enforcement: makeEnforcement(),
            contract: makeContract(),
        });

        expect(doGenerate).toHaveBeenCalledTimes(2);
        expect(result.object).toEqual({ title: 'A', count: 2 });
        expect(result.violations).toEqual([]);
        expect(result.attempts).toBe(2);
        expect(result.enforcementApplied).toBe('native_structured_output');
        // Both attempts bill.
        expect(result.usage).toEqual({ promptTokens: 20, completionTokens: 8, totalTokens: 28 });

        const retryPrompt = promptText(seen[1]!);
        expect(retryPrompt).toContain('did not conform to the required schema');
        expect(retryPrompt).toContain('title: required property is missing');
        expect(retryPrompt).toContain('count: required property is missing');
        // The retry is still constrained decoding, not a prose request.
        expect(seen[1]!.responseFormat?.type).toBe('json');
        // The model sees its own previous answer before the correction.
        expect(seen[1]!.prompt).toContainEqual({
            role: 'assistant',
            content: [{ type: 'text', text: '{}' }],
        });
    });

    it('reports the surviving violations after one retry instead of passing them as conformant', async () => {
        const { model, doGenerate } = textModel('{}');
        const result = await executeWithContract({
            model,
            messages: MESSAGES,
            schema: SCHEMA,
            enforcement: makeEnforcement(),
            contract: makeContract(),
        });

        expect(doGenerate).toHaveBeenCalledTimes(2);
        expect(result.object).toEqual({});
        expect(result.attempts).toBe(2);
        expect(result.violations.map((v) => v.path)).toEqual(['title', 'count']);
    });

    it('still checks a schema whose strings carry a pattern, skipping only the pattern', async () => {
        // The news extraction prompts put a `pattern` on one string. The post-hoc
        // validator cannot honour `pattern`, and refusing to look at the whole
        // schema because of it is what let `{}` through.
        const schema = {
            ...SCHEMA,
            properties: {
                title: { type: 'string', pattern: '^[A-Z]' },
                count: { type: 'integer' },
            },
        };
        const { model, doGenerate } = textModel('{"title":"a"}', '{"title":"a","count":1}');
        const result = await executeWithContract({
            model,
            messages: MESSAGES,
            schema,
            enforcement: makeEnforcement(),
            contract: makeContract({ jsonSchema: schema }),
        });

        // The missing `count` is caught; the lowercase title is not — the pattern
        // is the provider's job, and skipping it can only miss a violation.
        expect(doGenerate).toHaveBeenCalledTimes(2);
        expect(result.object).toEqual({ title: 'a', count: 1 });
        expect(result.violations).toEqual([]);
    });

    it('does not check a schema it cannot check soundly, so a combinator never refuses a good answer', async () => {
        const schema = {
            type: 'object',
            properties: { title: { type: 'string' } },
            required: ['title'],
            additionalProperties: false,
            anyOf: [{ required: ['title'] }, { properties: { alias: { type: 'string' } } }],
        };
        const { model, doGenerate } = textModel('{}');
        const result = await executeWithContract({
            model,
            messages: MESSAGES,
            schema,
            enforcement: makeEnforcement(),
            contract: makeContract({ jsonSchema: schema }),
        });

        expect(doGenerate).toHaveBeenCalledTimes(1);
        expect(result.attempts).toBe(1);
        expect(result.violations).toEqual([]);
    });

    it('keeps the first object, with its violations, when the repair attempt produces nothing parseable', async () => {
        const { model } = textModel('{"title":"A"}', 'I would rather not.');
        const result = await executeWithContract({
            model,
            messages: MESSAGES,
            schema: SCHEMA,
            enforcement: makeEnforcement(),
            contract: makeContract(),
        });

        expect(result.object).toEqual({ title: 'A' });
        expect(result.attempts).toBe(2);
        expect(result.violations.map((v) => v.path)).toEqual(['count']);
        // The failed repair attempt still spent tokens.
        expect(result.usage.totalTokens).toBe(28);
    });

    it('does not swallow a transport error on the repair attempt', async () => {
        let calls = 0;
        const model = new MockLanguageModelV4({
            doGenerate: async () => {
                calls += 1;
                if (calls > 1) throw new Error('connection reset');
                return {
                    content: [{ type: 'text' as const, text: '{}' }],
                    finishReason: STOP,
                    usage: USAGE,
                    warnings: [],
                };
            },
        });
        await expect(
            executeWithContract({
                model,
                messages: MESSAGES,
                schema: SCHEMA,
                enforcement: makeEnforcement(),
                contract: makeContract(),
            }),
        ).rejects.toThrow('connection reset');
    });
});

// ── nullable fields on the native wire ────────────────────────────────

/**
 * A nullable field in the `type`-array spelling, nested the way a segment schema
 * nests it: array of objects inside an array of objects.
 */
const NULLABLE_SCHEMA: Record<string, unknown> = {
    type: 'object',
    properties: {
        segments: {
            type: 'array',
            items: {
                type: 'object',
                properties: {
                    summary: { type: 'string' },
                    people: {
                        type: 'array',
                        items: {
                            type: 'object',
                            properties: {
                                name: { type: 'string' },
                                based_in: { type: ['string', 'null'] },
                            },
                            required: ['name', 'based_in'],
                        },
                    },
                },
                required: ['summary', 'people'],
            },
        },
    },
    required: ['segments'],
};

/** The wire spelling of `based_in` inside a schema the executor sent. */
function basedInOnWire(sent: unknown): unknown {
    type Props = { properties: Record<string, unknown> };
    const segments = (sent as Props).properties.segments as { items: Props };
    const people = segments.items.properties.people as { items: Props };
    return people.items.properties.based_in;
}

describe('nullable fields on the native wire', () => {
    const ANSWER = { segments: [{ summary: 'S', people: [{ name: 'Ada', based_in: null }] }] };

    it('sends a type-array nullable field to native structured output as anyOf, and still checks the answer', async () => {
        const { model, seen } = textModel(JSON.stringify(ANSWER));
        const result = await executeWithContract({
            model,
            messages: MESSAGES,
            schema: NULLABLE_SCHEMA,
            enforcement: makeEnforcement(),
            contract: makeContract({ jsonSchema: NULLABLE_SCHEMA }),
        });

        const format = seen[0]!.responseFormat as { type: 'json'; schema?: unknown };
        expect(basedInOnWire(format.schema)).toEqual({ anyOf: [{ type: 'string' }, { type: 'null' }] });
        expect(JSON.stringify(format.schema)).not.toContain('["string","null"]');
        // The contract's own schema is unchanged and the null answer conforms to it.
        expect(basedInOnWire(NULLABLE_SCHEMA)).toEqual({ type: ['string', 'null'] });
        expect(result.object).toEqual(ANSWER);
        expect(result.violations).toEqual([]);
    });

    it('sends a type-array nullable field to the forced tool as anyOf', async () => {
        const { model, seen } = toolCallModel(ANSWER);
        await executeWithContract({
            model,
            messages: MESSAGES,
            schema: NULLABLE_SCHEMA,
            enforcement: makeEnforcement({ mode: 'native_tool_schema', requestedMode: 'native_tool_schema' }),
            contract: makeContract({ jsonSchema: NULLABLE_SCHEMA, enforcementMode: 'native_tool_schema' }),
        });

        const tool = seen[0]!.tools!.find((t) => t.name === STRUCTURED_TOOL_NAME) as { inputSchema: unknown };
        expect(basedInOnWire(tool.inputSchema)).toEqual({ anyOf: [{ type: 'string' }, { type: 'null' }] });
    });
});

// ── native_tool_schema ────────────────────────────────────────────────

describe('native_tool_schema', () => {
    const enforcement = makeEnforcement({
        mode: 'native_tool_schema',
        requestedMode: 'native_tool_schema',
    });

    it('reads the answer out of the tool call arguments', async () => {
        const { model } = toolCallModel({ title: 'A', count: 2 });
        const result = await executeWithContract({
            model,
            messages: MESSAGES,
            schema: SCHEMA,
            enforcement,
            contract: makeContract({ enforcementMode: 'native_tool_schema' }),
        });

        expect(result.object).toEqual({ title: 'A', count: 2 });
        expect(result.enforcementApplied).toBe('native_tool_schema');
        expect(result.attempts).toBe(1);
    });

    it('reports tool arguments that break the schema instead of passing them as conformant', async () => {
        const { model } = toolCallModel({ title: 'A', count: 'two' });
        const result = await executeWithContract({
            model,
            messages: MESSAGES,
            schema: SCHEMA,
            enforcement,
            contract: makeContract({ enforcementMode: 'native_tool_schema' }),
        });
        expect(result.violations.map((v) => v.path)).toContain('count');
    });

    it('still checks tool arguments when a string carries a pattern', async () => {
        const schema = {
            ...SCHEMA,
            properties: {
                title: { type: 'string', pattern: '^[A-Z]' },
                count: { type: 'integer' },
            },
        };
        const { model } = toolCallModel({ title: 'A' });
        const result = await executeWithContract({
            model,
            messages: MESSAGES,
            schema,
            enforcement,
            contract: makeContract({ enforcementMode: 'native_tool_schema', jsonSchema: schema }),
        });
        expect(result.violations.map((v) => v.path)).toEqual(['count']);
    });

    it('passes providerOptions through, so reasoning survives a contracted prompt', async () => {
        const { model, seen } = toolCallModel({ title: 'A', count: 2 });
        const providerOptions = {
            bedrock: {
                additionalModelRequestFields: {
                    reasoningConfig: { type: 'enabled', maxReasoningEffort: 'medium' },
                },
            },
        };
        await executeWithContract({
            model,
            messages: MESSAGES,
            schema: SCHEMA,
            enforcement,
            contract: makeContract({ enforcementMode: 'native_tool_schema' }),
            providerOptions,
        });
        expect(seen[0]!.providerOptions).toEqual(providerOptions);
    });

    it('forces the tool, which is what makes this enforcement and not a suggestion', async () => {
        const { model, seen } = toolCallModel({ title: 'A', count: 2 });
        await executeWithContract({
            model,
            messages: MESSAGES,
            schema: SCHEMA,
            enforcement,
            contract: makeContract({ enforcementMode: 'native_tool_schema' }),
        });

        // Without a forced choice the model may answer in prose and never call it.
        expect(seen[0]!.toolChoice).toEqual({ type: 'required' });
    });

    it('offers only the schema tool, never the prompt tools', async () => {
        const { model, seen } = toolCallModel({ title: 'A', count: 2 });
        await executeWithContract({
            model,
            messages: MESSAGES,
            schema: SCHEMA,
            enforcement,
            contract: makeContract({ enforcementMode: 'native_tool_schema' }),
            // A second callable tool gives the model somewhere else to go, and the
            // point of this mode is that the only available action is the contract.
            tools: { other: promptTool('something else') },
        });

        expect(seen[0]!.tools?.map((t) => t.name)).toEqual([STRUCTURED_TOOL_NAME]);
    });

    it('fails loudly when the model answers in prose instead of calling the tool', async () => {
        // `toolChoice: 'required'` is a request, not a guarantee — a model can
        // still stop with text, and silently returning that prose as the
        // "contracted object" is the outcome worth preventing.
        const { model } = textModel('I would rather explain in words.');
        await expect(
            executeWithContract({
                model,
                messages: MESSAGES,
                schema: SCHEMA,
                enforcement,
                contract: makeContract({ enforcementMode: 'native_tool_schema' }),
            }),
        ).rejects.toThrow(/did not call the structured-output tool/);
    });
});

// ── prompt_instructed ─────────────────────────────────────────────────

describe('prompt_instructed', () => {
    const enforcement = makeEnforcement({
        mode: 'prompt_instructed',
        requestedMode: 'native_structured_output',
        degraded: true,
    });

    it('returns the parsed object when the text happens to be JSON', async () => {
        const { model } = textModel('Here you go: {"title":"A","count":2}');
        const result = await executeWithContract({
            model,
            messages: MESSAGES,
            schema: SCHEMA,
            enforcement,
            contract: makeContract({ enforcementMode: 'prompt_instructed' }),
        });

        expect(result.object).toEqual({ title: 'A', count: 2 });
        expect(result.enforcementApplied).toBe('prompt_instructed');
        expect(result.violations).toEqual([]);
    });

    it('returns null rather than throwing when the text is prose', async () => {
        // The weakest mode offers no guarantee; discarding the answer would be
        // worse than handing it back unstructured.
        const { model } = textModel('I have no idea.');
        const result = await executeWithContract({
            model,
            messages: MESSAGES,
            schema: SCHEMA,
            enforcement,
            contract: makeContract({ enforcementMode: 'prompt_instructed' }),
        });

        expect(result.object).toBeNull();
        expect(result.text).toBe('I have no idea.');
        expect(result.violations).toEqual([]);
    });

    it('does not validate, so a non-conformant object is reported clean', async () => {
        const { model } = textModel('{"title":"A"}');
        const result = await executeWithContract({
            model,
            messages: MESSAGES,
            schema: SCHEMA,
            enforcement,
            contract: makeContract({ enforcementMode: 'prompt_instructed' }),
        });

        expect(result.violations).toEqual([]);
        expect(result.attempts).toBe(1);
    });

    it('carries the prompt tools through, unlike native_tool_schema', async () => {
        const { model, seen } = textModel('{"title":"A","count":1}');
        await executeWithContract({
            model,
            messages: MESSAGES,
            schema: SCHEMA,
            enforcement,
            contract: makeContract({ enforcementMode: 'prompt_instructed' }),
            tools: { lookup: promptTool('look up') },
            toolChoice: 'auto',
        });

        expect(seen[0]!.tools?.map((t) => t.name)).toEqual(['lookup']);
    });

    it('surfaces tool calls the model made', async () => {
        const { model } = toolCallModel({ q: 'x' }, 'lookup');
        const result = await executeWithContract({
            model,
            messages: MESSAGES,
            schema: SCHEMA,
            enforcement,
            contract: makeContract({ enforcementMode: 'prompt_instructed' }),
            tools: { lookup: promptTool('l') },
        });

        expect(result.toolCalls).toEqual([
            { id: 'call_1', name: 'lookup', arguments: { q: 'x' } },
        ]);
    });
});

// ── post_hoc_validate ─────────────────────────────────────────────────

describe('post_hoc_validate', () => {
    const enforcement = makeEnforcement({
        mode: 'post_hoc_validate',
        requestedMode: 'post_hoc_validate',
        retryOnViolation: true,
    });
    const contract = makeContract({ enforcementMode: 'post_hoc_validate' });

    it('accepts a conformant first answer without a retry', async () => {
        const { model, doGenerate } = textModel('{"title":"A","count":2}');
        const result = await executeWithContract({
            model,
            messages: MESSAGES,
            schema: SCHEMA,
            enforcement,
            contract,
        });

        expect(result.violations).toEqual([]);
        expect(result.attempts).toBe(1);
        expect(doGenerate).toHaveBeenCalledTimes(1);
    });

    it('retries once, naming the specific violations', async () => {
        const { model, seen } = textModel('{"title":"A"}', '{"title":"A","count":2}');
        const result = await executeWithContract({
            model,
            messages: MESSAGES,
            schema: SCHEMA,
            enforcement,
            contract,
        });

        expect(result.attempts).toBe(2);
        expect(result.violations).toEqual([]);
        expect(result.object).toEqual({ title: 'A', count: 2 });

        // The repair turn must say what was wrong; "try again" gets the same answer.
        const repair = promptText(seen[1]);
        expect(repair).toContain('did not conform');
        expect(repair).toContain('count');
        // And it must include the failed answer, or the model cannot correct it.
        expect(repair).toContain('{\\"title\\":\\"A\\"}');
    });

    it('sums usage across both attempts, so the invocation record bills correctly', async () => {
        const { model } = textModel('{"title":"A"}', '{"title":"A","count":2}');
        const result = await executeWithContract({
            model,
            messages: MESSAGES,
            schema: SCHEMA,
            enforcement,
            contract,
        });
        expect(result.usage).toEqual({ promptTokens: 20, completionTokens: 8, totalTokens: 28 });
    });

    it('stops after one retry and reports the surviving violations', async () => {
        // A model that fails the same schema twice is failing systematically;
        // further attempts spend tokens without changing the outcome.
        const { model, doGenerate } = textModel('{"title":"A"}');
        const result = await executeWithContract({
            model,
            messages: MESSAGES,
            schema: SCHEMA,
            enforcement,
            contract,
        });

        expect(doGenerate).toHaveBeenCalledTimes(2);
        expect(result.attempts).toBe(2);
        expect(result.violations.length).toBeGreaterThan(0);
        expect(result.enforcementApplied).toBe('post_hoc_validate');
    });

    it('reports unparseable JSON as a violation and retries', async () => {
        const { model } = textModel('no json here', '{"title":"A","count":1}');
        const result = await executeWithContract({
            model,
            messages: MESSAGES,
            schema: SCHEMA,
            enforcement,
            contract,
        });
        expect(result.attempts).toBe(2);
        expect(result.object).toEqual({ title: 'A', count: 1 });
    });

    it('states that it could not check a schema it does not support, rather than passing it', async () => {
        // Silently approving an unvalidatable schema is the failure mode worth
        // preventing: the caller would believe the contract was enforced.
        const unsupported = {
            type: 'object',
            properties: { email: { type: 'string', format: 'email' } },
        };
        const { model, doGenerate } = textModel('{"email":"not-an-email"}');
        const result = await executeWithContract({
            model,
            messages: MESSAGES,
            schema: unsupported,
            enforcement,
            contract: makeContract({ enforcementMode: 'post_hoc_validate', jsonSchema: unsupported }),
        });

        expect(result.violations).toHaveLength(1);
        expect(result.violations[0].message).toContain('not validated');
        expect(result.violations[0].message).toContain('format');
        // No retry — a retry cannot fix a validator limitation.
        expect(doGenerate).toHaveBeenCalledTimes(1);
        // The answer is still returned; it may well be correct.
        expect(result.object).toEqual({ email: 'not-an-email' });
    });

    it('also validates when a prompt_instructed mode was resolved with retryOnViolation', async () => {
        // `validate_and_retry` on an unsupported destination lands here.
        const { model, doGenerate } = textModel('{"title":"A"}', '{"title":"A","count":9}');
        const result = await executeWithContract({
            model,
            messages: MESSAGES,
            schema: SCHEMA,
            enforcement: makeEnforcement({
                mode: 'prompt_instructed',
                degraded: true,
                retryOnViolation: true,
            }),
            contract: makeContract({ onUnsupported: 'validate_and_retry' }),
        });

        expect(doGenerate).toHaveBeenCalledTimes(2);
        expect(result.object).toEqual({ title: 'A', count: 9 });
    });
});

// ── segment_definition_array and unknown modes ────────────────────────

describe('unsupported modes', () => {
    it('refuses segment_definition_array here — it is a different transport', async () => {
        const { model } = textModel('{}');
        await expect(
            executeWithContract({
                model,
                messages: MESSAGES,
                schema: SCHEMA,
                enforcement: makeEnforcement({ mode: 'segment_definition_array' }),
                contract: makeContract({ enforcementMode: 'segment_definition_array' }),
            }),
        ).rejects.toThrow(/requires a TwelveLabs Pegasus destination/);
    });

    it('refuses an unrecognized mode instead of silently doing nothing', async () => {
        const { model } = textModel('{}');
        await expect(
            executeWithContract({
                model,
                messages: MESSAGES,
                schema: SCHEMA,
                enforcement: makeEnforcement({
                    mode: 'made_up_mode' as ResolvedEnforcement['mode'],
                }),
                contract: makeContract(),
            }),
        ).rejects.toThrow(/Unsupported enforcement mode: made_up_mode/);
    });
});

// ── Cache usage (ML-022) ──────────────────────────────────────────────

describe('usage — cache tokens', () => {
    /** A model whose every answer reports Bedrock cache counts in `raw`. */
    function cachedModel(texts: string[], raws: Record<string, number>[]) {
        let index = 0;
        const doGenerate = vi.fn(async () => {
            const i = Math.min(index, texts.length - 1);
            index += 1;
            return {
                content: [{ type: 'text' as const, text: texts[i]! }],
                finishReason: STOP,
                usage: { ...USAGE, raw: raws[Math.min(i, raws.length - 1)] },
                warnings: [],
            };
        });
        return new MockLanguageModelV4({ doGenerate });
    }

    it('keeps the cache-read and cache-write counts the provider reported', async () => {
        const model = cachedModel(
            ['{"title":"A","count":2}'],
            [{ inputTokens: 100, outputTokens: 50, cacheReadInputTokens: 2000, cacheWriteInputTokens: 300 }],
        );
        const result = await executeWithContract({
            model,
            messages: MESSAGES,
            schema: SCHEMA,
            enforcement: makeEnforcement(),
            contract: makeContract(),
        });

        expect(result.usage).toEqual({
            promptTokens: 100,
            completionTokens: 50,
            totalTokens: 150,
            cacheReadTokens: 2000,
            cacheWriteTokens: 300,
        });
    });

    it('sums cache counts across a validation retry, keeping an unreported one absent', async () => {
        const model = cachedModel(
            ['{}', '{"title":"A","count":2}'],
            [
                { inputTokens: 100, outputTokens: 5, cacheWriteInputTokens: 300 },
                { inputTokens: 120, outputTokens: 7, cacheWriteInputTokens: 0, cacheReadInputTokens: 2000 },
            ],
        );
        const result = await executeWithContract({
            model,
            messages: MESSAGES,
            schema: SCHEMA,
            enforcement: makeEnforcement(),
            contract: makeContract(),
        });

        expect(result.attempts).toBe(2);
        expect(result.usage).toEqual({
            promptTokens: 220,
            completionTokens: 12,
            totalTokens: 232,
            cacheReadTokens: 2000,
            cacheWriteTokens: 300,
        });
    });

    it('reports no cache field when no attempt reported one', async () => {
        const { model } = textModel('{"title":"A","count":2}');
        const result = await executeWithContract({
            model,
            messages: MESSAGES,
            schema: SCHEMA,
            enforcement: makeEnforcement(),
            contract: makeContract(),
        });

        expect(result.usage).not.toHaveProperty('cacheReadTokens');
        expect(result.usage).not.toHaveProperty('cacheWriteTokens');
    });
});
