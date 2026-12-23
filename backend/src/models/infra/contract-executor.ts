/**
 * Executes a generation under an output contract.
 *
 * The five enforcement modes are five genuinely different mechanisms, not five
 * labels for the same call:
 *
 *   - `native_structured_output` — `generateObject`, the provider constrains
 *     decoding to the schema. Strongest guarantee available, and still checked:
 *     a provider can return an object that breaks the schema (missing required
 *     properties), which earns one repair retry and is otherwise reported.
 *   - `native_tool_schema` — the schema is declared as a single forced tool, and
 *     the model's tool-call arguments ARE the answer. Reaches models that expose
 *     tool calling but not a structured-output mode. Violations are reported.
 *   - `prompt_instructed` — the schema is asked for in the prompt body. No
 *     guarantee; the weakest mode, and the only one available on destinations
 *     with neither native facility.
 *   - `post_hoc_validate` — `prompt_instructed`, plus validate the parsed
 *     response, plus one retry that tells the model what it got wrong.
 *   - `segment_definition_array` — Pegasus only; handled by the Pegasus adapter,
 *     not here, because it is a different transport entirely.
 *
 */

import { Logger } from '@aws-lambda-powertools/logger';
import {
    type ProviderMetadata,
    generateObject,
    generateText,
    jsonSchema,
    NoObjectGeneratedError,
    type ModelMessage,
    type LanguageModel,
    type ToolSet,
} from 'ai';
import type { ResolvedEnforcement } from '../domain/destination-profile.js';
import { providerTokenCounts, type SdkUsage } from './ai-usage.js';
import {
    extractJson,
    schemaIsCheckableIgnoringLeafAssertions,
    schemaIsValidatable,
    validateAgainstSchema,
    type SchemaViolation,
} from '../domain/schema-validator.js';
import { toNativeWireSchema } from '../domain/native-schema.js';
import { safeAiSdkDownload } from './ai-sdk-download.js';

const logger = new Logger({ serviceName: 'models-contract-executor' });

/** The tool name used to carry a schema under `native_tool_schema`. */
const STRUCTURED_TOOL_NAME = 'emit_result';

export interface ContractExecutionOptions {
    model: LanguageModel;
    messages: ModelMessage[];
    schema: Record<string, unknown>;
    enforcement: ResolvedEnforcement;
    /** `strict`: the author refuses a model that cannot enforce the schema natively. */
    strict?: boolean;
    tools?: ToolSet;
    toolChoice?: 'auto' | 'required' | 'none';
    temperature?: number;
    maxTokens?: number;
    /**
     * Provider-specific request fields, passed to every generation call verbatim
     * (e.g. Bedrock `additionalModelRequestFields.reasoningConfig` for Nova 2 reasoning).
     * A contracted prompt must not lose the caller's reasoning setting just because the
     * answer is schema-enforced.
     */
    providerOptions?: ProviderMetadata;
    /** Abandons every generation call this contract makes (the async worker's budget). */
    abortSignal?: AbortSignal;
}

/**
 * Token counts summed over every generation call the contract made.
 *
 * Cache-read and cache-write counts are carried separately because they are billed
 * at their own rates. They are present only when some attempt reported them: an
 * absent count is unknown, not zero, and the caller declares cache units for pricing
 * only when the provider reported them.
 */
export interface ContractUsage {
    promptTokens: number;
    completionTokens: number;
    totalTokens: number;
    cacheReadTokens?: number;
    cacheWriteTokens?: number;
}

export interface ContractExecutionResult {
    /** The parsed object, when one was obtained — conformant unless `violations` says otherwise. */
    object: unknown | null;
    /** Raw text response, always populated for auditability. */
    text: string;
    usage: ContractUsage;
    finishReason: string;
    /** The mode actually used, after any degradation. */
    enforcementApplied: string;
    /** Violations that survived the final attempt (empty when conformant). */
    violations: SchemaViolation[];
    /** Number of generation calls made (2 when a validation retry fired). */
    attempts: number;
    toolCalls: { id: string; name: string; arguments: Record<string, unknown> }[];
}

