/**
 * Bedrock model-family classification — which invocation shape a model needs.
 *
 * Pure TypeScript (no AWS imports): this is the decision table, the adapters in
 * `infra/bedrock-native.ts` execute it.
 *
 * Bedrock is not one API. A single `InvokeModel` endpoint fronts a dozen
 * mutually incompatible request bodies, and the Vercel AI SDK models only two
 * of them (chat + Titan-shaped embeddings). Everything else — Cohere's
 * `texts`/`input_type` embeddings, Nova's `taskType`/`singleEmbeddingParams`,
 * TwelveLabs' `inputType`, Cohere rerank, and the thirteen Stability
 * image-to-image operations — has to be spoken natively or it fails with a
 * schema error that looks like a catalog bug.
 *
 * Verified against Bedrock in us-east-1 (2026-08): every strategy below was
 * probed against the live endpoint before being encoded here.
 *
 */

/** How a Bedrock model must be invoked for a smoke test / embedding call. */
export type BedrockStrategy =
    /** Chat completion via the AI SDK (`generateText`). */
    | 'ai-sdk-chat'
    /** Titan-shaped embeddings via the AI SDK (`embedMany`). */
    | 'ai-sdk-embed'
    /** Embeddings with a family-specific native body (Cohere / Nova MM / Marengo). */
    | 'native-embed'
    /** Cohere rerank — query + documents, returns relevance scores. */
    | 'native-rerank'
    /** Text-to-image generation (Titan / Nova Canvas / Stability generate). */
    | 'image-generate'
    /** Image-to-image editing — REQUIRES an input image. */
    | 'native-image-edit'
    /** Bedrock-hosted TwelveLabs Pegasus — `inputPrompt` + `mediaSource`. */
    | 'native-pegasus'
    /** A context-window / modality variant id with no invocable endpoint. */
    | 'not-invocable-variant'
    /** Speech-to-speech; only `InvokeModelWithBidirectionalStream` works. */
    | 'bidirectional-only'
    /** Video generation; only `StartAsyncInvoke` works. */
    | 'async-video-only'
    /**
     * A synchronous request cannot complete inside API Gateway's 29s cap.
     *
     * Measured against live Bedrock with a 256×256 input: conservative upscale
     * 38s, style transfer 35s, creative upscale 58s (and a response over
     * Bedrock's own 16 MB payload limit), outpaint over budget too. Aborting
     * mid-flight would still be billed for work that is then thrown away, so
     * these are refused before the call is made.
     */
    | 'sync-budget-exceeded';

/**
 * Split a context-window / modality variant id into its base model id.
 *
 * Bedrock lists provisioned-throughput variants as first-class model ids with a
 * third colon segment: `…-v1:0:200k`, `…-v1:0:mm`, `…-v3:0:512`. None of them
 * has an on-demand or inference-profile endpoint, so invoking one returns
 * either "Model not found" or an on-demand-unsupported error — both of which
 * read like a broken catalog rather than "this id is not a thing you can call".
 *
 * @returns the base model id, or null when the id is not a variant.
 */
export function contextWindowVariantBase(providerModelId: string): string | null {
    const match = /^(.+:\d+):(\d+k|mm|\d+)$/i.exec(providerModelId);
    return match ? match[1] : null;
}

/** Stability operations that transform an EXISTING image (image-to-image). */
const STABILITY_EDIT_OPS = [
    'upscale',
    'erase',
    'inpaint',
    'outpaint',
    'control-sketch',
    'control-structure',
    'search-recolor',
    'search-replace',
    'style-guide',
    'style-transfer',
    'remove-background',
] as const;

/** Per-operation request shape for the Stability image-to-image family.
 *
 * These are NOT interchangeable: `upscale-fast`, `remove-background`, and
 * `erase-object` REJECT a `prompt` field outright ("Invalid field 'prompt'"),
 * `erase-object`/`inpaint` require a `mask`, `style-transfer` names its input
 * `init_image` rather than `image`, and `outpaint` needs at least one direction.
 * Sending one generic body is what produced thirteen identical failures.
 */
export interface StabilityEditSpec {
    /** Field name carrying the source image. */
    imageField: 'image' | 'init_image';
    /** Whether the operation accepts a text prompt. */
    acceptsPrompt: boolean;
    /** Whether the operation requires a mask image. */
    requiresMask: boolean;
    /** Extra fields required for a minimal valid request. */
    extra?: Record<string, unknown>;
}

