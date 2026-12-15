/**
 * Where a saved generated artifact goes, and what it carries with it.
 *
 * Saving is a **tagged copy into a connector-watched bucket**, not a registration
 * call. That is the whole design, and it is worth stating plainly because the
 * obvious implementation is worse:
 *
 * The intake bucket is watched by a managed connector, so an object landing there
 * raises `ObjectIngested` and the connector worker registers the asset and the
 * default pipelines run. Registering from here instead would emit `AssetCreated`,
 * which the shipped pipeline templates do not trigger on — the asset would exist,
 * be searchable, and have no proxy, thumbnail or embeddings. It would also risk
 * double-registration once the connector saw the same object.
 *
 * So this module owns the pure decisions — the destination key, the tag set, and
 * the provenance the save DECLARES to the asset owner before the copy
 * (`buildSaveProducedBy`): the model and provider as the catalog names them, the
 * prompt as sent, the parameters, the sources. The connector's registration of
 * the copy records that declared stamp; the tags remain only as the fallback for
 * a reader that sees the object without its registration. See
 * `contracts/provenance/README.md` § Generated media.
 *
 */

import { createHash } from 'node:crypto';

import {
    inlinePrompt,
    modelSnapshot,
    sanitizeParameters,
    type GenerationContribution,
    type GenerationParameters,
} from '../domain/provenance.js';

/** Who owns the result, which decides the key root. */
export type SaveOwner = 'shared' | 'user';

/**
 * What relationship the saved artifact bears to an existing asset.
 *
 * `new_asset` is the only intent that names no source. The others do, and the
 * distinction between them is not about the bytes but about what is being claimed:
 *
 * - `derivative_of` — the content was altered. A new asset, linked `DERIVED_FROM`.
 * - `representation_of` — byte-identical, different container or codec. NOT a new
 *   asset; a representation of the existing one.
 * - `version_of` — a new version of a chosen representation. The original is never
 *   superseded.
 */
export type SaveIntent = 'new_asset' | 'derivative_of' | 'representation_of' | 'version_of';

export interface SaveRequest {
    jobId: string;
    intent: SaveIntent;
    owner: SaveOwner;
    /**
     * What the artifact was made from. Required for every intent except
     * `new_asset`.
     *
     * Plural because `derivative_of` legitimately has several sources — a
     * composite of two images, or a prompt built by describing three — and each
     * one earns its own `DERIVED_FROM` edge. `representation_of` and `version_of`
     * take exactly one: both claim the object IS (or extends) a specific asset,
     * and "a representation of these three assets" is not a well-formed claim.
     * `assertSaveRequestCoherent` enforces the cardinality per intent.
     */
    sourceAssetIds?: readonly string[];
    /** Required for `version_of`: which representation to extend. */
    representationId?: string;
}

/**
 * The single asset a save's intent points at, or undefined.
 *
 * The first source is the primary one: it is what the single-target intents
 * claim against, and what the object tags name as THE source. Additional
 * sources are provenance, recorded as further `DERIVED_FROM` edges by the
 * caller that registers the asset.
 */
export function primarySourceAssetId(request: {
    sourceAssetIds?: readonly string[];
}): string | undefined {
    return request.sourceAssetIds?.[0];
}

/** Root prefixes, matching the uploads contexts that own these keys. */
const ROOT_BY_OWNER: Record<SaveOwner, string> = {
    shared: 'shared',
    user: 'user',
};