const EMPTY_USAGE = { promptTokens: 0, completionTokens: 0, totalTokens: 0 };

/**
 * Human-readable schema instruction appended for the prompt-instructed modes.
 *
 * Sent as a system message rather than folded into the user turn so it survives
 * a provider that treats the last user message as the operative question.
 */
export function buildSchemaInstruction(schema: Record<string, unknown>): string {
    return [
        'You must respond with a single JSON object that conforms exactly to this JSON Schema.',
        'Do not wrap it in markdown fences, and do not include any prose before or after it.',
        '',
        JSON.stringify(schema, null, 2),
    ].join('\n');
}

/** Instruction for the retry attempt, naming what actually failed. */
function buildRepairInstruction(violations: SchemaViolation[]): string {
    const listed = violations
        .slice(0, 20)
        .map((v) => `- ${v.path || '(root)'}: ${v.message}`)
        .join('\n');
    return [
        'Your previous response did not conform to the required schema. Problems found:',
        listed,
        '',
        'Respond again with a corrected JSON object. Output only the JSON.',
    ].join('\n');
}

function normalizeUsage(sdkUsage: SdkUsage | undefined): ContractUsage {
    const usage = providerTokenCounts(sdkUsage);
    return {
        promptTokens: usage.promptTokens ?? 0,
        completionTokens: usage.completionTokens ?? 0,
        totalTokens: usage.totalTokens ?? (usage.promptTokens ?? 0) + (usage.completionTokens ?? 0),
        ...(usage.cacheReadTokens !== undefined ? { cacheReadTokens: usage.cacheReadTokens } : {}),
        ...(usage.cacheWriteTokens !== undefined ? { cacheWriteTokens: usage.cacheWriteTokens } : {}),
    };
}

/**
 * Sum a cache count across two attempts. An attempt that did not report the count
 * contributed none it told us about, so the reported side stands; when neither
 * reported it, it stays absent rather than becoming a measured zero.
 */
function sumCount(a: number | undefined, b: number | undefined): number | undefined {
    if (a === undefined) return b;
    if (b === undefined) return a;
    return a + b;
}

function sumUsage(
    a: ContractUsage,
    b: ContractUsage,
): ContractUsage {
    const cacheReadTokens = sumCount(a.cacheReadTokens, b.cacheReadTokens);
    const cacheWriteTokens = sumCount(a.cacheWriteTokens, b.cacheWriteTokens);
    return {
        promptTokens: a.promptTokens + b.promptTokens,
        completionTokens: a.completionTokens + b.completionTokens,
        totalTokens: a.totalTokens + b.totalTokens,
        ...(cacheReadTokens !== undefined ? { cacheReadTokens } : {}),
        ...(cacheWriteTokens !== undefined ? { cacheWriteTokens } : {}),
    };
}

/**
 * Run the generation under the resolved enforcement mode.
 *
 * @throws {Error} when a native mode produces no object at all. An object that
 *   breaks the schema is returned with its `violations`, not thrown.
 */
export async function executeWithContract(
    options: ContractExecutionOptions,
): Promise<ContractExecutionResult> {
    switch (options.enforcement.mode) {
        case 'native_structured_output':
            return executeNativeStructured(options);
        case 'native_tool_schema':
            return executeNativeToolSchema(options);
        case 'prompt_instructed':
        case 'post_hoc_validate':
            return executePromptInstructed(options);
        case 'segment_definition_array':
            // Reached only if a destination profile claimed this mode without a
            // Pegasus transport. Failing loudly beats sending a Pegasus-shaped
            // contract down a chat API that will ignore it.
            throw new Error(
                'segment_definition_array enforcement requires a TwelveLabs Pegasus destination ' +
                    '(TwelveLabs or Amazon Bedrock); it cannot be executed over a chat completion API',
            );
        default:
            throw new Error(`Unsupported enforcement mode: ${options.enforcement.mode}`);
    }
}

/** One `generateObject` call, reduced to what the result needs. */
interface NativeAttempt {
    object: unknown;
    text: string;
    usage: ContractUsage;
    finishReason: string;
}

