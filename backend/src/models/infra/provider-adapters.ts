/**
 * Vercel AI SDK provider instantiation — maps ResolvedModel to AI SDK model instances.
 *
 * Bedrock uses `@ai-sdk/amazon-bedrock` with IAM credentials (region-aware).
 * Fireworks, fal, Custom, and Internal use `@ai-sdk/openai` (OpenAI-compatible),
 * with fal's non-standard `Authorization: Key` scheme corrected here.
 *
 * TwelveLabs is deliberately NOT mappable: Pegasus is not a chat completion API,
 * and it is reached through `infra/pegasus-adapter.ts` instead.
 *
 * AWS SDK imports are allowed in infra/ layer.
 *
 */

import { createAmazonBedrock } from '@ai-sdk/amazon-bedrock';
import { createOpenAI } from '@ai-sdk/openai';
import { wrapLanguageModel, type EmbeddingModel, type ImageModel } from 'ai';
import { selectInferenceTarget, stripInferenceProfilePrefix } from '../domain/inference-profile.js';
import type { ProviderCredentials, ResolvedModel } from '../domain/models.js';
import { endUserFields } from '../domain/end-user.js';
import { AudioShakeApiError } from './audioshake-client.js';

/**
 * A provider model instance (never a bare id string: in AI SDK 7 a string
 * `LanguageModel` is routed to the Vercel AI Gateway, which this service never uses).
 */
export type ProviderLanguageModel = ReturnType<typeof wrapLanguageModel>;

/** Default Fireworks.AI base URL for OpenAI-compatible API */
const FIREWORKS_BASE_URL = 'https://api.fireworks.ai/inference/v1';

/** fal.ai's OpenAI-compatible chat proxy. */
const FAL_BASE_URL = 'https://fal.run/fal-ai/any-llm/openai/v1';

/**
 * Meta Model API. One base URL serves chat, images and speech-to-text.
 *
 * Hardcoded rather than configured because it is a published property of the
 * service, not a tenant's deployment choice — the same reason the Fireworks URL
 * above is. A tenant may still override it through the credential's `endpoint`
 * (for a gateway or a regional edge), which is why every read of this goes through
 * `credentials?.endpoint ?? META_BASE_URL`.
 */
export const META_BASE_URL = 'https://api.meta.ai/v1';

/** Default internal model service base URL (from env) */
const INTERNAL_BASE_URL = process.env.INTERNAL_MODEL_ENDPOINT ?? 'http://localhost:8080/v1';

/**
 * The refusal for an AudioShake model reached through a surface AudioShake lacks.
 *
 * Typed, unlike the plain errors the other refusal arms throw, because AudioShake
 * models are reached from queued jobs: an unclassified error is a retryable 500 to
 * the worker, which would re-drive a call that can never succeed. As a non-retryable
 * 422 it fails once, naming the model and the surface.
 */
function audioShakeSurfaceRefusal(model: ResolvedModel, detail: string): AudioShakeApiError {
    return new AudioShakeApiError(`AudioShake model '${model.providerModelId}' ${detail}`, {
        statusCode: 422,
        retryable: false,
        code: 'AUDIOSHAKE_SURFACE_UNSUPPORTED',
    });
}

/**
 * Map a resolved model to a Vercel AI SDK ProviderLanguageModel instance.
 *
 * @param resolvedModel - The resolved logical model with provider info
 * @param credentials - Optional provider credentials (API key, endpoint) for non-Bedrock providers
 * @returns A ProviderLanguageModel instance ready for `generateText()` / `streamText()`
 * @throws Error if the provider type is unsupported
 */
/**
 * Map a resolved model to a Vercel AI SDK text-embedding model instance.
 *
 * Separate from {@link toAiSdkModel} because a provider's chat model and its
 * embedding model are different objects implementing different interfaces:
 * `embedMany()` calls `doEmbed()`, which exists only on `EmbeddingModelV1`.
 * Passing the chat model in (what the sync embed path used to do) fails at
 * runtime inside the SDK with `t.doEmbed is not a function` — found live on
 * the first real embedding run.
 *
 * @param resolvedModel - The resolved logical model with provider info
 * @param credentials - Optional provider credentials for non-Bedrock providers
 * @returns An `EmbeddingModel<string>` ready for `embed()` / `embedMany()`
 * @throws Error if the provider cannot produce text embeddings
 */
