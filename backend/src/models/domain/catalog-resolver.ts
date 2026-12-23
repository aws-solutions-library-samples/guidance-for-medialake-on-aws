/**
 * Catalog resolver — alias + direct provider-model reference resolution.
 *
 * Despite living in domain/, this module reads DynamoDB via catalog-repository
 * on each request (no cache). It acts as an application service that bridges
 * domain types with infrastructure lookups.
 *
 */

import type {
    ResolvedModel,
    RequestContext,
    RouteConditions,
    Alias,
    ModelReference,
    ProviderModelPointer,
    ProviderModel,
    ResolvedSource,
    Capability,
    ProviderType,
} from './models.js';
import { getAlias, getProviderModel } from '../infra/catalog-repository.js';
import { pinnedRegionApplies } from './inference-profile.js';
import {
    assertWeightedRoutes,
    orderRoutes,
    type OrderOptions,
    type RouteCandidate,
} from './route-selection.js';

// ─── Error Classes ────────────────────────────────────────────────────

/**
 * Thrown when an alias or a referenced provider model cannot be found.
 */
export class NotFoundError extends Error {
    public readonly code = 'NOT_FOUND';
    public readonly statusCode = 404;

    constructor(reference: string) {
        super(`Model reference '${reference}' not found`);
        this.name = 'NotFoundError';
    }
}

/** Detail of a route that was tried but failed during router resolution. */
export interface TriedRoute {
    modelId: string;
    error: string;
}

/**
 * Thrown when all routes in a router have been exhausted without finding
 * an active, matching model.
 */
/**
 * Thrown when the alias exists but may not be used: `enabled: false`, or a
 * `status` of `removed`. A deprecated alias still resolves; the caller
 * warns, as it does for a deprecated model.
 */
export class AliasUnavailableError extends Error {
    public readonly code = 'ALIAS_UNAVAILABLE';
    public readonly statusCode = 410;

    constructor(aliasId: string, reason: 'disabled' | 'removed' | 'not_ready', detail?: string) {
        super(
            reason === 'not_ready'
                ? `Alias '${aliasId}' is not ready${detail ? `: ${detail}` : ''}`
                : `Alias '${aliasId}' is ${reason}`,
        );
        this.name = 'AliasUnavailableError';
    }
}

export class AllRoutesFailedError extends Error {
    public readonly code = 'ALL_ROUTES_FAILED';
    public readonly statusCode = 503;
    public readonly routesTried: TriedRoute[];

    constructor(routerId: string, routesTried: TriedRoute[]) {
        super(`All routes failed for router '${routerId}'`);
        this.name = 'AllRoutesFailedError';
        this.routesTried = routesTried;
    }
}

// ─── Condition Matching ───────────────────────────────────────────────

/**
 * Evaluate whether a route's conditions match the given request context.
 *
 * Each condition field is optional — unspecified conditions always match.
 * ALL specified conditions must be satisfied for the route to match.
 *
 * - maxInputTokensLt: context.estimatedInputTokens < conditions.maxInputTokensLt
 * - tenantIdIn: context.tenantId ∈ conditions.tenantIdIn
 * - latencyTier: context.requiredLatencyTier === conditions.latencyTier
 * - costTierMax: not implemented in V1 (always match)
 * - tags: every tag in conditions.tags exists in context.tags
 *
 * Pure function, no side effects.
 */
export function conditionsMatch(
    conditions: RouteConditions,
    context: RequestContext,
): boolean {
    // maxInputTokensLt
    if (
        conditions.maxInputTokensLt !== undefined &&
        context.estimatedInputTokens !== undefined &&
        context.estimatedInputTokens >= conditions.maxInputTokensLt
    ) {
        return false;
    }

    // tenantIdIn
    if (
        conditions.tenantIdIn !== undefined &&
        !conditions.tenantIdIn.includes(context.tenantId)
    ) {
        return false;
    }

    // latencyTier
    if (
        conditions.latencyTier !== undefined &&
        context.requiredLatencyTier !== undefined &&
        context.requiredLatencyTier !== conditions.latencyTier
    ) {
        return false;
    }

    // costTierMax — not implemented in V1, always match

    // tags — every tag in conditions.tags must exist in context.tags
    if (conditions.tags !== undefined && conditions.tags.length > 0) {
        const contextTags = new Set(context.tags ?? []);
        for (const tag of conditions.tags) {
            if (!contextTags.has(tag)) {
                return false;
            }
        }
    }

    return true;
}