/** Resolve the Stability edit spec for a model id, or null when not an edit op. */
export function stabilityEditSpec(providerModelId: string): StabilityEditSpec | null {
    const id = providerModelId.toLowerCase();
    if (!id.startsWith('stability.')) return null;
    if (!STABILITY_EDIT_OPS.some((op) => id.includes(op))) return null;

    if (id.includes('style-transfer')) {
        // Style transfer takes two images and no prompt; the style image can be
        // the same asset (the test only proves the endpoint accepts the call).
        return { imageField: 'init_image', acceptsPrompt: false, requiresMask: false };
    }
    if (id.includes('erase')) {
        return { imageField: 'image', acceptsPrompt: false, requiresMask: true };
    }
    if (id.includes('inpaint')) {
        return { imageField: 'image', acceptsPrompt: true, requiresMask: true };
    }
    if (id.includes('remove-background') || id.includes('upscale-fast') || id.includes('fast-upscale')) {
        return { imageField: 'image', acceptsPrompt: false, requiresMask: false };
    }
    if (id.includes('outpaint')) {
        return { imageField: 'image', acceptsPrompt: true, requiresMask: false, extra: { left: 64 } };
    }
    if (id.includes('search-recolor')) {
        return {
            imageField: 'image',
            acceptsPrompt: true,
            requiresMask: false,
            extra: { select_prompt: 'the main subject' },
        };
    }
    if (id.includes('search-replace')) {
        return {
            imageField: 'image',
            acceptsPrompt: true,
            requiresMask: false,
            extra: { search_prompt: 'the main subject' },
        };
    }
    // upscale-conservative / upscale-creative / control-* / style-guide
    return { imageField: 'image', acceptsPrompt: true, requiresMask: false };
}

/**
 * Stability operations measured to exceed the 29s synchronous request cap.
 *
 * Deliberately a narrow, evidence-based list rather than a guess: `upscale-fast`
 * is in the same family and finishes in a couple of seconds, so "upscale is
 * slow" would be the wrong rule.
 */
const SLOW_STABILITY_OPS = [
    'conservative-upscale',
    'creative-upscale',
    'style-transfer',
    'outpaint',
] as const;

/** Does a synchronous test of this model exceed the API Gateway budget? */
export function exceedsSyncBudget(providerModelId: string): boolean {
    const id = providerModelId.toLowerCase();
    return SLOW_STABILITY_OPS.some((op) => id.includes(op));
}

/** Native embedding families (each has its own request/response shape). */
export type NativeEmbedFamily = 'cohere' | 'nova-multimodal' | 'marengo';

/** Resolve the native embedding family for a model id, or null for AI-SDK embed. */
export function nativeEmbedFamily(providerModelId: string): NativeEmbedFamily | null {
    const id = providerModelId.toLowerCase();
    if (id.startsWith('cohere.embed')) return 'cohere';
    if (id.includes('multimodal-embeddings')) return 'nova-multimodal';
    if (id.startsWith('twelvelabs.marengo')) return 'marengo';
    return null;
}

const AUDIO_MODALITIES = ['audio', 'speech'];

/**
 * What a media-embedding model can be ASKED for, declared per model.
 *
 * The point of publishing this is that the node UI and the pipeline author stop
 * guessing. Before it existed, `generate-embeddings` hardcoded the three Marengo
 * family names in its own manifest — so the dropdown was right for Marengo, wrong
 * for every future encoder, and a second place to edit when the provider changed
 * anything.
 *
 * Every field is DECLARED, never inferred:
 *
 * - `families` is what the model accepts in `embeddingOption`. Inferring it from a
 *   sample response only tells you what the model happened to return for that
 *   input — a silent video yields no `audio` family, which does not mean the model
 *   cannot produce one.
 * - `defaultFamilies` is what the model produces when asked for nothing. Separate
 *   from `families` because they differ, and because a service that "helpfully"
 *   sent its own default suppressed Marengo's transcription family entirely
 *   without anything reporting a family had been dropped. Published so a UI can
 *   show what omitting the field actually means.
 * - `scopes` is `embeddingScope`; `segmentationMethods` is `segmentation.method`.
 * - `supportsFused` is the `embeddingType: fused_embedding` capability. Its own
 *   flag rather than a `fused` entry in `families`, because fusion is requested
 *   through a DIFFERENT request parameter and listing it as a family would invite
 *   sending a value the request schema has no field for. It comes BACK as
 *   `embeddingOption: "fused"`, which is why the two are easy to conflate.
 * - `fixedDimension` is set when the model's output width is not negotiable, so a
 *   UI can render the dimension field read-only rather than letting an author set
 *   a number the model will ignore.
 * - `dimensions` is the complement: set when the output width IS negotiable, it
 *   lists the widths the model can be asked for through `options.dimension`. The
 *   synchronous text path refuses any other width rather than forwarding it (see
 *   `aiSdkEmbedDimensionRefusal`), because the vector index has to be created at
 *   the width the model will actually emit.
 */