export function toAiSdkEmbeddingModel(
    resolvedModel: ResolvedModel,
    credentials?: ProviderCredentials,
): Exclude<EmbeddingModel, string> {
    switch (resolvedModel.providerId) {
        case 'bedrock':
            return createAmazonBedrock({ region: resolvedModel.region }).embedding(
                toBedrockInvocationId(resolvedModel),
            );
        case 'fireworks':
        case 'fal':
        case 'custom':
        case 'internal': {
            // Every non-Bedrock provider here is reached through the
            // OpenAI-compatible surface, so one branch covers them; each still
            // needs its own key/endpoint resolution, which the chat factories
            // already own — reuse them rather than duplicating that logic.
            const openai = openAiCompatibleProvider(resolvedModel, credentials);
            return openai.embedding(resolvedModel.providerModelId);
        }
        case 'meta':
            // Named rather than left to `default`, and NOT folded into the
            // OpenAI-compatible arm above. Meta Model API publishes no embeddings
            // model at all — Muse Spark is text-out, Muse Image is image-out, Muse
            // Voice Transcribe is speech-to-text — so `openai.embedding(id)` would
            // build a client that 404s at request time against an endpoint that does
            // not exist. Saying so here means the failure names the real reason
            // instead of surfacing as a provider outage.
            throw new Error(
                `Meta model '${resolvedModel.providerModelId}' has no embedding surface; ` +
                    'Meta Model API publishes no embeddings model. Use a Bedrock or ' +
                    'internal embedding model instead.',
            );
        case 'twelvelabs':
            // Marengo embeds video/audio/image, but ONLY through Bedrock
            // StartAsyncInvoke (see infra/marengo-embed.ts) — it implements no
            // synchronous embedding API. Say so instead of failing deep in the
            // SDK.
            throw new Error(
                `TwelveLabs model '${resolvedModel.providerModelId}' has no synchronous embedding API; ` +
                    'it is reached through the asynchronous media-embedding path',
            );
        case 'elevenlabs':
            // ElevenLabs publishes no embeddings model at all — it is an audio
            // generation and speech-to-text provider. `openai.embedding(id)` would
            // build a client that 404s at request time against an endpoint that does
            // not exist, so name the real reason here.
            throw new Error(
                `ElevenLabs model '${resolvedModel.providerModelId}' has no embedding surface; ` +
                    'ElevenLabs publishes no embeddings model. Use a Bedrock or internal ' +
                    'embedding model instead.',
            );
        case 'audioshake':
            // AudioShake publishes no embeddings model either — it separates,
            // transcribes and analyses audio through asynchronous tasks — so an
            // OpenAI-compatible client would be built for an endpoint that does not
            // exist. Refused with a typed 422 so the caller is told to pick another
            // model rather than a job re-driving a call that can never succeed.
            throw audioShakeSurfaceRefusal(
                resolvedModel,
                'has no embedding surface; AudioShake publishes no embeddings model. Use a ' +
                    'Bedrock or internal embedding model instead.',
            );
        default:
            throw new Error(`Unsupported provider: ${resolvedModel.providerId}`);
    }
}

/** Who a request is for, so providers that support it can attribute abuse per user. */
export interface EndUserContext {
    tenantId: string;
    userId?: string | null;
}

/**
 * A `fetch` that adds the provider's end-user field to every JSON request body.
 *
 * The AI SDK's OpenAI chat model exposes only the deprecated `user` setting, and
 * Meta wants `safety_identifier` on chat; wrapping fetch sets whichever field the
 * provider declares (domain/end-user.ts) without forking the SDK. A body that is not
 * JSON is passed through untouched.
 */
function withEndUserFields(
    providerId: string,
    endUser: EndUserContext | undefined,
): typeof globalThis.fetch | undefined {
    if (!endUser) return undefined;
    const fields = endUserFields(providerId, 'chat', endUser.tenantId, endUser.userId);
    if (Object.keys(fields).length === 0) return undefined;
    return async (input, init) => {
        if (init?.body && typeof init.body === 'string') {
            try {
                const body = JSON.parse(init.body) as Record<string, unknown>;
                return globalThis.fetch(input, {
                    ...init,
                    body: JSON.stringify({ ...body, ...fields }),
                });
            } catch {
                // Not JSON: leave it alone.
            }
        }
        return globalThis.fetch(input, init);
    };
}

