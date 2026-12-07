/**
 * Which execution mode an embed request must take, and whether a model can
 * embed the modalities it was handed.
 *
 * Pure domain logic — no AWS SDK, no I/O.
 *
 * The reason this exists as a decision rather than a caller flag: whether an
 * embedding is synchronous is a property of the *model*, not of the caller's
 * preference. TwelveLabs Marengo Embed 2.7 / 3.0 on Bedrock expose only
 * `StartAsyncInvoke` — there is no `InvokeModel` for them at all — so a caller
 * asking for a synchronous video embedding is asking for something that cannot
 * exist. Making the caller guess produced two failure modes we now cannot have:
 * a pipeline node branching on `modality` and picking wrong when a tenant swaps
 * the model behind an alias, and a 500 from deep inside the provider SDK
 * instead of a clear rejection at the boundary.
 *
 * Covers embed routing and async-only providers.
 */

import { embeddingCapabilities } from './bedrock-families.js';
import type { EmbedItem, EmbedModality, ResolvedModel } from './models.js';

/** How the service will execute an embed request. */
export type EmbedExecutionMode = 'sync' | 'async';

/**
 * Model-id substrings that identify async-only embedding families.
 *
 * Matched case-insensitively against the provider model id (and therefore also
 * against regional inference-profile ids like `us.twelvelabs.marengo-...`).
 * Kept as a substring list rather than an exact-id set deliberately: Bedrock
 * ships new Marengo point versions without notice, and an exact-id allowlist
 * would silently route a brand-new Marengo through the sync path, where it
 * fails as "model does not support InvokeModel" — the least actionable error in
 * the whole flow.
 */
const ASYNC_ONLY_MODEL_MARKERS: readonly string[] = ['marengo'];

/** Modalities every embedding model is assumed to handle. */
const ALWAYS_SUPPORTED: readonly EmbedModality[] = ['text'];

/**
 * Provider vocabulary for each modality, beyond the modality's own name.
 *
 * Bedrock reports TwelveLabs Marengo Embed 3.0 as accepting
 * `[TEXT, IMAGE, SPEECH, VIDEO]` — **`SPEECH`, not `AUDIO`** (verified against
 * `bedrock:ListFoundationModels`). Without this alias the modality check rejects
 * every audio embed against the only model that can serve one, with the
 * self-contradictory message "it accepts input modalities [text, image, speech,
 * video], not 'audio'".
 *
 * Kept as a per-modality alias set rather than a normalization pass over the
 * catalog, so the catalog keeps reporting exactly what the provider said and only
 * this comparison is widened.
 */
const MODALITY_ALIASES: Record<EmbedModality, readonly string[]> = {
    text: ['text', 'string'],
    image: ['image', 'images'],
    video: ['video'],
    audio: ['audio', 'speech'],
};

/** True when a catalog-declared modality list covers the requested modality. */
function declaredCovers(declared: readonly string[], modality: EmbedModality): boolean {
    return MODALITY_ALIASES[modality].some((alias) => declared.includes(alias));
}

/**
 * True when the resolved model can only be invoked asynchronously.
 *
 * Two independent signals, either of which is sufficient:
 *   1. the catalog explicitly says the model has no sync path
 *      (`supportsStreaming === false && supportsAsyncJobs === true` is NOT
 *      sufficient — plenty of sync models are non-streaming, so only an
 *      explicit marker counts), or
 *   2. the provider model id names a known async-only family.
 */
export function isAsyncOnlyEmbedModel(model: ResolvedModel): boolean {
    const metadata = (model.metadata ?? {}) as Record<string, unknown>;
    if (metadata.asyncOnly === true || metadata.invocationMode === 'async') {
        return true;
    }
    const id = model.providerModelId.toLowerCase();
    return ASYNC_ONLY_MODEL_MARKERS.some((marker) => id.includes(marker));
}

/**
 * Whether an async-only family can still serve THESE items inline.
 *
 * "Async-only" was written as a property of the model, but on Bedrock it is a
 * property of the model AND the input modality. TwelveLabs Marengo Embed 3.0
 * exposes `StartAsyncInvoke` for VIDEO and AUDIO (large media, S3-referenced,
 * minutes-long), and — since Bedrock added it — synchronous `InvokeModel` for
 * TEXT and IMAGE (real-time, the search query path). See the AWS blog
 * "Unlocking video understanding with TwelveLabs Marengo on Amazon Bedrock":
 * the text-search example calls `invoke_model` and reads the vector inline.
 *
 * So an async-only marker forces async only for the items it genuinely cannot
 * serve inline. When every requested modality is inline-servable for this model
 * (`syncModalitiesFor`), the async-only marker does not apply — a text query
 * embed against Marengo runs synchronously, which is what a search needs.
 */