async function generateNativeObject(
    options: ContractExecutionOptions,
    messages: ModelMessage[],
): Promise<NativeAttempt> {
    const result = await generateObject({
        model: options.model,
        messages,
        allowSystemInMessages: true,
        // Caller-supplied media URLs: safe fetch + media cap (see ai-sdk-download.ts).
        experimental_download: safeAiSdkDownload,
        // The wire copy spells nullable/multi-type fields as `anyOf` (see
        // domain/native-schema.ts); the answer is still checked against the
        // contract's schema as written.
        schema: jsonSchema(toNativeWireSchema(options.schema) as Parameters<typeof jsonSchema>[0]),
        temperature: options.temperature,
        maxOutputTokens: options.maxTokens,
        ...(options.providerOptions ? { providerOptions: options.providerOptions } : {}),
        ...(options.abortSignal ? { abortSignal: options.abortSignal } : {}),
    });
    return {
        object: result.object,
        text: JSON.stringify(result.object),
        usage: normalizeUsage(result.usage),
        finishReason: result.finishReason,
    };
}

function nativeResult(
    attempt: NativeAttempt,
    violations: SchemaViolation[],
    attempts: number,
    usage: ContractUsage,
): ContractExecutionResult {
    return {
        object: attempt.object,
        text: attempt.text,
        usage,
        finishReason: attempt.finishReason,
        enforcementApplied: 'native_structured_output',
        violations,
        attempts,
        toolCalls: [],
    };
}

/**
 * `generateObject` — the provider constrains decoding to the schema, and the object
 * is checked as a backstop.
 *
 * "Constrains" is the provider's claim, not something this service can rely on.
 * `jsonSchema()` carries no validator, so the SDK accepts any parseable JSON, and a
 * provider whose constrained decoding is partial hands back an object missing exactly
 * what the contract required — Amazon Nova Micro on Bedrock was observed answering
 * `{}` to a schema with required properties, and the object was returned as
 * conformant. So the object is validated here, and a violation earns the single
 * repair retry `post_hoc_validate` uses. Leaf string assertions (`pattern`, `format`)
 * are skipped rather than disabling the check, and a schema the validator cannot
 * check soundly is returned unchecked, as before
 * ({@link schemaIsCheckableIgnoringLeafAssertions}).
 */
async function executeNativeStructured(
    options: ContractExecutionOptions,
): Promise<ContractExecutionResult> {
    let first: NativeAttempt;
    try {
        first = await generateNativeObject(options, options.messages);
    } catch (error) {
        // The SDK throws this when the model emitted something unparseable. Its
        // `text` carries what the model actually said, which is the only useful
        // diagnostic — a bare rethrow loses it.
        if (NoObjectGeneratedError.isInstance(error)) {
            logger.warn('Native structured output produced no conformant object', {
                finishReason: error.finishReason,
                responseText: error.text?.slice(0, 500),
            });
            throw new Error(
                `Model did not produce a schema-conformant object (finishReason: ${error.finishReason ?? 'unknown'})`,
            );
        }
        throw error;
    }

    const { checkable, skipped } = schemaIsCheckableIgnoringLeafAssertions(options.schema);
    if (!checkable) return nativeResult(first, [], 1, first.usage);

    const firstViolations = validateAgainstSchema(first.object, options.schema).violations;
    if (firstViolations.length === 0) return nativeResult(first, [], 1, first.usage);

    logger.info('Native structured output broke its schema; retrying with violations', {
        violationCount: firstViolations.length,
        ...(skipped.length > 0 ? { uncheckedKeywords: skipped } : {}),
    });

    let retry: NativeAttempt;
    try {
        retry = await generateNativeObject(options, [
            ...options.messages,
            { role: 'assistant', content: first.text },
            { role: 'user', content: buildRepairInstruction(firstViolations) },
        ]);
    } catch (error) {
        if (!NoObjectGeneratedError.isInstance(error)) throw error;
        // The repair attempt produced nothing parseable. The first object is still
        // the best answer obtained, so it is returned with what is wrong with it
        // rather than thrown away; the tokens the failed attempt spent still bill.
        logger.warn('Native structured output repair attempt produced no object', {
            finishReason: error.finishReason,
            responseText: error.text?.slice(0, 500),
        });
        return nativeResult(
            first,
            firstViolations,
            2,
            sumUsage(first.usage, normalizeUsage(error.usage)),
        );
    }

    const retryViolations = validateAgainstSchema(retry.object, options.schema).violations;
    return nativeResult(retry, retryViolations, 2, sumUsage(first.usage, retry.usage));
}