export function toAiSdkModel(
    resolvedModel: ResolvedModel,
    credentials?: ProviderCredentials,
    endUser?: EndUserContext,
): ProviderLanguageModel {
    switch (resolvedModel.providerId) {
        case 'bedrock':
            return createBedrockModel(resolvedModel);
        case 'fireworks':
            return createFireworksModel(resolvedModel, credentials, endUser);
        case 'meta':
            return createMetaModel(resolvedModel, credentials, endUser);
        case 'fal':
            return createFalModel(resolvedModel, credentials);
        case 'twelvelabs':
            // Pegasus has no `ProviderLanguageModel` representation at all — no
            // messages, no roles, no tool protocol. It is reached through
            // `invokePegasus` on the `video-analyze` path, which short-circuits
            // before this function. Arriving here means a Pegasus model was
            // referenced from a chat invocation, and a wrapper that pretended
            // otherwise would fail deep inside the SDK with an unreadable error.
            throw new Error(
                `TwelveLabs model '${resolvedModel.providerModelId}' cannot be invoked as a chat completion; use mode 'video-analyze'`,
            );
        case 'elevenlabs':
            // ElevenLabs has no chat surface — its models are text-to-speech, sound
            // effects, music (audio out) and Scribe (speech-to-text). A text-to-speech
            // invocation goes through the audio-generation job path and a Scribe one
            // through the transcribe path, both of which short-circuit before this
            // function. Arriving here means an ElevenLabs model was referenced from a
            // chat invocation.
            throw new Error(
                `ElevenLabs model '${resolvedModel.providerModelId}' cannot be invoked as a chat completion; ` +
                    "use mode 'audio-generate' for text-to-speech, sound effects or music, or " +
                    "'audio-transcribe' for a scribe_* model",
            );
        case 'audioshake':
            // AudioShake has no chat surface: a request is one media source plus a
            // list of model targets, answered asynchronously with stems, transcripts
            // or analysis JSON. Its models are reached only through the asynchronous
            // audio modes, which never call this function — arriving here means one
            // was referenced from a chat invocation.
            throw audioShakeSurfaceRefusal(
                resolvedModel,
                'cannot be invoked as a chat completion; AudioShake models run as asynchronous ' +
                    "tasks through the audio modes ('audio-separate', 'audio-diarize', " +
                    "'audio-detect-music', 'audio-identify-music')",
            );
        case 'custom':
            return createCustomModel(resolvedModel, credentials);
        case 'internal':
            return createInternalModel(resolvedModel, credentials);
        default:
            throw new Error(`Unsupported provider: ${resolvedModel.providerId}`);
    }
}


/**
 * Wrap a model so an UNREQUESTED sampling temperature is never sent.
 *
 * The Vercel AI SDK v4 injects `temperature: 0` whenever the caller leaves it
 * unset (`prepareCallSettings`: "TODO v5 remove default 0 for temperature").
 * Newer Anthropic models reject the parameter outright — Bedrock answers
 * ``ValidationException: `temperature` is deprecated for this model`` — so
 * every call to them failed even though nothing asked for a temperature.
 * Verified live: dropping the field makes the same model answer normally.
 *
 * The middleware only removes the value the SDK invented; an explicit caller
 * temperature is passed through untouched (and if the model rejects it, that
 * error is now the caller's own doing and is reported as such).
 *
 * @param model - the provider model to wrap
 * @param callerTemperature - the temperature the CALLER supplied, if any
 */
export function withCallerSampling(
    model: ProviderLanguageModel,
    callerTemperature: number | undefined,
): ProviderLanguageModel {
    if (callerTemperature !== undefined) return model;
    return wrapLanguageModel({
        model,
        middleware: {
            transformParams: async ({ params }) => {
                const { temperature: _injected, ...rest } = params;
                return rest as typeof params;
            },
        },
    });
}

/**
 * Strip a cross-region inference-profile prefix, yielding the catalog id.
 *
 * The exact inverse of {@link toBedrockInvocationId}, and it exists because that
 * function's contract has a second half nothing implemented: the catalog stores
 * the BARE foundation-model id and pricing keys on it, but a caller reporting
 * what it consumed reports the id it actually invoked — which for any
 * `INFERENCE_PROFILE`-only model (Claude 3.5+/4, i.e. the common case) is the
 * prefixed profile id. Looking that up directly misses, so the rate came back
 * empty and the consumption was recorded PRICING_UNAVAILABLE. Model spend, the
 * largest line in an agent's cost, silently priced at zero.
 *
 * Prefix-only, and it knows every system-defined prefix including `global.`. An
 * ARN is returned untouched, since an inference-profile ARN does not carry a bare
 * model id that could be recovered by trimming a prefix.
 */
