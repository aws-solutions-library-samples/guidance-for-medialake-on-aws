/**
 * POST /models/test — direct, one-shot model validation ("does this model work?").
 *
 * Deliberately NOT a workflow: one resolved provider model, one minimal
 * invocation, one structured verdict. The test type is derived from the
 * model's synced modalities when the caller does not pick one:
 *
 *   text → text                       chat        (short prompt, capped tokens)
 *   image/video/audio/document → text multimodal  (media URL + prompt)
 *   audio → text (speech-to-text)     transcribe  (media URL)
 *   twelvelabs / video-analyze        video-analyze (Pegasus, media URL)
 *   * → embedding                     embed       (embed one short string)
 *   text → image (Bedrock)            image-generate (family-specific minimal payload)
 *
 * Media comes in as a fetchable URL the frontend resolved from an existing
 * asset (`POST /assets/{id}/resolve`) — the S3 URI is never handed to a
 * provider directly because no provider can fetch `s3://`.
 *
 * Provider failures return HTTP 200 with `ok: false` and a structured error
 * (code, message, hint) — a failing model is the expected, useful result of a
 * test, not an exception. Notably, a Bedrock AccessDenied mentioning
 * subscription/entitlement maps to a hint about AWS Marketplace model access
 * (first invocation of a 3P serverless model auto-subscribes only when the
 * invoking role carries aws-marketplace:Subscribe/ViewSubscriptions).
 *
 * Validation problems (unknown model, missing media, unsupported combination)
 * are 4xx as usual.
 */

import { Logger } from '@aws-lambda-powertools/logger';
import { readCallerAttribution } from './invoke.js';
import type { CallerAttribution } from '../../domain/events.js';
import { errorResponse, jsonResponse, newId } from '@medialake/utilities';
import { embedMany, generateText, type ModelMessage } from 'ai';
import { providerTokenCounts } from '../../infra/ai-usage.js';
import { safeAiSdkDownload } from '../../infra/ai-sdk-download.js';
import {
    NotFoundError,
    resolveModelReference,
} from '../../domain/catalog-resolver.js';
import { calculateCost } from '../../domain/cost-calculator.js';
import {
    classifyBedrockModel,
    contextWindowVariantBase,
    type BedrockStrategy,
} from '../../domain/bedrock-families.js';
import {
    deriveTestTypes,
    needsMedia as testNeedsMedia,
    pickDefaultTestType,
    testBlockReason,
    TEST_TYPES_NEEDING_MEDIA,
} from '../../domain/test-strategy.js';
import { EVENT_SOURCE, SCHEMA_VERSION, type InvocationType } from '../../domain/events.js';
import { mimeTypeForUrl } from '../../domain/ir-translator.js';
import type { ProviderCredentials, ResolvedModel, UsageQuantities } from '../../domain/models.js';
import { usesAwsIamAuth } from '../../domain/models.js';
import { ForbiddenError, validateModelPolicy } from '../../domain/policy-checker.js';
import { getModelPolicy, getProvider } from '../../infra/catalog-repository.js';
import {
    fetchImageBytes,
    nativeEmbedText,
    nativeImageEdit,
    nativeRerank,
} from '../../infra/bedrock-native.js';
import { invokeBedrockPegasus } from '../../infra/bedrock-pegasus-adapter.js';
import { publishEvent } from '../../infra/event-publisher.js';
import { resolveProviderCredentials } from '../../infra/integration-client.js';
import { embedSyncWithTwelveLabs } from '../../infra/twelvelabs-embed.js';
import { generateElevenLabsAudio } from '../../infra/elevenlabs-adapter.js';
import { writeInvocationRecord } from '../../infra/invocation-repository.js';
import { invokePegasus, PegasusError } from '../../infra/pegasus-adapter.js';
import {
    toAiSdkEmbeddingModel,
    toAiSdkModel,
    toBedrockInvocationId,
    withCallerSampling,
} from '../../infra/provider-adapters.js';
import { transcribe } from '../../infra/transcription-adapters.js';
import { TestModelRequestSchema, type TestType } from '../models.js';
import type { RouteHandler } from '../router.js';
import { isSignedPipelineNode, principalFrom } from '../../application/run-generation-cap.js';

const logger = new Logger({ serviceName: 'models-test' });

const DEFAULT_PROMPT =
    'Reply with one short sentence confirming you received this message.';