/**
 * The destination key for a save.
 *
 * Deterministic in (owner, tenant, user, job, index, intent, target) and **carries
 * no random component**, which is what makes the save idempotent: a double-click
 * copies the same bytes to the same key, and S3 overwrites it with an identical
 * object rather than minting a second asset. A `uuid` here — as the upload key
 * generators use, correctly, for user-chosen files — would turn every retry into a
 * duplicate.
 *
 * The intent and its target are part of the key, and that is a correction. Without
 * them every intent for one job resolved to ONE key, so a second save of the same
 * artifact with a different intent landed on a uri the core already knew and
 * resolved to `no_op` — the card then polled, found the asset from the FIRST save,
 * and reported success for something that had not happened. Saving one artifact
 * both as its own asset and as a representation of another are both legitimate, so
 * they need separate destinations.
 *
 * `new_asset` keeps the original shape with no discriminator, so keys already
 * written stay addressable. Changing them would make the next save of an
 * already-saved job land somewhere new and register a duplicate.
 *
 * Tenant-first in both roots. `shared` omits the user segment because the tenant
 * owns the result and the saver is only attribution; a key carrying `{userId}`
 * would assert personal ownership of shared library content.
 */
export function saveDestinationKey(params: {
    owner: SaveOwner;
    tenantId: string;
    userId: string;
    jobId: string;
    fileName: string;
    index?: number;
    intent?: SaveIntent;
    sourceAssetIds?: readonly string[];
    representationId?: string;
}): string {
    const root = ROOT_BY_OWNER[params.owner];
    const scope =
        params.owner === 'shared' ? `${params.tenantId}` : `${params.tenantId}/${params.userId}`;
    const leaf = sanitizeFileName(params.fileName);
    const claim = saveClaimSegment(params);
    // The job id is the idempotency anchor; the index keeps a multi-output job's
    // artifacts distinct under it, and the claim keeps its intents distinct.
    return `${root}/${scope}/generated/${params.jobId}${claim}/${params.index ?? 0}-${leaf}`;
}

/**
 * The path segment that distinguishes one save intent from another, or `''`.
 *
 * Empty for `new_asset` and for anything without a target, so the shipped key shape
 * is unchanged in the common case. Otherwise it names the derivation and what it
 * points at, which is exactly what makes two saves of one artifact different saves.
 *
 * With several sources the primary one still names the segment and a digest of the
 * WHOLE sorted set is appended. Spelling every id out would overrun
 * `sanitizeFileName`'s 120-character ceiling at four sources and silently truncate,
 * which would make two different source sets share a key — the one failure mode
 * this segment exists to prevent. The digest is over the sorted set so the key does
 * not depend on the order the caller happened to list them in.
 */
function saveClaimSegment(params: {
    intent?: SaveIntent;
    sourceAssetIds?: readonly string[];
    representationId?: string;
}): string {
    const sources = params.sourceAssetIds ?? [];
    const primary = sources[0];
    if (!params.intent || params.intent === 'new_asset' || !primary) return '';
    const derivation = DERIVATION_BY_INTENT[params.intent];
    const target = sanitizeFileName(primary);
    // Only when there IS more than one, so a single-source key is byte-identical
    // to the one already shipped. Changing it would make the next save of an
    // already-saved job land on a new key and register a duplicate.
    const extra = sources.length > 1 ? `-and${sources.length - 1}-${sourceSetDigest(sources)}` : '';
    // The representation only for `version_of`, where two versions of DIFFERENT
    // representations of one asset are different saves.
    const rep =
        params.intent === 'version_of' && params.representationId
            ? `-${sanitizeFileName(params.representationId)}`
            : '';
    return `/${derivation}-${target}${extra}${rep}`;
}

/**
 * A short, order-independent digest of a source set.
 *
 * Sorted and de-duplicated first so the same set always digests the same way; the
 * caller's ordering is meaningful only for choosing the primary source, not for
 * identity.
 */
function sourceSetDigest(sourceAssetIds: readonly string[]): string {
    const canonical = [...new Set(sourceAssetIds)].sort().join('|');
    return createHash('sha256').update(canonical).digest('hex').slice(0, 8);
}

/**
 * Strip anything that would make a key awkward to address.
 *
 * Deliberately narrow: the provider chose this name, not a user, so there is no
 * need to preserve unusual characters — only to keep the extension, which asset
 * classification reads alongside the content type.
 */
export function sanitizeFileName(fileName: string): string {
    const cleaned = fileName
        .trim()
        .replace(/[^a-zA-Z0-9._-]+/g, '-')
        .replace(/^-+|-+$/g, '');
    return cleaned.length > 0 ? cleaned.slice(0, 120) : 'generated';
}