export function toCatalogModelId(providerModelId: string): string {
    return stripInferenceProfilePrefix(providerModelId);
}

/**
 * The id to invoke a Bedrock model with: the bare foundation-model id, or the
 * system-defined inference profile the model requires.
 *
 * Some models (e.g. Claude 3.5+/4, TwelveLabs Pegasus 1.5) are
 * `INFERENCE_PROFILE`-only and reject on-demand invocation with the bare id. The
 * profile is the one the catalog sync DISCOVERED for the model's Region —
 * geographic before global — because the prefix is not derivable from the Region
 * (Pegasus 1.5 has no `eu.` profile). See `domain/inference-profile.ts`; a
 * `global` route is only reached after the tenant policy has permitted it.
 *
 * The stored catalog id stays the bare foundation-model id (pricing/cost keys
 * depend on it); the mapping happens only here, at invoke time.
 */
export function toBedrockInvocationId(model: ResolvedModel): string {
    return selectInferenceTarget(model).id;
}

/**
 * Create a Bedrock model using IAM credentials.
 * Region is taken from the model's region field.
 */
function createBedrockModel(model: ResolvedModel): ProviderLanguageModel {
    const provider = createAmazonBedrock({
        region: model.region,
    });
    return provider(toBedrockInvocationId(model));
}

/**
 * Map a resolved model to an SDK **image** model.
 *
 * Separate from {@link toAiSdkModel} because the two SDK surfaces are different
 * types, not interchangeable objects: `generateImage()` reads a discriminator off
 * the model that a `ProviderLanguageModel` does not carry. The image path previously
 * passed a language model through
 * `as unknown as Parameters<typeof generateImage>[0]['model']`, and that cast is
 * exactly what let it compile — every Bedrock image job then failed at runtime
 * with `Cannot read properties of undefined (reading 'type')`, which names
 * nothing and points nowhere. Returning the right type means the compiler
 * catches the next such mistake instead of a queued job discovering it.
 *
 * Only Bedrock is handled here. fal image endpoints never reach this function —
 * `image-generator.ts` short-circuits them into `fal-media-adapter.ts` because
 * they have no SDK image surface at all — and no other provider in the catalog
 * declares an image output.
 */
export function toAiSdkImageModel(resolvedModel: ResolvedModel): ImageModel {
    switch (resolvedModel.providerId) {
        case 'bedrock': {
            const provider = createAmazonBedrock({ region: resolvedModel.region });
            return provider.imageModel(toBedrockInvocationId(resolvedModel));
        }
        case 'audioshake':
            // Named rather than left to `default`, so the refusal is typed (422, not
            // retried) and says what AudioShake is: it processes audio it is given and
            // generates no images at all.
            throw audioShakeSurfaceRefusal(
                resolvedModel,
                'has no image-generation surface; AudioShake processes audio and generates no images',
            );
        default:
            // Named rather than cast: an unsupported provider must fail before a
            // job is billed, with the provider and model in the message.
            throw new Error(
                `Provider '${resolvedModel.providerId}' has no image-generation surface ` +
                    `(model '${resolvedModel.providerModelId}')`,
            );
    }
}

/**
 * Build the OpenAI-compatible provider for every non-Bedrock provider.
 *
 * Chat models are always taken with `.chat(id)`: since AI SDK 5 the provider's
 * default call targets OpenAI's Responses API, which Fireworks, Meta, fal and the
 * internal service do not serve — they speak Chat Completions.
 *
 * One place owns each provider's base URL, credential requirement and auth
 * scheme, so the chat factories below and the embedding path resolve them
 * identically — an embedding call can never disagree with a chat call about
 * where a provider lives or how it authenticates.
 */