const DEFAULT_MEDIA_PROMPT = 'Briefly describe this media in one sentence.';
/** Short on purpose: audio tests are billed per input character. */
const DEFAULT_AUDIO_PROMPT = 'Media Lake test.';
const DEFAULT_MAX_TOKENS = 128;
const OUTPUT_PREVIEW_CHARS = 600;

/**
 * How long a single test invocation may take before it is abandoned.
 *
 * API Gateway hard-caps a REST integration at 29 seconds, so a slower model
 * (observed: `nvidia.nemotron-nano-9b-v2`) produced a bare `504` with no
 * verdict at all — the caller could not tell a slow model from a broken one.
 * Aborting under the gateway limit means the answer is always ours to give.
 */
const TEST_TIMEOUT_MS = 22_000;

/**
 * How much of the video a Bedrock Pegasus 1.5 test analyses, in seconds.
 *
 * Pegasus reads the whole video unless told otherwise, and its latency follows the
 * length analysed — not the size of the answer. Measured against a 19-minute news
 * programme in us-east-1 (2026-10-13): the whole video did not finish inside
 * {@link TEST_TIMEOUT_MS} (`PEGASUS_TIMEOUT`), while the first 60 s took about 12 s and
 * the first 300 s about 25 s. A test asks "does this model work", not "what is in
 * this programme", so it analyses a window that always fits; a long asset previously
 * made the model look broken. Bedrock accepts a window past the end of a short clip.
 *
 * Applied to Pegasus 1.5 only: Pegasus 1.2 refuses `start_time` / `end_time`
 * (`extra_forbidden`), so a 1.2 test still analyses the whole video.
 */
const PEGASUS_TEST_WINDOW_SEC = 60;

/** Whether a Bedrock Pegasus model accepts an analysis window (1.5 does, 1.2 does not). */
function pegasusAcceptsWindow(providerModelId: string): boolean {
    return /pegasus-1-5/i.test(providerModelId);
}


/** Structured test verdict returned in the `data` envelope. */
interface TestResult {
    ok: boolean;
    testType: TestType;
    latencyMs: number;
    provider: { id: string; modelId: string; region: string };
    output?: {
        textPreview?: string;
        embeddingDimensions?: number;
        imageGenerated?: boolean;
        segmentCount?: number;
        language?: string | null;
        /** Size of the generated audio (audio-generate); the bytes are not returned. */
        audioBytes?: number;
        contentType?: string | null;
    };
    /**
     * Measured billable quantities. A test invocation is a real, billed call, so
     * an image test that reported only `inputTokens: 0` was recorded as free —
     * the same silent zero the media dimensions exist to end.
     */
    usage?: UsageQuantities;
    error?: { code: string; message: string; hint?: string };
}

// ─── Error → hint mapping ─────────────────────────────────────────────