/**
 * Declare the schema as one forced tool and read the answer out of the call.
 *
 * `toolChoice: 'required'` is what makes this an enforcement mode rather than a
 * suggestion — without it the model may answer in prose and never call the tool.
 * The prompt's own tools are deliberately NOT passed here: a second callable tool
 * gives the model somewhere else to go, and the point of this mode is that the
 * only available action produces the contracted object.
 */
const NO_TOOL_CALL_MESSAGE =
    'Model did not call the structured-output tool despite toolChoice: required';

async function executeNativeToolSchema(
    options: ContractExecutionOptions,
): Promise<ContractExecutionResult> {
    const result = await generateText({
        model: options.model,
        messages: options.messages,
        allowSystemInMessages: true,
        // Caller-supplied media URLs: safe fetch + media cap (see ai-sdk-download.ts).
        experimental_download: safeAiSdkDownload,
        tools: {
            [STRUCTURED_TOOL_NAME]: {
                description:
                    'Emit the final result. Call this exactly once with the complete result object.',
                inputSchema: jsonSchema(
                    toNativeWireSchema(options.schema) as Parameters<typeof jsonSchema>[0],
                ),
            },
        },
        toolChoice: 'required',
        temperature: options.temperature,
        maxOutputTokens: options.maxTokens,
        ...(options.providerOptions ? { providerOptions: options.providerOptions } : {}),
        ...(options.abortSignal ? { abortSignal: options.abortSignal } : {}),
    }).catch((error: unknown) => {
        // AI SDK 7 enforces `toolChoice: 'required'` itself and throws
        // `AI_ToolChoiceViolationError` (not exported) when the model answers in prose.
        // Keep the one message this mode has always used for that outcome.
        if ((error as { name?: unknown } | null)?.name === 'AI_ToolChoiceViolationError') {
            throw new Error(NO_TOOL_CALL_MESSAGE);
        }
        throw error;
    });

    const call = result.toolCalls.find((c) => c.toolName === STRUCTURED_TOOL_NAME);
    if (!call) throw new Error(NO_TOOL_CALL_MESSAGE);

    const object = call.input as unknown;
    // Providers do not constrain tool arguments to the declared schema (Bedrock Converse
    // passes the JSON Schema as a hint), so an enum or a bound can be violated. Report it
    // rather than hand back a non-conformant object as if it were contracted. A `pattern`
    // on one string must not switch the whole check off (see executeNativeStructured).
    const violations = schemaIsCheckableIgnoringLeafAssertions(options.schema).checkable
        ? validateAgainstSchema(object, options.schema).violations
        : [];
    return {
        object,
        text: JSON.stringify(object),
        usage: normalizeUsage(result.usage),
        finishReason: result.finishReason,
        enforcementApplied: 'native_tool_schema',
        violations,
        attempts: 1,
        toolCalls: [],
    };
}

/**
 * Ask for the schema in the prompt, and — under `post_hoc_validate` — check the
 * answer and retry once with the specific violations.
 *
 * One retry, not a loop: a model that fails the same schema twice is failing
 * systematically (the schema uses a construct it cannot express), and further
 * attempts spend tokens without changing the outcome.
 */