/**
 * The `medialake-*` tags stamped on the copied object.
 *
 * Mirrors `uploads/registration.py`'s vocabulary exactly — the registration core
 * captures object tags as the asset's `source_tags`, so these ARE the provenance.
 * Divergence here would silently produce assets whose lineage cannot be read.
 *
 * Values are dropped when empty because S3 rejects an empty tag value, and an
 * absent tag is meaningfully different from a blank one: it says "not generated"
 * rather than "generated by nothing".
 */
export function saveObjectTags(params: {
    request: SaveRequest;
    userId: string;
    provider: string;
    modelId: string;
}): Record<string, string> {
    const { request } = params;
    const tags: Record<string, string> = {
        'medialake-uploaded-by': params.userId,
        // The save is an upload as far as intake is concerned; the context names
        // which root it landed in so the two are not conflated later.
        'medialake-context': request.owner === 'shared' ? 'shared_media' : 'user_media',
        'medialake-model-job': request.jobId,
    };
    if (params.provider) tags['medialake-model-provider'] = params.provider;
    if (params.modelId) tags['medialake-model-id'] = params.modelId;
    // Source and derivation travel together: one says what this was made from, the
    // other what relationship the result bears to it.
    //
    // All sources go in the one tag, space-separated. Space because an S3 tag value
    // admits only letters, numbers, spaces and `+ - = . _ : / @` — the `|` framing
    // the graph layer uses for multivalue properties is NOT legal here, and using it
    // would have the copy rejected. A single source encodes to exactly the id, so
    // assets already tagged read back unchanged.
    const sources = request.sourceAssetIds ?? [];
    if (sources.length > 0 && request.intent !== 'new_asset') {
        tags['medialake-source-asset'] = encodeSourceAssetTag(sources);
        tags['medialake-derivation'] = DERIVATION_BY_INTENT[request.intent];
    }
    // `representation_of` claims the object IS the existing asset in another
    // container, so it must not mint a second asset. `medialake-asset-id` is what
    // the registration core reads to decide that: an asset-id claim with no
    // representation-id and no known location resolves to RECONCILE-additive, which
    // registers a new Representation on the named asset. No new mechanism — the
    // decision rule has had this branch all along and nothing was setting the tag.
    //
    // Deliberately NOT set for `derivative_of`. That intent wants a NEW asset with a
    // DERIVED_FROM link, and this tag would instead fold it into the source as one
    // more representation — quietly losing the fact that the content was altered.
    if (request.intent === 'representation_of' && sources[0]) {
        tags['medialake-asset-id'] = sources[0];
        // Stated rather than defaulted. The core has a default for an attached
        // representation, but relying on it would mean this save's classification
        // changed whenever that default did — and `source/original` would be wrong
        // regardless: it means the bytes exactly as the asset was ingested, and the
        // asset already has those. This is the same content in another container.
        tags['medialake-representation-purpose'] = 'master/mezzanine';
    }
    // `version_of` is not a tag: the save declares it as the write's intent
    // (`saveIntentDeclaration`), which the registration of the copy reads (asset
    // versions; object tags no longer link versions).
    return Object.fromEntries(Object.entries(tags).map(([k, v]) => [k, s3TagValue(v)]));
}

/** The most characters S3 takes in one tag value. */
const S3_TAG_VALUE_MAX = 256;

/**
 * A value S3 accepts as an object tag: letters, numbers, spaces and `+ - = . _ : / @`,
 * at most 256 characters. Anything else becomes `_`. A self-hosted model id carries a
 * `#variant` (`huggingface/Comfy-Org/SeedVR2#3b`), and S3 refused the whole copy with
 * InvalidTag, so no self-hosted output could be saved (found on dev17).
 */
export function s3TagValue(value: string): string {
    return value.replace(/[^\p{L}\p{N}\s+\-=._:/@]/gu, '_').slice(0, S3_TAG_VALUE_MAX);
}