function asyncOnlyAppliesToItems(model: ResolvedModel, items: readonly EmbedItem[]): boolean {
    if (!isAsyncOnlyEmbedModel(model)) return false;
    // A model with no inline entry point at all (a self-hosted SageMaker async endpoint,
    // tei-async) is async for every modality, text included.
    if (((model.metadata ?? {}) as Record<string, unknown>).invocationMode === 'async') return true;
    const inlineServable = new Set(syncModalitiesFor(model));
    // Applies only if SOME item's modality cannot be served inline (video/audio).
    return items.some((item) => !inlineServable.has(item.modality));
}

/**
 * Decide the execution mode for an embed request.
 *
 * An explicit `async: true` from the caller is honoured for any model — running
 * a sync-capable model through the job path is always legal and is how a caller
 * embeds a batch it does not want to wait for. The reverse is not true:
 * `async: false` against an async-only model is a contradiction, reported by
 * {@link assertModeIsPossible} rather than silently upgraded, because a caller
 * that asked for an inline answer and got a job id back would read the job
 * envelope as an embedding response.
 *
 * Async-only is now judged against the request's modalities (see
 * {@link asyncOnlyAppliesToItems}): a Marengo TEXT/IMAGE embed is inline-servable
 * and stays sync, while a VIDEO/AUDIO embed still routes async.
 */
export function decideExecutionMode(
    model: ResolvedModel,
    requestedAsync: boolean,
    items: readonly EmbedItem[] = [],
): EmbedExecutionMode {
    if (requestedAsync) return 'async';
    return asyncOnlyAppliesToItems(model, items) ? 'async' : 'sync';
}

/** Raised when a request asks for a mode the model cannot serve. */
export class AsyncRequiredError extends Error {
    readonly code = 'ASYNC_REQUIRED';
    constructor(modelLabel: string) {
        super(
            `Model '${modelLabel}' supports asynchronous invocation only. ` +
                "Retry with 'async': true and poll GET /v1/models/jobs/{jobId}.",
        );
        this.name = 'AsyncRequiredError';
    }
}

/** Raised when the resolved model cannot embed at all. */
export class NotEmbeddableError extends Error {
    readonly code = 'MODEL_NOT_EMBEDDABLE';
    constructor(modelLabel: string, reason: string) {
        super(`Model '${modelLabel}' cannot serve this embed request: ${reason}`);
        this.name = 'NotEmbeddableError';
    }
}

/**
 * Reject a request whose caller demanded sync from an async-only model.
 *
 * Separate from {@link decideExecutionMode} so the route can return a 409 with
 * a specific code instead of quietly changing the response shape.
 *
 * Judged against the request's modalities (see {@link asyncOnlyAppliesToItems}):
 * a sync request for a Marengo TEXT/IMAGE embed is legal and must not be rejected,
 * because Bedrock serves those inline; only a sync request that carries a
 * modality this model can serve only asynchronously (VIDEO/AUDIO) is the
 * contradiction this guard exists to catch.
 */
export function assertModeIsPossible(
    model: ResolvedModel,
    requestedAsync: boolean,
    modelLabel: string,
    items: readonly EmbedItem[] = [],
): void {
    if (!requestedAsync && asyncOnlyAppliesToItems(model, items)) {
        throw new AsyncRequiredError(modelLabel);
    }
}

/**
 * Reject a model that does not declare the `embed` capability, or that cannot
 * handle a modality present in the request.
 *
 * The capability check is the load-bearing one: without it a chat model
 * reference reaches `embedMany()` and fails with an SDK-internal error that
 * names neither the model nor the mistake. The modality check is best-effort —
 * it trusts `inputModalities` when the catalog populates it and assumes text is
 * always embeddable, so a sparsely-catalogued model is allowed through rather
 * than blocked on missing metadata.
 */