// ─── Unified Alias / Direct Reference Resolution (router/alias unification) ──
//
// `resolveModelReference` is the unified entry that replaces resolveTarget +
// resolveRouter once the routes are cut over. It accepts an alias id, a direct
// "providerId/providerModelId" string, or a ModelReference object, and always
// hydrates the concrete provider model from the synced catalog so that policy,
// pricing, and capabilities apply uniformly to alias AND direct references.

/** Normalize a string|ModelReference into either an alias lookup or a direct provider-model pointer. */
export function normalizeModelReference(
    ref: string | ModelReference,
): { aliasId: string } | ProviderModelPointer {
    if (typeof ref === 'string') {
        const slash = ref.indexOf('/');
        if (slash > 0) {
            return {
                providerId: ref.slice(0, slash) as ProviderType,
                providerModelId: ref.slice(slash + 1),
            };
        }
        return { aliasId: ref };
    }
    if ('aliasId' in ref) return { aliasId: ref.aliasId };
    return { providerId: ref.providerId, providerModelId: ref.providerModelId, region: ref.region };
}

/**
 * Coerce a loosely-typed request `model` field into a resolver ModelReference.
 * Accepts: a string ("alias-id" or "providerId/providerModelId"); `{ aliasId }`;
 * or `{ providerId, providerModelId, region? }`. Anything else coerces to `''`,
 * which resolves to no model.
 */
export function coerceModelReference(model: unknown): string | ModelReference {
    if (typeof model === 'string') return model;
    if (model && typeof model === 'object') {
        const m = model as Record<string, unknown>;
        if (typeof m.aliasId === 'string') return { aliasId: m.aliasId };
        if (typeof m.providerId === 'string' && typeof m.providerModelId === 'string') {
            return {
                providerId: m.providerId as ProviderType,
                providerModelId: m.providerModelId,
                region: typeof m.region === 'string' ? m.region : undefined,
            };
        }
    }
    return '';
}

/** Label form of a model reference for messages, events, and invocation records. */
export function modelReferenceLabel(ref: string | ModelReference): string {
    if (typeof ref === 'string') return ref;
    if ('aliasId' in ref) return ref.aliasId;
    return `${ref.providerId}/${ref.providerModelId}`;
}

/**
 * Modality tokens that mean "sound". Providers do not agree on one spelling:
 * fal reports `audio`, Bedrock's Nova Sonic family reports `speech`. Treating
 * only one of them as audio silently hid every Bedrock speech model from the
 * `audio` and `transcribe` pickers.
 */
const AUDIO_MODALITIES = ['audio', 'speech'];

const hasAudio = (modalities: string[]): boolean =>
    modalities.some((m) => AUDIO_MODALITIES.includes(m));