/** Map a provider error to a structured, actionable test failure. */
export function classifyProviderError(err: unknown): {
    code: string;
    message: string;
    hint?: string;
} {
    const message = err instanceof Error ? err.message : String(err);
    const name = err instanceof Error ? err.name : '';
    const combined = `${name} ${message}`;

    // A Pegasus adapter has already classified its failure — the code and the
    // message name the actual problem (wrong-Region bucket, oversized video).
    if (err instanceof PegasusError) {
        return { code: err.code, message };
    }

    if (
        /AccessDenied/i.test(combined) &&
        /marketplace|subscri|entitle|model access|use case|don'?t have access/i.test(combined)
    ) {
        return {
            code: 'MODEL_ACCESS_DENIED',
            message,
            hint:
                'The account is not subscribed to this model. Bedrock auto-subscribes on first ' +
                'invoke only when the invoking role has aws-marketplace:Subscribe and ' +
                'aws-marketplace:ViewSubscriptions. Anthropic ' +
                'models additionally require the one-time use-case form ' +
                '(PutUseCaseForModelAccess) and a valid payment method on the account.',
        };
    }
    if (/data retention mode/i.test(combined)) {
        return {
            code: 'MODEL_ACCESS_DENIED',
            message,
            hint:
                'This model requires a specific data-retention mode that is not enabled for the account. ' +
                'Enable the required retention setting for the model in Bedrock, or use a model that is.',
        };
    }
    if (/AccessDenied/i.test(combined)) {
        return {
            code: 'ACCESS_DENIED',
            message,
            hint: 'The service role is missing IAM permission for this invocation (bedrock:InvokeModel on this model/region).',
        };
    }
    if (/marked by provider as Legacy|is marked as legacy/i.test(combined)) {
        return {
            code: 'DEPRECATED_MODEL',
            message,
            hint: 'The provider has retired this model. Use its current replacement (for example a newer version of the same family) instead.',
        };
    }
    if (/ResourceNotFound|model not found|model identifier is invalid|provided model identifier/i.test(combined)) {
        return {
            code: 'MODEL_NOT_INVOCABLE',
            message,
            hint:
                'Bedrock has no on-demand endpoint for this model id. Context-window variants ' +
                '(ids ending in :18k/:48k/:200k/…) and PROVISIONED-only models cannot be invoked ' +
                'directly — test the base model id, or provision throughput for the variant.',
        };
    }
    if (/on-demand throughput|inference profile/i.test(combined)) {
        return {
            code: 'INFERENCE_PROFILE_REQUIRED',
            message,
            hint: 'This model only supports inference-profile invocation. Re-sync the provider catalog so its inference profiles are recorded, or invoke via a profile id (us., eu., apac., jp., au., ca. or global. prefix).',
        };
    }
    if (/abort|timed?.?out|ETIMEDOUT/i.test(combined)) {
        return {
            code: 'TIMEOUT',
            message: 'The model did not respond within the test budget',
            hint: 'API Gateway caps a synchronous request at 29s. This operation may simply be slow — retry, or run it from a pipeline where a longer timeout applies.',
        };
    }
    if (/ThrottlingException|TooManyRequests|429/i.test(combined)) {
        return {
            code: 'THROTTLED',
            message,
            hint: 'The provider throttled the request. Retry shortly.',
        };
    }
    if (/api key|unauthorized|401|invalid.*key/i.test(combined)) {
        return {
            code: 'INVALID_CREDENTIALS',
            message,
            hint: "The provider credential (Integration Service credentialRef) is missing or invalid for this provider.",
        };
    }
    if (/ValidationException|invalid request|malformed/i.test(combined)) {
        return {
            code: 'INVALID_REQUEST',
            message,
            hint: 'The model rejected the request shape — it may need a different test type (check its input/output modalities).',
        };
    }
    return { code: 'PROVIDER_ERROR', message };
}

// ─── Bedrock image-generate payloads ──────────────────────────────────

/** Minimal text-to-image payload for the known Bedrock image families. */
export function bedrockImagePayload(providerModelId: string, prompt: string): object | null {
    if (/^amazon\.(titan-image|nova-canvas)/.test(providerModelId)) {
        return {
            taskType: 'TEXT_IMAGE',
            textToImageParams: { text: prompt },
            imageGenerationConfig: { numberOfImages: 1, height: 512, width: 512 },
        };
    }
    if (/^stability\.stable-diffusion-xl/.test(providerModelId)) {
        return { text_prompts: [{ text: prompt }], width: 512, height: 512 };
    }
    if (/^stability\./.test(providerModelId)) {
        return { prompt, output_format: 'png' };
    }
    return null;
}

// ─── Route handler ────────────────────────────────────────────────────