/** Delimiter for several sources in one object tag. See `saveObjectTags`. */
export const SOURCE_ASSET_TAG_DELIMITER = ' ';

/**
 * Encode a source set for the `medialake-source-asset` object tag.
 *
 * Order is preserved so the primary source stays first — readers that want only
 * the target of the intent take the head. De-duplicated because the same asset
 * named twice is one source, and a repeat would produce a second identical
 * `DERIVED_FROM` edge.
 */
export function encodeSourceAssetTag(sourceAssetIds: readonly string[]): string {
    return [...new Set(sourceAssetIds)].join(SOURCE_ASSET_TAG_DELIMITER);
}

/** The derivation recorded per intent. `new_asset` records none. */
const DERIVATION_BY_INTENT: Record<Exclude<SaveIntent, 'new_asset'>, string> = {
    derivative_of: 'derivative',
    representation_of: 'representation',
    version_of: 'version',
};

/** Raised when a save request cannot be honoured as written. */
export class InvalidSaveRequestError extends Error {
    readonly code = 'INVALID_SAVE_REQUEST';

    constructor(message: string) {
        super(message);
        this.name = 'InvalidSaveRequestError';
    }
}

/**
 * Reject a request that names an intent it cannot satisfy.
 *
 * Checked before anything is copied. A save that landed bytes and then failed to
 * link them would leave an unattached asset that looks deliberate, which is harder
 * to notice than an outright rejection.
 */
export function assertSaveRequestCoherent(request: SaveRequest): void {
    const sources = request.sourceAssetIds ?? [];
    if (request.intent === 'new_asset') {
        if (sources.length > 0) {
            throw new InvalidSaveRequestError(
                'new_asset takes no sourceAssetIds; use derivative_of to record what it came from',
            );
        }
        return;
    }
    if (sources.length === 0) {
        throw new InvalidSaveRequestError(`${request.intent} requires sourceAssetIds`);
    }
    // Both single-target intents claim the object IS, or extends, one specific
    // asset. Several sources would make the claim ambiguous, and picking the first
    // silently would attach the artifact to an asset the caller did not choose.
    // Only `derivative_of` — a new work made from things — takes more than one.
    if (request.intent !== 'derivative_of' && sources.length > 1) {
        throw new InvalidSaveRequestError(
            `${request.intent} takes exactly one sourceAssetId, got ${sources.length}: ` +
                'use derivative_of to record several sources',
        );
    }
    if (new Set(sources).size !== sources.length) {
        throw new InvalidSaveRequestError('sourceAssetIds must not repeat an asset');
    }
    if (request.intent === 'version_of' && !request.representationId) {
        // Versions are per-representation, so "a new version of the asset" is not a
        // well-formed instruction — it has to say of WHICH representation.
        throw new InvalidSaveRequestError(
            'version_of requires representationId: versions are per-representation',
        );
    }
}

// ---------------------------------------------------------------------------
/**
 * The intent a `version_of` save declares with its provenance, or undefined.
 *
 * Names both halves, because versions are per-representation and "a new version of
 * the asset" is not a well-formed instruction (`assertSaveRequestCoherent` requires
 * both). The prior versions stay retrievable: a version adds, it destroys nothing.
 */
export function saveIntentDeclaration(request: {
    intent: SaveIntent;
    sourceAssetIds?: readonly string[];
    representationId?: string;
}): { intent: 'version_of'; assetId: string; representationId: string } | undefined {
    const assetId = request.sourceAssetIds?.[0];
    if (request.intent !== 'version_of' || !assetId || !request.representationId) return undefined;
    return { intent: 'version_of', assetId, representationId: request.representationId };
}

// Provenance declaration (the stamp the asset owner records for the saved copy)
// ---------------------------------------------------------------------------