/** Derive capabilities from a provider model's modalities, or honor an alias's declared capability. */
export function deriveCapabilities(pm: ProviderModel, declared?: Capability): Capability[] {
    if (declared) return [declared];
    const inp = (pm.inputModalities ?? []).map((m) => m.toLowerCase());
    const out = (pm.outputModalities ?? []).map((m) => m.toLowerCase());
    const inferenceTypes = (pm.inferenceTypesSupported ?? []).map((t) => t.toLowerCase());
    const caps: Capability[] = [];
    // A declared audio-analysis model READS sound; it never generates it. AudioShake's
    // stem models return audio FILES, so the modality pair alone would file them under
    // the generative `audio` capability beside ElevenLabs text-to-speech, and an audio
    // picker would offer a stem separator for a voice-over.
    const analysesAudio = pm.audioAnalysis !== undefined;
    if (out.includes('image')) caps.push('image');
    if (out.includes('video')) caps.push('video');
    if (hasAudio(out) && !analysesAudio) caps.push('audio');
    if (out.includes('embedding') || inferenceTypes.some((t) => t.includes('embed'))) caps.push('embed');
    // Speech-to-text: audio in, text out. Derived from the PAIR because output
    // alone is indistinguishable from an LLM — without this a Whisper-class
    // model surfaces only as `chat` and no capability-filtered picker can find
    // it.
    if (hasAudio(inp) && out.includes('text')) caps.push('transcribe');
    // `media-embedding` is DECLARED, not derived — the only capability here that
    // is. Its defining terms (vector width, batch ceiling, artifact version) appear
    // in no provider's modality list, so there is nothing to infer them from.
    // Deriving it from "non-text input + embedding output" would also have caught
    // TwelveLabs Marengo, an async-only family carrying none of those terms, and
    // that entry would then advertise a contract it cannot honour — the inline
    // image path would open for a model with no synchronous API at all.
    if (pm.mediaEmbedding) caps.push('media-embedding');
    // `decide` is declared by the presence of `decision`, like media-embedding: a decision
    // model takes text (+ images) and returns probabilities, which no modality pair names.
    if (pm.decision) caps.push('decide');
    // `vision` is declared the same way: labels and boxes are no modality pair.
    if (pm.vision) caps.push('vision');
    // `segment` too: a mask per instance is no modality pair.
    if (pm.segmentation) caps.push('segment');
    // `upscale` too: an enlarged clip is no modality pair.
    if (pm.upscale) caps.push('upscale');
    // `rerank` is DECLARED too, and for a sharper reason than media-embedding's: it is not
    // merely un-inferable, it is actively INDISTINGUISHABLE from `chat` by modality. A
    // cross-encoder takes text and returns text, so deriving it would hand the rerank
    // capability to every chat model in the catalog — and a chat model will answer a rerank
    // request with prose, which scores nothing and reorders nothing while the caller reports
    // that reranking ran. That is the one failure a capability filter exists to prevent, so
    // the capability comes from the alias an operator wrote and from nowhere else.
    //
    // Note there is no `if (pm.rerank)` arm: unlike media-embedding there are no provider
    // catalog terms to key off, so an alias's `capability` field is the only source. It
    // arrives through the `declared` short-circuit at the top of this function.
    // `chat` needs text on BOTH sides. Keying it off the output alone made every
    // speech-to-text model advertise itself as a chat model, so the chat picker
    // offered things that physically cannot accept a prompt (a VAD endpoint, a
    // Whisper variant). A model with no declared modalities still falls back to
    // `chat` so an under-described catalog entry stays selectable somewhere.
    //
    // Neither half applies to a declared audio-analysis model. It is not
    // under-described — its contract is the spec it declares — and AudioShake
    // alignment, which takes a transcript as text and answers in text, still cannot
    // follow a prompt. Without this, withholding `audio` above would send every stem
    // model to the chat picker through the fallback.
    if (!analysesAudio && (caps.length === 0 || (out.includes('text') && inp.includes('text')))) {
        caps.push('chat');
    }
    return caps;
}

/**
 * Hydrate a concrete provider-model pointer into a ResolvedModel. Pricing and
 * metadata come from the synced ProviderModel when available (else cost resolves
 * to null).
 *
 * @throws {NotFoundError} when the provider model is not in the synced catalog
 */