export const testModel: RouteHandler = async (event, ctx, _params) => {
    const startTime = Date.now();
    const invocationId = newId();

    // A UI action (the AI Models screen's Test control). It makes real, billed provider
    // calls and writes no job, so the per-run generation cap never sees it: a pipeline
    // node may not use it.
    if (isSignedPipelineNode(principalFrom(ctx.rawClaims))) {
        return errorResponse(403, 'NOT_FOR_PIPELINES', 'Model test is not available to pipeline nodes');
    }

    // Parsed defensively: `apiMiddleware`'s onError only clears the request
    // context, so a SyntaxError from a malformed body escapes the Lambda and
    // API Gateway answers with an opaque 502 instead of a validation error.
    let body: unknown;
    try {
        body = event.body ? JSON.parse(event.body) : {};
    } catch {
        return errorResponse(400, 'INVALID_JSON', 'Request body is not valid JSON');
    }

    // This route serves one action, so it names itself rather than recording the
    // spend as anonymous. An explicit X-Source-Service still wins.
    const read = readCallerAttribution(event.headers, (body ?? {}) as Record<string, unknown>);
    const caller: CallerAttribution = {
        ...read,
        sourceService: read.sourceService ?? TEST_CALLER,
    };
    const parsed = TestModelRequestSchema.safeParse(body);
    if (!parsed.success) {
        const details = parsed.error.issues.map((i) => ({
            field: i.path.join('.'),            message: i.message,
        }));
        return errorResponse(422, 'VALIDATION_ERROR', 'Invalid request body', undefined, details);
    }
    const request = parsed.data;

    try {
        // Resolve through the same path invoke uses so policy + hydration apply.
        const resolvedModel = await resolveModelReference(
            {
                providerId: request.providerId,
                providerModelId: request.providerModelId,
                ...(request.region ? { region: request.region } : {}),
            },
            { tenantId: ctx.tenantId, userId: ctx.userId, correlationId: ctx.correlationId },
        );

        if (resolvedModel.status === 'removed') {
            return errorResponse(410, 'MODEL_REMOVED', `Model '${request.providerModelId}' has been removed`);
        }

        const policy = await getModelPolicy(ctx.tenantId);
        // This route tests a RAW provider model by definition — that is what an
        // administrator does before putting it behind an alias. So the
        // `requireNamedAlias` governance flag, which refuses direct references in
        // workflows, must not apply here or the flag would stop admins validating
        // the very models they are about to alias. Allow/block lists and the
        // training gate still apply unchanged.
        validateModelPolicy(policy, resolvedModel, { allowDirectReference: true });

        const supported = deriveTestTypes(resolvedModel);
        const testType =
            request.testType ?? pickDefaultTestType(supported, Boolean(request.media));
        if (!supported.includes(testType)) {
            return errorResponse(
                422,
                'UNSUPPORTED_TEST_TYPE',
                `Model '${request.providerModelId}' does not support test type '${testType}' ` +
                    `(supported: ${supported.join(', ')})`,
            );
        }

        // Preflight: some Bedrock model ids cannot be invoked synchronously at
        // all. The reason is derivable from catalog data (see
        // `domain/test-strategy.testBlockReason`), which is also published on
        // every catalog row so the UI can explain it before asking for an asset.
        const blocked = testBlockReason({
            providerId: resolvedModel.providerId,
            providerModelId: resolvedModel.providerModelId,
            inputModalities: resolvedModel.inputModalities ?? [],
            outputModalities: resolvedModel.outputModalities ?? [],
            inferenceTypesSupported: resolvedModel.inferenceTypesSupported,
            unsupportedReason: resolvedModel.unsupportedReason,
            access: resolvedModel.access,
        });
        if (blocked) {
            const result: TestResult = {
                ok: false,
                testType,
                latencyMs: Date.now() - startTime,
                provider: {
                    id: resolvedModel.providerId,
                    modelId: resolvedModel.providerModelId,
                    region: resolvedModel.region,
                },
                error: blocked,
            };
            await recordTestInvocation(ctx.tenantId, invocationId, resolvedModel, testType, result, caller);
            return jsonResponse(result);
        }

        const needsMedia = testNeedsMedia(testType);
        if (needsMedia && !request.media) {
            return errorResponse(
                422,
                'MEDIA_REQUIRED',
                `Test type '${testType}' requires 'media' — reference an asset so its resolved URL can be sent to the provider`,
            );
        }

        // Credentials (key-based providers authenticate via Integration Service;
        // IAM-auth providers have no credentialRef and never will).
        let credentials: ProviderCredentials | undefined = resolvedModel.credentials;
        if (!usesAwsIamAuth(resolvedModel.providerId)) {
            const provider = await getProvider(ctx.tenantId, resolvedModel.providerId);
            if (!provider?.credentialRef) {
                return errorResponse(
                    422,
                    'MISSING_CREDENTIALS',
                    `Provider '${resolvedModel.providerId}' has no credentialRef configured`,
                );
            }
            const resolved = await resolveProviderCredentials(provider.credentialRef, ctx.tenantId);
            credentials = resolved.credentials;
        }

        const result = await runTest(testType, resolvedModel, credentials, request, startTime);

        // Record the invocation (tests spend real money) — best effort.
        await recordTestInvocation(ctx.tenantId, invocationId, resolvedModel, testType, result, caller);

        return jsonResponse(result);
    } catch (error) {
        if (error instanceof NotFoundError) {
            return errorResponse(404, error.code, error.message);
        }
        if (error instanceof ForbiddenError) {
            return errorResponse(403, error.code, error.message);
        }
        const errMsg = error instanceof Error ? error.message : String(error);
        logger.error('Model test failed unexpectedly', { error: errMsg });
        return errorResponse(500, 'INTERNAL_ERROR', 'Model test failed');
    }
};

// ─── Test runners ─────────────────────────────────────────────────────