export interface EmbeddingCapabilitySpec {
    families: readonly string[];
    defaultFamilies: readonly string[];
    scopes: readonly string[];
    segmentationMethods: readonly string[];
    supportsFused: boolean;
    fixedDimension?: number;
    dimensions?: readonly number[];
}

/**
 * Per-family embedding capabilities, keyed by native embed family.
 *
 * Marengo 3.0, from the AWS model-parameters page and TwelveLabs' Bedrock
 * integration docs: video defaults to all three of visual/audio/transcription,
 * audio to audio+transcription, and both accept `clip` and `asset` scopes with
 * `dynamic` (shot-boundary) or `fixed` segmentation. 512 dimensions, not
 * configurable — 3.0 exposes no dimension parameter at all (2.7 emitted 1024).
 */
const EMBEDDING_CAPABILITIES: Record<NativeEmbedFamily, EmbeddingCapabilitySpec> = {
    marengo: {
        families: ['visual', 'audio', 'transcription'],
        // The MODEL's default, recorded as fact. Note this is the VIDEO default;
        // Marengo's audio default is `['audio', 'transcription']`. One value is
        // published because the node's modality is not known here, and the video
        // case is the one every shipped template uses — a caller that needs the
        // audio-input default asks for it explicitly.
        defaultFamilies: ['visual', 'audio', 'transcription'],
        scopes: ['clip', 'asset'],
        segmentationMethods: ['dynamic', 'fixed'],
        supportsFused: true,
        fixedDimension: 512,
    },
    // Cohere and Nova return ONE embedding per input with no family, scope or
    // segmentation concept. Declared as an EMPTY spec rather than omitted, and
    // rather than null — the distinction is load-bearing:
    //
    //   empty spec  = "this model is declared to have no option surface", so every
    //                 request for a family, scope, segmentation or fusion is refused
    //                 and a UI hides those controls;
    //   null (below) = "nothing is declared about this model", so the checks are
    //                 skipped and the provider decides.
    //
    // Conflating them meant asking Cohere to fuse was silently accepted, because a
    // `null` lookup skipped the check that should have refused it.
    cohere: {
        families: [],
        defaultFamilies: [],
        scopes: [],
        segmentationMethods: [],
        supportsFused: false,
        fixedDimension: 1024,
    },
    'nova-multimodal': {
        families: [],
        defaultFamilies: [],
        scopes: [],
        segmentationMethods: [],
        supportsFused: false,
    },
};

/**
 * The embedding capabilities of a model, or `null` when nothing is declared.
 *
 * `null` means UNKNOWN — nothing is declared for the model, so no restriction is
 * invented for it and the provider remains the authority. It is NOT the same as a
 * declared-empty spec, which says the model definitively has no
 * family/scope/segmentation surface and refuses requests for one.
 */
export function embeddingCapabilities(providerModelId: string): EmbeddingCapabilitySpec | null {
    const id = providerModelId.toLowerCase();
    // TwelveLabs SaaS Marengo 3.5 is not a Bedrock family (no `twelvelabs.` prefix),
    // but its option surface is just as declared and a picker needs it just as much.
    if (id === 'marengo3.5') return MARENGO_35_SAAS_CAPABILITIES;
    // Titan embeds through the AI SDK, not a native body, so `nativeEmbedFamily`
    // does not know it. Matched as a substring so a regional profile id inherits it.
    if (id.includes('amazon.titan-embed-text-v2')) return TITAN_TEXT_V2_CAPABILITIES;
    const family = nativeEmbedFamily(providerModelId);
    return family ? EMBEDDING_CAPABILITIES[family] : null;
}