/** What the save declares to the asset owner for each object it lands. */
export interface SaveProducedBy {
    /** The user who saved — the stamp's actor (`origin: model`). */
    savedBy: string;
    contributions: GenerationContribution[];
    derivedFrom: { kind: 'asset'; id: string }[];
    /**
     * The agent run that asked for the save, when the call came through the agent
     * gateway: the facts the custom authorizer bound the call to (decided
     * 2026-11-07, B). The asset owner records them on the stamp (`agentRun`) when
     * the run was launched by the user who saved.
     */
    agentRun?: AgentRunFacts;
}

/** A gateway call's run, as the custom authorizer's context names it. */
export interface AgentRunFacts {
    verified: true;
    invocationId: string;
    agent: { kind: 'agent'; id: string; nameAtWrite: string; version?: string };
    kind: string;
    principalId: string;
    sessionId?: string;
}

/** The parts of a job record the declaration is built from. */
export interface SavedJobFacts {
    jobId: string;
    provider: string;
    providerModelId: string;
    logicalModelId?: string | null;
    requestPayload: Record<string, unknown>;
    timing?: { startedAt?: string | null; completedAt?: string | null } | null;
}

/**
 * The generation parameters a caller supplied, flattened from the request input.
 *
 * `config` (size/quality/style) and `durationSeconds` first, then the provider
 * `options`; the prompt, input media and source ids are not parameters (they are
 * `inlinePrompt` and `derivedFrom`). {@link sanitizeParameters} strips anything
 * that grants access.
 */
export function generationParameters(
    input: Record<string, unknown>,
): GenerationParameters | undefined {
    const flat: Record<string, unknown> = {};
    const options = input.options;
    if (options && typeof options === 'object' && !Array.isArray(options)) {
        Object.assign(flat, options);
    }
    const config = input.config;
    if (config && typeof config === 'object' && !Array.isArray(config)) {
        Object.assign(flat, config);
    }
    for (const key of ['durationSeconds', 'aspectRatio', 'size', 'seed']) {
        if (input[key] !== undefined) flat[key] = input[key];
    }
    return sanitizeParameters(flat);
}

/**
 * The provenance the save declares: ONE contribution for the job (the model as
 * the catalog names it now, the prompt as sent, the caller's parameters, when it
 * ran) and every asset the generation was made from — the job's input sources and
 * the save's own targets. Pure: the caller supplies the catalog names.
 *
 * The asset owner re-validates all of it and drops any source that is not the
 * saving tenant's, so this never needs to be trusted for tenancy.
 */
export function buildSaveProducedBy(params: {
    request: SaveRequest;
    job: SavedJobFacts;
    userId: string;
    modelName?: string | null;
    providerName?: string | null;
}): SaveProducedBy {
    const { request, job } = params;
    const input = job.requestPayload ?? {};
    const contribution: GenerationContribution = {
        role: request.intent === 'new_asset' ? 'generation' : DERIVATION_BY_INTENT[request.intent],
        invocationId: job.jobId,
        model: modelSnapshot({
            modelId: job.logicalModelId || job.providerModelId,
            providerId: job.provider,
            providerModelId: job.providerModelId,
            displayName: params.modelName ?? '',
        }),
        assurance: 'asserted',
        hops: 0,
    };
    if (job.provider) {
        contribution.provider = {
            kind: 'provider',
            id: job.provider,
            nameAtWrite: params.providerName ?? '',
        };
    }
    const prompt = inlinePrompt(input.prompt);
    if (prompt) contribution.inlinePrompt = prompt;
    const parameters = generationParameters(input);
    if (parameters) contribution.parameters = parameters;
    const invokedAt = job.timing?.completedAt ?? job.timing?.startedAt ?? undefined;
    if (invokedAt) contribution.invokedAt = invokedAt;

    const inputSources = Array.isArray(input.sourceAssetIds)
        ? (input.sourceAssetIds as unknown[]).map((v) => String(v).trim())
        : [];
    const sources = [...new Set([...(request.sourceAssetIds ?? []), ...inputSources])].filter(
        (id) => id.length > 0,
    );
    return {
        savedBy: params.userId,
        contributions: [contribution],
        derivedFrom: sources.map((id) => ({ kind: 'asset' as const, id })),
    };
}