async function executePromptInstructed(
    options: ContractExecutionOptions,
): Promise<ContractExecutionResult> {
    const shouldValidate =
        options.enforcement.mode === 'post_hoc_validate' || options.enforcement.retryOnViolation;

    const first = await generateText({
        model: options.model,
        messages: options.messages,
        allowSystemInMessages: true,
        // Caller-supplied media URLs: safe fetch + media cap (see ai-sdk-download.ts).
        experimental_download: safeAiSdkDownload,
        tools: options.tools,
        toolChoice: options.toolChoice,
        temperature: options.temperature,
        maxOutputTokens: options.maxTokens,
        ...(options.providerOptions ? { providerOptions: options.providerOptions } : {}),
        ...(options.abortSignal ? { abortSignal: options.abortSignal } : {}),
    });

    let usage = normalizeUsage(first.usage);
    const toolCalls = first.toolCalls.map((c) => ({
        id: c.toolCallId,
        name: c.toolName,
        arguments: (c.input ?? {}) as Record<string, unknown>,
    }));

    if (!shouldValidate) {
        // No validation requested: hand back the parsed object when the text
        // happens to be JSON, so a caller still gets structure where available.
        let parsed: unknown = null;
        try {
            parsed = extractJson(first.text);
        } catch {
            parsed = null;
        }
        return {
            object: parsed,
            text: first.text,
            usage,
            finishReason: first.finishReason,
            enforcementApplied: 'prompt_instructed',
            violations: [],
            attempts: 1,
            toolCalls,
        };
    }

    const { validatable, unsupported } = schemaIsValidatable(options.schema);
    if (!validatable) {
        // Cannot check this schema, so do not claim to have. Reported as a
        // violation rather than thrown: the response may well be correct, and
        // discarding a good answer over a validator limitation is worse than
        // returning it with the limitation stated.
        logger.warn('Schema uses keywords the post-hoc validator cannot check', { unsupported });
        return {
            object: safeExtract(first.text),
            text: first.text,
            usage,
            finishReason: first.finishReason,
            enforcementApplied: 'post_hoc_validate',
            violations: [
                {
                    path: '',
                    message: `not validated: schema uses unsupported keywords (${unsupported.join(', ')}). Use native_structured_output for a guarantee.`,
                },
            ],
            attempts: 1,
            toolCalls,
        };
    }

    const firstCheck = checkResponse(first.text, options.schema);
    if (firstCheck.violations.length === 0) {
        return {
            object: firstCheck.object,
            text: first.text,
            usage,
            finishReason: first.finishReason,
            enforcementApplied: 'post_hoc_validate',
            violations: [],
            attempts: 1,
            toolCalls,
        };
    }

    logger.info('Post-hoc validation failed; retrying with violations', {
        violationCount: firstCheck.violations.length,
    });

    const retry = await generateText({
        model: options.model,
        messages: [
            ...options.messages,
            { role: 'assistant', content: first.text },
            { role: 'user', content: buildRepairInstruction(firstCheck.violations) },
        ],
        allowSystemInMessages: true,
        // Caller-supplied media URLs: safe fetch + media cap (see ai-sdk-download.ts).
        experimental_download: safeAiSdkDownload,
        temperature: options.temperature,
        maxOutputTokens: options.maxTokens,
        ...(options.providerOptions ? { providerOptions: options.providerOptions } : {}),
        ...(options.abortSignal ? { abortSignal: options.abortSignal } : {}),
    });
    usage = sumUsage(usage, normalizeUsage(retry.usage));

    const secondCheck = checkResponse(retry.text, options.schema);
    return {
        object: secondCheck.object,
        text: retry.text,
        usage,
        finishReason: retry.finishReason,
        enforcementApplied: 'post_hoc_validate',
        violations: secondCheck.violations,
        attempts: 2,
        toolCalls,
    };
}

/** Parse and validate one response body. */
function checkResponse(
    text: string,
    schema: Record<string, unknown>,
): { object: unknown | null; violations: SchemaViolation[] } {
    let parsed: unknown;
    try {
        parsed = extractJson(text);
    } catch {
        return {
            object: null,
            violations: [{ path: '', message: 'response did not contain parseable JSON' }],
        };
    }
    const { violations } = validateAgainstSchema(parsed, schema);
    return { object: parsed, violations };
}

/** Best-effort JSON extraction that never throws. */
function safeExtract(text: string): unknown | null {
    try {
        return extractJson(text);
    } catch {
        return null;
    }
}

export { EMPTY_USAGE, STRUCTURED_TOOL_NAME };