export function assertCanEmbed(
    model: ResolvedModel,
    items: readonly EmbedItem[],
    modelLabel: string,
): void {
    // Either capability qualifies. `media-embedding` is not a subtype of `embed` —
    // it carries a different contract (see the Capability docs) — but both mean
    // "this model produces vectors", which is what this gate is actually asking.
    // Requiring `embed` specifically would have worked only by accident: a
    // media-embedding entry declaring `embedding` output happens to derive `embed`
    // too, and an entry that stopped declaring that output would fail here with a
    // message claiming it cannot embed.
    const embeds =
        model.capabilities.includes('embed') || model.capabilities.includes('media-embedding');
    if (!embeds) {
        throw new NotEmbeddableError(
            modelLabel,
            `it declares capabilities [${model.capabilities.join(', ') || 'none'}] but not ` +
                "'embed' or 'media-embedding'",
        );
    }

    const declared = (model.inputModalities ?? []).map((m) => m.toLowerCase());
    if (declared.length === 0) return;

    // The text exemption applies only where the declaration is a PROVIDER'S and may
    // therefore be incomplete. `ALWAYS_SUPPORTED` exists as a permissiveness bias: most
    // embedding models take text, provider modality lists are frequently sparse or wrong
    // (Marengo declares SPEECH and not AUDIO two lines up), and rejecting a legitimate
    // text embed over bad metadata is the worse error.
    //
    // A `mediaEmbedding` spec changes who is speaking. It is the one capability that is
    // DECLARED rather than derived (see `catalog-resolver`), authored in this repo's own
    // ONNX registry — so its `inputModalities` is not a guess to be second-guessed, it is
    // the contract. DINOv2 declares `['image']` and has no text path whatsoever: the
    // internal models embed frames through a Lambda invoke, with no AI-SDK provider to
    // fall back to. Exempting text there let a text item through this gate, past the
    // per-modality `assertItemsHaveContent`, past `assertSyncModalities` (which returns
    // `['text','image']` for a media-embedding model), and into `embedMediaInline`, where
    // it resolved to no media reference and shipped `undefined` into a
    // `references: string[]` payload — surfacing inside the inference Lambda as an
    // infrastructure error for what is a caller mistake.
    const declarationIsAuthoritative = model.mediaEmbedding !== undefined;

    const requested = new Set(items.map((item) => item.modality));
    for (const modality of requested) {
        if (!declarationIsAuthoritative && ALWAYS_SUPPORTED.includes(modality)) continue;
        if (!declaredCovers(declared, modality)) {
            throw new NotEmbeddableError(
                modelLabel,
                `it accepts input modalities [${declared.join(', ')}], not '${modality}'`,
            );
        }
    }
}

/**
 * Modalities the INLINE path can serve, given the resolved model.
 *
 * Text always. `image` additionally when the model declares `media-embedding` —
 * that capability's whole content is "there is a synchronous contract for media
 * here", so the gate is a capability check rather than a new branch.
 *
 * Video and audio are deliberately NOT opened, even on a media-embedding model.
 * Nothing in this repo can serve them synchronously: the only catalogued
 * multimodal family is async-only, and the ONNX function takes still frames. A
 * caller windowing a video into frames is already using the image path; a caller
 * sending a video reference wants clip embeddings, which is the async path's job.
 */
export function syncModalitiesFor(model: ResolvedModel): readonly EmbedModality[] {
    return syncModalitiesForCapabilities(model.capabilities);
}

/**
 * The same rule over a capability list, for callers that hold no resolved model:
 * the selectable route serves it to the node panel, so the panel and the invoke
 * path cannot disagree about what a model answers inline.
 */
export function syncModalitiesForCapabilities(
    capabilities: readonly string[],
): readonly EmbedModality[] {
    if (capabilities.includes('media-embedding')) {
        return ['text', 'image'];
    }
    return ALWAYS_SUPPORTED;
}

/** Raised when the inline path cannot serve an item's modality. */
export class SyncModalityUnsupportedError extends Error {
    readonly code = 'SYNC_MODALITY_UNSUPPORTED';
    constructor(itemId: string, modality: string, allowed: readonly string[]) {
        super(
            `Inline embedding supports ${allowed.join(' and ')}; item '${itemId}' has ` +
                `modality '${modality}'. Retry with "async": true.`,
        );
        this.name = 'SyncModalityUnsupportedError';
    }
}