/**
 * Amazon Titan Text Embeddings V2: 256, 512 or 1024 dimensions, 1024 when none is
 * requested. From the AWS model-parameters page, and the same three values the
 * installed `@ai-sdk/amazon-bedrock` types its `dimensions` setting as ("only
 * supported in amazon.titan-embed-text-v2:0").
 *
 * Declared because the default is the trap: a request for 512 that is not
 * forwarded comes back at 1024, and a 512-wide index refuses it one step later.
 * One embedding per input, so the option surface is declared empty, as Cohere's is.
 */
const TITAN_TEXT_V2_CAPABILITIES: EmbeddingCapabilitySpec = {
    families: [],
    defaultFamilies: [],
    scopes: [],
    segmentationMethods: [],
    supportsFused: false,
    dimensions: [256, 512, 1024],
};

/**
 * TwelveLabs SaaS Marengo 3.5, from the TwelveLabs Embed API v2 reference.
 *
 * Differs from Bedrock Marengo 3.0 in exactly the ways a node author trips over:
 * NO `transcription` family (speech is folded into `audio` by a unified encoder),
 * default families `[visual, audio]`, and fused vectors only alongside
 * time-based metadata — which this service does not send, so `supportsFused` is
 * false rather than a flag that would be refused at the provider.
 */
const MARENGO_35_SAAS_CAPABILITIES: EmbeddingCapabilitySpec = {
    families: ['visual', 'audio'],
    defaultFamilies: ['visual', 'audio'],
    scopes: ['clip', 'asset'],
    segmentationMethods: ['dynamic', 'fixed'],
    supportsFused: false,
    fixedDimension: 512,
};

/**
 * Classify how a Bedrock model must be invoked.
 *
 * Order matters: variant ids are rejected before anything else (no endpoint at
 * all), then families with a hard transport constraint (bidirectional, async),
 * then families needing a native body, and finally the AI SDK paths.
 */
export function classifyBedrockModel(params: {
    providerModelId: string;
    inputModalities: string[];
    outputModalities: string[];
}): BedrockStrategy {
    const id = params.providerModelId.toLowerCase();
    const inp = params.inputModalities.map((m) => m.toLowerCase());
    const out = params.outputModalities.map((m) => m.toLowerCase());

    if (contextWindowVariantBase(params.providerModelId)) return 'not-invocable-variant';

    // Nova Sonic is speech-in/speech-out over a bidirectional stream; plain
    // InvokeModel answers "This action doesn't support the model that you
    // provided", which sounds like the model is broken rather than the transport.
    if (inp.some((m) => AUDIO_MODALITIES.includes(m)) && out.some((m) => AUDIO_MODALITIES.includes(m))) {
        return 'bidirectional-only';
    }

    // Video generation (Nova Reel) is StartAsyncInvoke-only.
    if (out.includes('video')) return 'async-video-only';

    if (id.startsWith('cohere.rerank')) return 'native-rerank';

    // Pegasus hosted on Bedrock speaks `inputPrompt` + `mediaSource`, not chat.
    if (id.includes('pegasus')) return 'native-pegasus';

    if (out.includes('embedding')) {
        return nativeEmbedFamily(params.providerModelId) ? 'native-embed' : 'ai-sdk-embed';
    }

    if (out.includes('image')) {
        if (stabilityEditSpec(params.providerModelId)) {
            return exceedsSyncBudget(params.providerModelId)
                ? 'sync-budget-exceeded'
                : 'native-image-edit';
        }
        return 'image-generate';
    }

    return 'ai-sdk-chat';
}

/**
 * True for TwelveLabs Pegasus hosted on Amazon Bedrock.
 *
 * The one predicate every routing decision uses — the video-analysis dispatch, the
 * queued processor choice and the destination profile — so the three cannot
 * disagree about which models take the Pegasus transport.
 */
export function isBedrockPegasus(model: {
    providerId: string;
    providerModelId: string;
    inputModalities?: string[];
    outputModalities?: string[];
}): boolean {
    return (
        model.providerId === 'bedrock' &&
        classifyBedrockModel({
            providerModelId: model.providerModelId,
            inputModalities: model.inputModalities ?? [],
            outputModalities: model.outputModalities ?? [],
        }) === 'native-pegasus'
    );
}