export async function hydratePointer(
    pointer: ProviderModelPointer,
    context: RequestContext,
    source: ResolvedSource,
    aliasMeta?: { capability?: Capability; tags?: string[]; displayName?: string; description?: string },
): Promise<ResolvedModel> {
    const pm = await getProviderModel(context.tenantId, pointer.providerId, pointer.providerModelId);
    if (!pm) {
        throw new NotFoundError(`${pointer.providerId}/${pointer.providerModelId}`);
    }
    const now = new Date().toISOString();
    const modelId =
        source.kind === 'alias' ? source.aliasId : `${pointer.providerId}/${pointer.providerModelId}`;
    return {
        modelId,
        type: 'model',
        tenantId: context.tenantId,
        providerId: pointer.providerId,
        providerModelId: pointer.providerModelId,
        // Region precedence: explicit pointer → provider's synced/default region.
        // A Bedrock pin is honoured only within the catalog row's geography:
        // shipped templates pin us-east-1, and an EU deployment must not process
        // data in the US because of it. Other providers keep the pin as given.
        region:
            pointer.region &&
            (pointer.providerId !== 'bedrock' || pinnedRegionApplies(pointer.region, pm.region))
                ? pointer.region
                : pm.region,
        displayName: aliasMeta?.displayName ?? pm.modelName ?? modelId,
        description: aliasMeta?.description ?? '',
        capabilities: deriveCapabilities(pm, aliasMeta?.capability),
        // Carried raw (not just as derived capabilities) so the destination
        // profile can gate a multimodal prompt without a second catalog read.
        inputModalities: pm.inputModalities ?? [],
        outputModalities: pm.outputModalities ?? [],
        // Transport and the media-embedding contract are carried for the same
        // reason the raw modalities are: the embed route needs the batch cap and
        // the artifact version on every call, and a second catalog read for facts
        // already in hand is latency on the hot path.
        transport: pm.transport,
        mediaEmbedding: pm.mediaEmbedding,
        // Carried for the reason the type has always declared it: the job path refuses
        // an AudioShake request whose mode is not the one the catalog row names, and
        // checks each stem target's mode, from facts already in hand.
        ...(pm.audioAnalysis ? { audioAnalysis: pm.audioAnalysis } : {}),
        ...(pm.vision ? { vision: pm.vision } : {}),
        ...(pm.segmentation ? { segmentation: pm.segmentation } : {}),
        ...(pm.upscale ? { upscale: pm.upscale } : {}),
        ...(pm.huggingface ? { huggingface: pm.huggingface } : {}),
        // Carried so the invoke path can refuse a capability the model lacks
        // (`diarize` against `diarization: 'none'`) with a typed 422 from facts
        // already in hand, rather than discovering it in the output.
        ...(pm.speech ? { speech: pm.speech } : {}),
        // Carried for a stronger reason than latency: the policy gate refuses on
        // this fact, so resolving it separately would open a window where the
        // catalog says a model trains on input and the gate does not know.
        trainsOnInput: pm.trainsOnInput,
        ...(pm.unsupportedReason ? { unsupportedReason: pm.unsupportedReason } : {}),
        // Carried beside `unsupportedReason`, and for the same reason: the invoke and
        // job paths refuse on it, and reading it separately would open a window where
        // the catalog says the account is not entitled and the refusal does not know.
        ...(pm.access ? { access: pm.access } : {}),
        supportsStreaming: pm.responseStreamingSupported ?? false,
        supportsAsyncJobs: (pm.inferenceTypesSupported ?? []).some((t) => /async|batch/i.test(t)),
        // Carried so the Bedrock adapter can map bare foundation-model ids to a
        // regional inference-profile id for INFERENCE_PROFILE-only models.
        inferenceTypesSupported: pm.inferenceTypesSupported ?? [],
        // Carried so the invoke-time mapping and the policy gate decide the route from
        // the profiles Bedrock actually offers. Ignored when a pointer overrides the
        // Region (see `inferenceProfileRegion`).
        ...(pm.geoInferenceProfileId ? { geoInferenceProfileId: pm.geoInferenceProfileId } : {}),
        ...(pm.globalInferenceProfileId ? { globalInferenceProfileId: pm.globalInferenceProfileId } : {}),
        ...(pm.inferenceProfileRegion ? { inferenceProfileRegion: pm.inferenceProfileRegion } : {}),
        status: pm.status,
        tags: aliasMeta?.tags ?? [],
        // Always surface the synced pricing so cost calculation works for both
        // alias and direct refs; top-level `pricing` wins over any stale copy
        // embedded in `metadata`.
        metadata: {
            ...(pm.metadata ?? {}),
            ...(pm.pricing ? { pricing: pm.pricing } : {}),
        },
        deprecation: null,
        createdBy: context.userId,
        createdAt: now,
        updatedAt: now,
        version: 1,
        source,
    };
}

/**
 * Resolve a unified model reference to a ResolvedModel.
 *
 *  - alias id with one route and no conditions ⇒ PASSTHROUGH
 *  - alias id with multiple routes            ⇒ ordered by `alias.routingStrategy`
 *                                               (see route-selection.ts), with failover
 *  - direct "providerId/providerModelId" / ModelReference ⇒ direct (still catalog-resolved)
 *
 * Status mapping (removed → 410, deprecated → warn) and policy enforcement remain the
 * caller's responsibility (mirrors the existing invoke flow), so direct references are
 * governed identically to alias references.
 *
 * @throws {NotFoundError} alias or provider model missing
 * @throws {AllRoutesFailedError} multi-route alias with no usable route
 */