/**
 * Reject an inline request carrying a modality this model cannot serve inline.
 *
 * Replaces the route's inline `SYNC_TEXT_ONLY` check. The old check was correct
 * for the catalog it was written against — every multimodal model was async-only,
 * so "not text" and "not servable inline" were the same set — and it hard-coded
 * that coincidence. With a synchronous image model in the catalog they come apart,
 * and the check has to ask the model instead of assuming.
 *
 * Still a boundary check, and still before any provider call: the failure it
 * prevents is `textOf()` returning null and the provider SDK raising from inside a
 * library the caller never called.
 */
export function assertSyncModalities(model: ResolvedModel, items: readonly EmbedItem[]): void {
    const allowed = syncModalitiesFor(model);
    for (const item of items) {
        if (!allowed.includes(item.modality)) {
            throw new SyncModalityUnsupportedError(item.id, item.modality, allowed);
        }
    }
}

/** Raised when a batch exceeds the model's published per-call item cap. */
export class BatchTooLargeError extends Error {
    readonly code = 'BATCH_TOO_LARGE';
    constructor(count: number, maxBatch: number) {
        super(
            `Request carries ${count} items, over this model's per-call cap of ${maxBatch}. ` +
                'Split the request into smaller windows.',
        );
        this.name = 'BatchTooLargeError';
    }
}

/**
 * Enforce the model's published batch cap on a media-embedding call.
 *
 * The cap is read from the catalog entry rather than hard-coded at the route, so a
 * future model with a different ceiling needs no route change and a caller can
 * window correctly by reading the catalog instead of discovering the limit by
 * rejection.
 *
 * Applied only to media-embedding models: no catalog-published cap exists for text,
 * and inventing one here would break callers who embed larger text batches through
 * the AI SDK, which chunks them itself. The native text path, which does not, has its
 * own fixed cap ({@link assertNativeTextBatchWithinCap}).
 */
export function assertBatchWithinCap(model: ResolvedModel, items: readonly EmbedItem[]): void {
    const maxBatch = model.mediaEmbedding?.maxBatch;
    if (maxBatch !== undefined && items.length > maxBatch) {
        throw new BatchTooLargeError(items.length, maxBatch);
    }
}

/**
 * Most text items one synchronous native Bedrock embed request may carry.
 *
 * Native families (Cohere, Nova multimodal, Marengo) take one input per
 * `InvokeModel`, so the route embeds a text batch item by item and the item count is
 * the number of provider calls one HTTP request makes. Nothing bounded it. 96 is the
 * smallest per-call text limit among those families (Cohere Embed: 96 texts per
 * call), so a caller that already windows for Cohere is unaffected, and one request
 * cannot spend the API function's budget, or the account's InvokeModel quota, on a
 * fan-out it was never going to finish.
 */
export const NATIVE_TEXT_EMBED_MAX_ITEMS = 96;

/**
 * Enforce {@link NATIVE_TEXT_EMBED_MAX_ITEMS} on a synchronous native text embed.
 *
 * Separate from {@link assertBatchWithinCap}, which reads a cap the catalog
 * publishes for media-embedding models: this one exists because the native text
 * path turns each item into its own provider call, whatever the catalog says.
 */
export function assertNativeTextBatchWithinCap(items: readonly EmbedItem[]): void {
    if (items.length > NATIVE_TEXT_EMBED_MAX_ITEMS) {
        throw new BatchTooLargeError(items.length, NATIVE_TEXT_EMBED_MAX_ITEMS);
    }
}

/** Raised when the caller pinned a model artifact version the entry does not serve. */
export class ModelVersionMismatchError extends Error {
    readonly code = 'MODEL_VERSION_MISMATCH';
    constructor(requested: string, actual: string) {
        super(
            `Requested model version '${requested}' but this entry serves '${actual}'. ` +
                'Embeddings from different artifact versions are not comparable.',
        );
        this.name = 'ModelVersionMismatchError';
    }
}

/**
 * Reject a request that pinned a different artifact version than the entry serves.
 *
 * This is what makes the model-version equivalence gate enforceable at RUNTIME rather
 * than only at acceptance time. Vectors from two artifact versions occupy the same
 * space only by coincidence, and mixing them in one index degrades every neighbour
 * query in a way no read surfaces — so a caller that cares which model produced
 * its vectors gets to say so, and gets an error rather than a silent substitution.
 *
 * Silence when the caller pins nothing is deliberate: pinning is opt-in, and
 * requiring it would break every existing embed caller.
 */