async function runTest(
    testType: TestType,
    model: ResolvedModel,
    credentials: ProviderCredentials | undefined,
    request: {
        prompt?: string;
        maxTokens?: number;
        temperature?: number;
        media?: {
            url: string;
            mediaType: 'image' | 'video' | 'audio' | 'document';
            s3Uri?: string;
            bucketOwner?: string;
        };
    },
    startTime: number,
): Promise<TestResult> {
    const providerInfo = {
        id: model.providerId,
        modelId: model.providerModelId,
        region: model.region,
    };
    const fail = (err: unknown): TestResult => ({
        ok: false,
        testType,
        latencyMs: Date.now() - startTime,
        provider: providerInfo,
        error: classifyProviderError(err),
    });

    try {
        switch (testType) {
            case 'chat':
            case 'multimodal': {
                const prompt =
                    request.prompt ?? (testType === 'chat' ? DEFAULT_PROMPT : DEFAULT_MEDIA_PROMPT);
                const messages: ModelMessage[] =
                    testType === 'multimodal' && request.media
                        ? [
                              {
                                  role: 'user',
                                  content: [
                                      { type: 'text', text: prompt },
                                      request.media.mediaType === 'image'
                                          ? {
                                                type: 'image',
                                                image: new URL(request.media.url),
                                                mediaType: mimeTypeForUrl(
                                                    request.media.url,
                                                    request.media.mediaType,
                                                ),
                                            }
                                          : {
                                                type: 'file',
                                                data: new URL(request.media.url),
                                                mediaType: mimeTypeForUrl(
                                                    request.media.url,
                                                    request.media.mediaType,
                                                ),
                                            },
                                  ],
                              },
                          ]
                        : [{ role: 'user', content: prompt }];

                const aiModel = withCallerSampling(
                    toAiSdkModel(model, credentials),
                    request.temperature,
                );
                const result = await generateText({
                    model: aiModel,
                    messages,
                    maxOutputTokens: request.maxTokens ?? DEFAULT_MAX_TOKENS,
                    temperature: request.temperature,
                    abortSignal: AbortSignal.timeout(TEST_TIMEOUT_MS),
                    // request.media.url is caller-supplied: download it via safe fetch.
                    experimental_download: safeAiSdkDownload,
                });
                return {
                    ok: true,
                    testType,
                    latencyMs: Date.now() - startTime,
                    provider: providerInfo,
                    output: { textPreview: result.text.slice(0, OUTPUT_PREVIEW_CHARS) },
                    usage: {
                        inputTokens: providerTokenCounts(result.usage).promptTokens ?? 0,
                        outputTokens: providerTokenCounts(result.usage).completionTokens ?? 0,
                    },
                };
            }

            case 'embed': {
                // Cohere / Nova multimodal / Marengo each need their own native
                // body; the AI SDK only speaks Titan-shaped embeddings, so it
                // failed on all of them with a schema error.
                if (
                    model.providerId === 'bedrock' &&
                    classifyBedrockModel({
                        providerModelId: model.providerModelId,
                        inputModalities: model.inputModalities ?? [],
                        outputModalities: model.outputModalities ?? [],
                    }) === 'native-embed'
                ) {
                    const native = await nativeEmbedText(
                        model,
                        request.prompt ?? 'media lake model connectivity test',
                    );
                    return {
                        ok: native.dimensions > 0,
                        testType,
                        latencyMs: Date.now() - startTime,
                        provider: providerInfo,
                        output: { embeddingDimensions: native.dimensions },
                        // No usage recorded: the native embed response carries no
                        // token count, and `inputTokens: 0` would read as a measured
                        // zero and price this real call as free.
                        usage: {},
                        ...(native.dimensions > 0
                            ? {}
                            : {
                                  error: {
                                      code: 'EMPTY_RESPONSE',
                                      message: 'The model returned no embedding vector',
                                  },
                              }),
                    };
                }

                if (model.providerId === 'twelvelabs') {
                    const saas = await embedSyncWithTwelveLabs({
                        credentials,
                        providerModelId: model.providerModelId,
                        item: {
                            id: 'test',
                            modality: 'text',
                            content: { text: request.prompt ?? 'media lake model connectivity test' },
                        },
                    });
                    return {
                        ok: saas.vector.length > 0,
                        testType,
                        latencyMs: Date.now() - startTime,
                        provider: providerInfo,
                        output: { embeddingDimensions: saas.vector.length },
                        usage: saas.inputTokens !== undefined ? { inputTokens: saas.inputTokens } : {},
                    };
                }

                const embeddingModel = toAiSdkEmbeddingModel(model, credentials);
                const result = await embedMany({
                    model: embeddingModel,
                    values: [request.prompt ?? 'media lake model connectivity test'],
                });
                return {
                    ok: true,
                    testType,
                    latencyMs: Date.now() - startTime,
                    provider: providerInfo,
                    output: { embeddingDimensions: result.embeddings[0]?.length ?? 0 },
                    usage:
                        typeof result.usage?.tokens === 'number'
                            ? { inputTokens: result.usage.tokens }
                            : {},
                };
            }

            case 'rerank': {
                const query = request.prompt ?? 'What is the capital of France?';
                const rerank = await nativeRerank(model, query, [
                    'Paris is the capital and most populous city of France.',
                    'Berlin is the capital of Germany.',
                    'The Nile is a river in Africa.',
                ]);
                return {
                    ok: rerank.resultCount > 0,
                    testType,
                    latencyMs: Date.now() - startTime,
                    provider: providerInfo,
                    output: {
                        textPreview:
                            rerank.topScore !== null
                                ? `Ranked ${rerank.resultCount} documents; top relevance ${rerank.topScore.toFixed(4)}`
                                : `Ranked ${rerank.resultCount} documents`,
                    },
                    // Cohere Rerank is billed per QUERY (published per 1,000), not per
                    // token. Recorded as one request; a zeroed token pair priced this
                    // call at exactly $0 on any token-priced row.
                    usage: { requests: 1 },
                    ...(rerank.resultCount > 0
                        ? {}
                        : {
                              error: {
                                  code: 'EMPTY_RESPONSE',
                                  message: 'The model returned no ranked results',
                              },
                          }),
                };
            }

            case 'image-edit': {
                // Image-to-image ops need the referenced asset's BYTES, not a
                // URL: Bedrock's Stability schema takes base64 image fields.
                const imageBytes = await fetchImageBytes(request.media!.url);
                const edit = await nativeImageEdit(
                    model,
                    imageBytes,
                    request.prompt ?? 'a crisp, well-lit version of this image',
                    // A smoke test claims only that the endpoint accepts the call,
                    // so the source image may stand in for a mask or style image.
                    { allowSelfCompanion: true },
                );
                return {
                    ok: edit.imageGenerated,
                    testType,
                    latencyMs: Date.now() - startTime,
                    provider: providerInfo,
                    output: { imageGenerated: edit.imageGenerated },
                    usage: { images: edit.imageGenerated ? 1 : 0 },
                    ...(edit.imageGenerated
                        ? {}
                        : {
                              error: {
                                  code: 'EMPTY_RESPONSE',
                                  message: `The model returned no image${edit.finishReason ? ` (finish reason: ${edit.finishReason})` : ''}`,
                              },
                          }),
                };
            }

            case 'transcribe': {
                const transcription = await transcribe(model, credentials, {
                    audioUrl: request.media!.url,
                });
                return {
                    ok: true,
                    testType,
                    latencyMs: Date.now() - startTime,
                    provider: providerInfo,
                    output: {
                        textPreview: transcription.text.slice(0, OUTPUT_PREVIEW_CHARS),
                        segmentCount: transcription.segments.length,
                        language: transcription.language,
                    },
                    // Absent when the provider returned no timings — unmeasured, which
                    // the calculator reports as unknown rather than free.
                    usage:
                        transcription.durationSeconds != null
                            ? { audioSeconds: transcription.durationSeconds }
                            : {},
                };
            }

            case 'video-analyze': {
                // Pegasus hosted on BEDROCK is a different transport from the
                // TwelveLabs SaaS API: `InvokeModel` with inputPrompt + mediaSource,
                // the video read from S3 in this Region.
                if (model.providerId === 'bedrock') {
                    const s3Uri = request.media!.s3Uri;
                    if (!s3Uri) {
                        return {
                            ok: false,
                            testType,
                            latencyMs: Date.now() - startTime,
                            provider: providerInfo,
                            error: {
                                code: 'S3_URI_REQUIRED',
                                message:
                                    'Bedrock-hosted Pegasus reads the video from S3; the referenced asset did not resolve to an S3 location',
                                hint: 'Pick a video asset stored in a bucket this account can read.',
                            },
                        };
                    }
                    const native = await invokeBedrockPegasus({
                        request: {
                            model,
                            credentials: {},
                            prompt: request.prompt ?? DEFAULT_MEDIA_PROMPT,
                            mediaSources: [{ name: 'main', url: s3Uri, type: 'video' }],
                            // Bedrock's floor is 512; the adapter raises a smaller value.
                            maxTokens: request.maxTokens ?? DEFAULT_MAX_TOKENS,
                            // Pegasus accepts 0..1, the test form allows up to 2.
                            ...(request.temperature !== undefined
                                ? { temperature: Math.min(1, request.temperature) }
                                : {}),
                            // Bound the analysis so a long asset still answers inside the
                            // gateway limit — see PEGASUS_TEST_WINDOW_SEC.
                            ...(pegasusAcceptsWindow(model.providerModelId)
                                ? { startTime: 0, endTime: PEGASUS_TEST_WINDOW_SEC }
                                : {}),
                        },
                        bucketOwner:
                            request.media!.bucketOwner ??
                            (process.env.MEDIA_BUCKET_OWNER_ACCOUNT_ID || undefined),
                        deadlineAt: startTime + TEST_TIMEOUT_MS,
                        stream: false,
                    });
                    return {
                        ok: native.text.length > 0,
                        testType,
                        latencyMs: Date.now() - startTime,
                        provider: { ...providerInfo, modelId: native.invokedModelId },
                        output: { textPreview: native.text.slice(0, OUTPUT_PREVIEW_CHARS) },
                        // Output tokens only: Pegasus also bills per second of video, which
                        // the test does not know, so its cost resolves as unknown, not $0.
                        usage: native.outputTokensMeasured
                            ? { outputTokens: native.usage.completionTokens }
                            : {},
                    };
                }

                const result = await invokePegasus({
                    model,
                    credentials: credentials ?? {},
                    prompt: request.prompt ?? DEFAULT_MEDIA_PROMPT,
                    mediaSources: [{ name: 'main', url: request.media!.url, type: 'video' }],
                    maxTokens: request.maxTokens ?? DEFAULT_MAX_TOKENS,
                });
                return {
                    ok: true,
                    testType,
                    latencyMs: Date.now() - startTime,
                    provider: providerInfo,
                    output: {
                        textPreview: result.text.slice(0, OUTPUT_PREVIEW_CHARS),
                        segmentCount: result.segments.length,
                    },
                    usage: {
                        inputTokens: result.usage.promptTokens,
                        outputTokens: result.usage.completionTokens,
                    },
                };
            }

            case 'audio-generate': {
                if (model.providerId !== 'elevenlabs') {
                    return {
                        ok: false,
                        testType,
                        latencyMs: Date.now() - startTime,
                        provider: providerInfo,
                        error: {
                            code: 'UNSUPPORTED_TEST',
                            message: `Automated audio-generation tests are only implemented for ElevenLabs (got '${model.providerId}')`,
                            hint: 'Test this model through its pipeline node or the generate/audio endpoint.',
                        },
                    };
                }
                // Deliberately tiny: a test is a real, billed call, and ElevenLabs
                // bills text-to-speech and sound effects per input character.
                const audio = await generateElevenLabsAudio(model, credentials, {
                    prompt: request.prompt ?? DEFAULT_AUDIO_PROMPT,
                    // Sound effects honour a duration; TTS ignores it.
                    durationSeconds: 1,
                });
                return {
                    ok: audio.bytes.length > 0,
                    testType,
                    latencyMs: Date.now() - startTime,
                    provider: providerInfo,
                    output: { audioBytes: audio.bytes.length, contentType: audio.contentType },
                    usage: audio.characters != null ? { characters: audio.characters } : {},
                };
            }

            case 'image-generate': {
                if (model.providerId !== 'bedrock') {
                    return {
                        ok: false,
                        testType,
                        latencyMs: Date.now() - startTime,
                        provider: providerInfo,
                        error: {
                            code: 'UNSUPPORTED_TEST',
                            message: `Automated image-generation tests are only implemented for Bedrock (got '${model.providerId}')`,
                            hint: 'Test this model through its pipeline node or the generate/image endpoint.',
                        },
                    };
                }
                const payload = bedrockImagePayload(
                    model.providerModelId,
                    request.prompt ?? 'A small blue circle on a white background',
                );
                if (!payload) {
                    return {
                        ok: false,
                        testType,
                        latencyMs: Date.now() - startTime,
                        provider: providerInfo,
                        error: {
                            code: 'UNSUPPORTED_TEST',
                            message: `No known text-to-image request shape for '${model.providerModelId}'`,
                        },
                    };
                }
                const { BedrockRuntimeClient, InvokeModelCommand } = await import(
                    '@aws-sdk/client-bedrock-runtime'
                );
                const client = new BedrockRuntimeClient({
                    region: model.region || process.env.AWS_REGION || 'us-east-1',
                });
                const response = await client.send(
                    new InvokeModelCommand({
                        modelId: toBedrockInvocationId(model),
                        body: new TextEncoder().encode(JSON.stringify(payload)),
                        contentType: 'application/json',
                        accept: 'application/json',
                    }),
                    // Same deadline the chat path uses. Image generation is the
                    // slowest mode here, so without it a stalled model burns the
                    // whole Lambda budget and returns a bare timeout instead of a
                    // verdict the caller can act on.
                    { abortSignal: AbortSignal.timeout(TEST_TIMEOUT_MS) },
                );
                const parsedBody = JSON.parse(new TextDecoder().decode(response.body)) as Record<
                    string,
                    unknown
                >;
                const generated = Boolean(
                    (parsedBody.images as unknown[] | undefined)?.length ||
                        (parsedBody.artifacts as unknown[] | undefined)?.length ||
                        parsedBody.image,
                );
                return {
                    ok: generated,
                    testType,
                    latencyMs: Date.now() - startTime,
                    provider: providerInfo,
                    output: { imageGenerated: generated },
                    usage: { images: generated ? 1 : 0 },
                    ...(generated
                        ? {}
                        : {
                              error: {
                                  code: 'EMPTY_RESPONSE',
                                  message: 'The model returned no image data',
                              },
                          }),
                };
            }
        }
    } catch (err) {
        return fail(err);
    }
}