export async function resolveModelReference(
    ref: string | ModelReference,
    context: RequestContext,
    options: OrderOptions = {},
): Promise<ResolvedModel> {
    const norm = normalizeModelReference(ref);

    // Direct reference — no stored alias
    if (!('aliasId' in norm)) {
        return hydratePointer(norm, context, { kind: 'direct' });
    }

    const alias = await getAlias(context.tenantId, norm.aliasId);
    if (!alias) {
        throw new NotFoundError(norm.aliasId);
    }
    // The alias's own switch and lifecycle were stored and never read, so a
    // disabled or removed alias kept routing. `deprecated` resolves; it is a warning.
    if (alias.enabled === false) {
        throw new AliasUnavailableError(alias.aliasId, 'disabled');
    }
    if (alias.status === 'removed') {
        throw new AliasUnavailableError(alias.aliasId, 'removed');
    }
    // A built-in alias still waiting for its default model: visible in the
    // catalog, refused here with the reason, ready once a sync finds the model.
    if (alias.builtIn && alias.readiness === 'not_ready') {
        throw new AliasUnavailableError(alias.aliasId, 'not_ready', alias.readinessReason);
    }

    const meta = {
        capability: alias.capability,
        tags: alias.tags,
        displayName: alias.displayName,
        description: alias.description,
    };

    // Passthrough: single enabled route, no conditions ⇒ no rule evaluation. A
    // disabled single route falls through to the routed branch, which filters it
    // out and reports the alias exhausted.
    if (
        alias.routes.length === 1 &&
        !alias.routes[0]?.conditions &&
        alias.routes[0]?.enabled !== false
    ) {
        return hydratePointer(
            alias.routes[0].target,
            context,
            { kind: 'alias', aliasId: alias.aliasId, routeIndex: 0 },
            meta,
        );
    }

    // Routed: filter by conditions, hydrate the eligible candidates, order them by
    // the alias's strategy, then fail over down that order on missing/removed.
    //
    // Hydration happens BEFORE ordering (and in parallel) because two of the four
    // strategies rank on catalog facts — synced pricing and latency tier — that
    // only exist on the hydrated provider model. `rule_based` could stay lazy, but
    // one code path that every strategy shares is worth N ≤ 20 concurrent
    // point-reads on a routed alias; the passthrough hot path above is untouched.
    // Same rule as the alias writers: only a multi-route weighted alias must carry a
    // weight. A single route is the only candidate, so it needs none.
    if (alias.routingStrategy === 'weighted' && alias.routes.length > 1) {
        assertWeightedRoutes(alias.aliasId, alias.routes);
    }

    const eligible = alias.routes
        .map((route, index) => ({ route, index }))
        .filter(({ route }) => route.enabled !== false)
        .filter(({ route }) => !route.conditions || conditionsMatch(route.conditions, context));

    const routesTried: TriedRoute[] = [];
    const hydrated = await Promise.all(
        eligible.map(async ({ route, index }) => {
            const modelLabel = `${route.target.providerId}/${route.target.providerModelId}`;
            try {
                const resolved = await hydratePointer(
                    route.target,
                    context,
                    { kind: 'alias', aliasId: alias.aliasId, routeIndex: index },
                    meta,
                );
                return { route, index, resolved, modelLabel };
            } catch {
                routesTried.push({ modelId: modelLabel, error: 'model_not_found' });
                return null;
            }
        }),
    );

    const candidates: Array<RouteCandidate & { resolved: ResolvedModel }> = hydrated
        .filter((h): h is NonNullable<typeof h> => h !== null)
        .map((h) => ({
            route: h.route,
            index: h.index,
            resolved: h.resolved,
            pricing: h.resolved.metadata.pricing,
            latencyTier: h.resolved.metadata.latencyTier,
        }));

    for (const candidate of orderRoutes(alias.routingStrategy, candidates, options)) {
        const { resolved } = candidate as typeof candidates[number];
        if (resolved.status === 'removed') {
            routesTried.push({
                modelId: `${resolved.providerId}/${resolved.providerModelId}`,
                error: 'model_removed',
            });
            continue;
        }
        return resolved;
    }
    throw new AllRoutesFailedError(alias.aliasId, routesTried);
}