export function assertModelVersion(model: ResolvedModel, requested?: string): void {
    if (!requested) return;
    const actual = model.mediaEmbedding?.modelVersion;
    if (actual !== requested) {
        throw new ModelVersionMismatchError(requested, actual ?? 'unversioned');
    }
}

/**
 * Why the AI SDK text-embedding path cannot honour a requested output dimension,
 * or `null` when it can (including when none was requested).
 *
 * That path is the one that forwards `options.dimension` to the provider, so it is
 * where the width is checked against the model. It used to be dropped there: a
 * Titan Text Embeddings V2 request for 512 came back at the default 1024, and the
 * vector store refused the batch as the wrong width for its index. A width the
 * model cannot produce is now refused before any provider call instead.
 *
 *   1. Nothing requested: the model's own width, as before.
 *   2. The model declares its widths (`embeddingCapabilities(...).dimensions`): the
 *      request must name one of them.
 *   3. Bedrock with nothing declared: refused. The SDK's Bedrock embedding body is
 *      Titan-shaped and only Titan Text Embeddings V2 accepts `dimensions`; any
 *      other model rejects the key.
 *   4. Any other provider with nothing declared: forwarded. These are the
 *      OpenAI-compatible providers, where `dimensions` is a standard embeddings
 *      parameter and, with nothing declared, the provider is the authority.
 *
 * Returns a reason rather than throwing so the route raises the service's own
 * `InvocationInputError` (422 `VALIDATION_ERROR`), which this layer cannot import.
 */
export function aiSdkEmbedDimensionRefusal(
    model: Pick<ResolvedModel, 'providerId' | 'providerModelId'>,
    requested: number | undefined,
): string | null {
    if (requested === undefined) return null;
    const offered = embeddingCapabilities(model.providerModelId)?.dimensions;
    if (offered) {
        return offered.includes(requested)
            ? null
            : `Model '${model.providerModelId}' offers output dimensions ` +
                  `${offered.join(', ')}; options.dimension ${requested} is not one of them.`;
    }
    if (model.providerId === 'bedrock') {
        return (
            `Model '${model.providerModelId}' has no output dimension this service can ` +
            `request, so options.dimension ${requested} cannot be honoured. Omit it to ` +
            "receive the model's native width."
        );
    }
    return null;
}

/**
 * Resolve the media reference an item carries, as an `s3://` URI or an https URL.
 *
 * Non-text items are passed **by reference**, never by value: API Gateway caps a
 * request body at 10 MB, so inlining a video (or even a large still) puts an
 * arbitrary ceiling on what can be embedded and would make the limit look like a
 * model limitation. The accepted keys mirror what upstream nodes already produce
 * — `presign-url` emits `url`, the asset resolver emits `uri`.
 */
export function mediaReferenceOf(item: EmbedItem): string | null {
    const content = item.content ?? {};
    for (const key of ['s3Uri', 's3_uri', 'mediaUrl', 'media_url', 'url', 'uri']) {
        const value = content[key];
        if (typeof value === 'string' && value.length > 0) return value;
    }
    return null;
}

/** Resolve the text an item carries, for text-modality items. */
export function textOf(item: EmbedItem): string | null {
    const content = item.content ?? {};
    for (const key of ['text', 'value', 'query']) {
        const value = content[key];
        if (typeof value === 'string' && value.length > 0) return value;
    }
    return null;
}

/** Raised when an input item carries nothing embeddable. */
export class InvalidEmbedItemError extends Error {
    readonly code = 'INVALID_EMBED_ITEM';
    constructor(itemId: string, message: string) {
        super(`Embed item '${itemId}' is not embeddable: ${message}`);
        this.name = 'InvalidEmbedItemError';
    }
}

/**
 * Reject items whose content carries nothing embeddable.
 *
 * Done before any provider call so an empty `{{...}}` template substitution —
 * by far the most common authoring mistake in a pipeline — fails with the item
 * id and the missing key named, instead of billing a provider call that embeds
 * the literal string "undefined".
 */
export function assertItemsHaveContent(items: readonly EmbedItem[]): void {
    for (const item of items) {
        const present =
            item.modality === 'text' ? textOf(item) !== null : mediaReferenceOf(item) !== null;
        if (!present) {
            const expected =
                item.modality === 'text'
                    ? 'content.text'
                    : 'content.s3Uri, content.mediaUrl or content.url';
            throw new InvalidEmbedItemError(
                item.id,
                `modality '${item.modality}' requires ${expected}`,
            );
        }
    }
}