// ─── Invocation record + event ────────────────────────────────────────

const TEST_INVOCATION_TYPES: Record<TestType, InvocationType> = {
    chat: 'chat',
    multimodal: 'chat',
    embed: 'embedding',
    transcribe: 'audio_transcription',
    'video-analyze': 'video_analysis',
    'image-generate': 'image_generation',
    'image-edit': 'image_process',
    // Rerank is not a distinct billing shape in the invocation vocabulary; it
    // is an embedding-class retrieval call.
    rerank: 'embedding',
    'audio-generate': 'audio_generation',
};

/**
 * Caller recorded for a test run that did not name one.
 *
 * `/models/test` exists to serve one action — the Test control on the AI Models
 * screen — so unlike `/models/invoke`, which anything may call, this route knows who
 * its caller is and says so rather than recording the spend as anonymous. An
 * explicit `X-Source-Service` still wins, so a different client using this route can
 * identify itself.
 */
export const TEST_CALLER = 'models-service-test';

async function recordTestInvocation(
    tenantId: string,
    invocationId: string,
    model: ResolvedModel,
    testType: TestType,
    result: TestResult,
    caller: CallerAttribution,
): Promise<void> {
    // Exactly what the test measured. A test invocation is a real, billed call, so
    // an unmeasured one is recorded as unknown rather than as zero usage.
    const usage = result.usage ?? {};
    const cost = calculateCost(model, usage);
    const executedAt = new Date().toISOString();
    const invocationType = TEST_INVOCATION_TYPES[testType];

    await Promise.allSettled([
        writeInvocationRecord({
            tenantId,
            invocationId,
            logicalModelId: model.modelId,
            aliasId: null,
            routeIndex: null,
            provider: model.providerId,
            providerModelId: model.providerModelId,
            region: model.region,
            invocationType,
            mode: 'sync',
            ...caller,
            usage,
            cost: {
                totalCost: cost.totalCost,
                currency: cost.currency,
                appliedRates: cost.appliedRates,
                unpricedUnits: cost.unpricedUnits,
                reason: cost.reason,
            },
            latencyMs: result.latencyMs,
            retryCount: 0,
            routesTried: [],
            status: result.ok ? 'success' : 'error',
            errorCode: result.error?.code ?? null,
            executedAt,
        }).catch((err) => {
            logger.error('Failed to write test invocation record', { error: String(err) });
        }),
        result.ok
            ? publishEvent({
                  source: EVENT_SOURCE,
                  detailType: 'ModelInvoked',
                  schemaVersion: SCHEMA_VERSION,
                  tenantId,
                  timestamp: executedAt,
                  invocationId,
                  logicalModelId: model.modelId,
                  provider: model.providerId,
                  providerModelId: model.providerModelId,
                  invocationType,
                  usage,
                  cost,
                  latencyMs: result.latencyMs,
                  retryCount: 0,
                  aliasId: null,
                  routeIndex: null,
                  region: model.region,
              }).catch((err) => {
                  logger.error('Failed to publish ModelInvoked event', { error: String(err) });
              })
            : Promise.resolve(),
    ]);
}

// Re-exported so the route stays the single import site for callers/tests.
export { deriveTestTypes, pickDefaultTestType, TEST_TYPES_NEEDING_MEDIA };