function openAiCompatibleProvider(
    model: ResolvedModel,
    credentials?: ProviderCredentials,
    endUser?: EndUserContext,
): ReturnType<typeof createOpenAI> {
    const apiKey = credentials?.apiKey;
    const fetch = withEndUserFields(model.providerId, endUser);

    switch (model.providerId) {
        case 'fireworks':
            if (!apiKey) {
                throw new Error('Fireworks provider requires an API key from Integration Service');
            }
            return createOpenAI({
                baseURL: credentials?.endpoint ?? FIREWORKS_BASE_URL,
                apiKey,
                ...(fetch ? { fetch } : {}),
            });
        case 'meta':
            if (!apiKey) {
                throw new Error('Meta provider requires an API key from Integration Service');
            }
            // Plain bearer auth on an OpenAI-compatible surface, so nothing beyond the
            // base URL distinguishes it from Fireworks here. Kept as its own arm rather
            // than folded in with fireworks because the two do not share a URL, and a
            // future divergence (a header, a compatibility level) should have somewhere
            // to go that is not an `if` inside a shared branch.
            return createOpenAI({
                baseURL: credentials?.endpoint ?? META_BASE_URL,
                apiKey,
                ...(fetch ? { fetch } : {}),
            });
        case 'fal':
            if (!apiKey) {
                throw new Error('fal.ai provider requires an API key from Integration Service');
            }
            // fal authenticates with `Authorization: Key <key>` and rejects a
            // bearer token with a 401 that reads like a bad credential.
            // `createOpenAI`'s `headers` wins over its own `Authorization`.
            return createOpenAI({
                baseURL: credentials?.endpoint ?? FAL_BASE_URL,
                apiKey,
                headers: { Authorization: `Key ${apiKey}` },
            });
        case 'custom': {
            const endpoint = credentials?.endpoint;
            if (!endpoint) {
                throw new Error(
                    'Custom provider requires an endpoint URL from Integration Service',
                );
            }
            return createOpenAI({
                baseURL: endpoint,
                apiKey: apiKey ?? '',
            });
        }
        default:
            // internal
            return createOpenAI({
                baseURL: credentials?.endpoint ?? INTERNAL_BASE_URL,
                apiKey: apiKey ?? 'internal',
            });
    }
}

/**
 * Create a Fireworks model using OpenAI-compatible API.
 * Requires an API key from the Integration Service.
 */
function createFireworksModel(
    model: ResolvedModel,
    credentials?: ProviderCredentials,
    endUser?: EndUserContext,
): ProviderLanguageModel {
    return openAiCompatibleProvider(model, credentials, endUser).chat(model.providerModelId);
}

/**
 * Create a Meta Muse Spark model over the OpenAI-compatible surface.
 *
 * Meta's Chat Completions endpoint is OpenAI-compatible by design — its own docs
 * say to point an OpenAI client at the base URL and change nothing else — so there
 * is no bespoke adapter here. Requires an API key from the Integration Service.
 *
 * Note for callers: Muse Spark always reasons, and it rejects
 * `reasoning_effort: "none"` with a 400. Nothing here sends that field, so the
 * default applies; a caller that wants to dial it must pass it explicitly.
 */
function createMetaModel(
    model: ResolvedModel,
    credentials?: ProviderCredentials,
    endUser?: EndUserContext,
): ProviderLanguageModel {
    return openAiCompatibleProvider(model, credentials, endUser).chat(model.providerModelId);
}

/**
 * Create a fal.ai chat model.
 *
 * Previously fal was routed through `createCustomModel`, which is wrong in two
 * ways: it requires the tenant to have configured an `endpoint` (so a fal model
 * with only an API key threw before it was ever called), and it sends the key as
 * `Authorization: Bearer <key>`. fal authenticates with `Authorization: Key
 * <key>` and rejects a bearer token with a 401 that reads like a bad credential.
 */
function createFalModel(model: ResolvedModel, credentials?: ProviderCredentials): ProviderLanguageModel {
    return openAiCompatibleProvider(model, credentials).chat(model.providerModelId);
}

/**
 * Create a custom endpoint model using OpenAI-compatible API.
 * Requires endpoint URL and optional API key from credentials.
 */
function createCustomModel(
    model: ResolvedModel,
    credentials?: ProviderCredentials,
): ProviderLanguageModel {
    return openAiCompatibleProvider(model, credentials).chat(model.providerModelId);
}

/**
 * Create an internal model using OpenAI-compatible API.
 * Uses the internal model service endpoint (env var or credentials).
 */
function createInternalModel(
    model: ResolvedModel,
    credentials?: ProviderCredentials,
): ProviderLanguageModel {
    return openAiCompatibleProvider(model, credentials).chat(model.providerModelId);
}
