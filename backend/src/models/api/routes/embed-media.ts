/**
 * The synchronous media-embedding path.
 *
 * Reached from `POST /models/embed` when the resolved model declares
 * `media-embedding`. It is a branch of that route rather than a sibling route, and
 * that was a deliberate correction to an earlier draft: a second `embed-media`
 * route would leave two embedding surfaces with different modality rules, different
 * limits and different response shapes, and a caller would have to know which model
 * lived behind which. The existing route already models media — items carry
 * `modality` and an open `content` record, and `mediaReferenceOf` already resolves
 * `s3Uri`/`uri`/`url` — so what was missing was a *synchronous* path, not a route.
 *
 * Split into its own module because the route function was already long and this
 * adds a transport call, a reference check, a geometry decision and a spill
 * decision. The route keeps the shared lifecycle (resolve → policy → boundary
 * checks → mode) and hands off.
 */

import { S3Client, PutObjectCommand } from '@aws-sdk/client-s3';
import { createHash } from 'node:crypto';
import { jsonResponse } from '@medialake/utilities';
import { Logger } from '@aws-lambda-powertools/logger';
import type { EmbedItem, ResolvedModel } from '../../domain/models.js';
import { InvalidEmbedItemError, mediaReferenceOf } from '../../domain/embed-routing.js';
import {
    DEFAULT_GEOMETRY,
    assertReferencesAllowed,
    buildManifest,
    isCalibratedGeometry,
    mustSpillToArtifact,
} from '../../domain/media-embedding.js';
import { invokeInternalEmbed, transportKey } from '../../infra/internal-lambda.js';

const logger = new Logger({ serviceName: 'models-embed-media' });

let s3Client: S3Client | null = null;
function s3(): S3Client {
    s3Client ??= new S3Client({});
    return s3Client;
}

/**
 * The bucket media may be read from, and the bucket artifacts are written to.
 *
 * One bucket for both because it is the pipeline bucket: the frames a caller names
 * were written there by an earlier node in the same run, and the spilled manifest is
 * read by a later one. Read from the environment rather than the request — see
 * `assertReferencesAllowed` for why the request must not get a say.
 */
const PIPELINE_BUCKET = process.env.PIPELINE_BUCKET ?? '';

export interface EmbedMediaParams {
    ctx: { tenantId: string; userId: string; correlationId?: string };
    resolvedModel: ResolvedModel;
    items: readonly EmbedItem[];
    options: { geometry?: string; modelVersion?: string };
    invocationId: string;
    startTime: number;
    aliasId: string | null;
    routeIndex: number | null;
}

/**
 * Embed media items inline and return either the vectors or an artifact reference.
 *
 * Throws rather than returning error responses: every error type it can raise is
 * already mapped in the route's catch block, and duplicating that mapping here would
 * be two places to keep in sync about what a timeout means.
 */
export async function embedMediaInline(params: EmbedMediaParams): Promise<ReturnType<typeof jsonResponse>> {
    const { ctx, resolvedModel, items, options, invocationId, startTime } = params;

    if (!PIPELINE_BUCKET) {
        // Not a silent pass-through. Without the bucket name there is nothing to
        // validate references against, so the reference check would become a no-op
        // and the function's role would be the only boundary on what can be read.
        throw new Error(
            'PIPELINE_BUCKET is unset, so media references cannot be validated. Refusing ' +
                'to embed: the reference check is the only thing bounding which objects a ' +
                "caller can have the inference function read on its behalf.",
        );
    }

    // Resolve every item's reference ONCE, keyed by item id. The route already
    // guaranteed each media item has one (`assertItemsHaveContent`), and doing it
    // here keeps the id→reference association explicit rather than implied by
    // position — which is what the whole response contract depends on.
    const references = new Map<string, string>();
    for (const item of items) {
        const reference = mediaReferenceOf(item);
        if (reference !== null) references.set(item.id, reference);
    }
    assertReferencesAllowed(items, references, PIPELINE_BUCKET);

    const geometry = options.geometry ?? DEFAULT_GEOMETRY;
    if (!isCalibratedGeometry(geometry)) {
        // Warned, not refused. The shot-comparison thresholds assume `letterbox`, but a caller
        // may legitimately be embedding for something other than shot comparison,
        // and this module does not know every use case. What it can do is make the
        // choice visible in the record rather than silent.
        logger.warn('Media embedding requested with an uncalibrated geometry', {
            geometry,
            calibrated: DEFAULT_GEOMETRY,
            modelId: resolvedModel.modelId,
        });
    }

    // Every item MUST have resolved a reference. `assertItemsHaveContent` upstream is
    // per-modality — a `text` item satisfies it with `content.text` and no media
    // reference at all — and `syncModalitiesFor` returns `['text', 'image']` for a
    // media-embedding model, so `assertSyncModalities` waves text through on exactly the
    // models that route here. `embed.ts` then sends the WHOLE batch to this function
    // without splitting by modality.
    //
    // The old `references.get(id)!` silenced precisely that: the non-null assertion made
    // `undefined` type-check, so a text item in a media batch shipped `undefined` into a
    // `references: string[]` payload. It surfaced inside the inference Lambda as an
    // infrastructure-looking 500 rather than as the caller error it is.
    const orderedIds = items.map((item) => item.id);
    const missing = orderedIds.filter((id) => !references.has(id));
    if (missing.length > 0) {
        throw new InvalidEmbedItemError(
            missing[0]!,
            'media embedding requires a media reference (content.s3Uri, content.mediaUrl ' +
                'or content.url). The internal media models embed frames and have no text ' +
                'path, so a text item cannot be served on this route — send text to a ' +
                'text-embedding model, or retry with "async": true.',
        );
    }
    // Keyed by the resolved PROVIDER pair, not `resolvedModel.modelId`: for an
    // alias reference `modelId` is the alias id, which is not in the ARN map —
    // the provider pair is the same whichever way the model was referenced.
    const result = await invokeInternalEmbed(
        transportKey(resolvedModel.providerId, resolvedModel.providerModelId),
        {
            references: orderedIds.map((id) => references.get(id) as string),
            geometry,
            modelVersion: options.modelVersion,
        },
    );

    const dimension = resolvedModel.mediaEmbedding?.vectorDim ?? result.dim;
    if (resolvedModel.mediaEmbedding && result.dim !== resolvedModel.mediaEmbedding.vectorDim) {
        // A hard failure, not a warning. `vectorDim` is what any vector index was
        // created with, so a mismatch means these vectors cannot be stored — and
        // storing them anyway corrupts an index in a way no later read detects.
        throw new Error(
            `Model '${resolvedModel.modelId}' returned ${result.dim}-dimensional embeddings but ` +
                `the catalog declares ${resolvedModel.mediaEmbedding.vectorDim}. The published ` +
                'artifact and its catalog entry disagree; neither should be used until that is ' +
                'resolved.',
        );
    }

    const modelVersion = result.modelVersion ?? resolvedModel.mediaEmbedding?.modelVersion;
    const latencyMs = Date.now() - startTime;

    const diagnostics = {
        invocationId,
        latencyMs,
        modelVersion,
        geometry,
        // Item IDS, not indices — the design is explicit, and the reason survives
        // the spill: an index means nothing in an artifact the caller reads
        // separately from the request it sent.
        blackFrames: result.blackFrames ?? [],
    };

    const provider = {
        providerId: resolvedModel.providerId,
        providerModelId: resolvedModel.providerModelId,
        transport: resolvedModel.transport ?? 'http-openai',
    };

    // Decided from the SHAPE, before the large object exists. Serializing to
    // measure would allocate the very megabytes the budget exists to avoid, on the
    // path where the payload is largest.
    if (mustSpillToArtifact(orderedIds.length, dimension)) {
        const artifact = await writeManifest({
            tenantId: ctx.tenantId,
            invocationId,
            modelId: resolvedModel.modelId,
            modelVersion,
            dimension,
            ids: orderedIds,
            embeddings: result.embeddings,
        });
        logger.info('Media embeddings spilled to artifact', {
            uri: artifact.uri,
            itemCount: orderedIds.length,
            dimension,
        });
        return jsonResponse({
            resultArtifact: artifact,
            dimension,
            provider,
            usage: { inputTokens: 0, outputTokens: 0, units: orderedIds.length },
            diagnostics,
        });
    }

    return jsonResponse({
        embeddings: orderedIds.map((id, index) => ({
            id,
            embedding: result.embeddings[index]!,
        })),
        dimension,
        provider,
        usage: { inputTokens: 0, outputTokens: 0, units: orderedIds.length },
        diagnostics,
    });
}

interface WriteManifestParams {
    tenantId: string;
    invocationId: string;
    modelId: string;
    modelVersion?: string;
    dimension: number;
    ids: readonly string[];
    embeddings: readonly number[][];
}

/**
 * Write the manifest and return a `{uri, sha256}` reference (the manifest shape).
 *
 * The digest is of the exact bytes written, computed from the same buffer that is
 * uploaded — not recomputed from a re-serialization, which could differ in key order
 * and produce a digest that never matches what the consumer reads.
 */
async function writeManifest(params: WriteManifestParams): Promise<{ uri: string; sha256: string }> {
    const manifest = buildManifest(
        params.modelId,
        params.modelVersion,
        params.dimension,
        params.ids,
        params.embeddings,
    );
    const body = Buffer.from(JSON.stringify(manifest), 'utf8');
    const sha256 = createHash('sha256').update(body).digest('hex');
    const key =
        `tenants/${params.tenantId}/embeddings/${params.invocationId}/manifest.json`;

    await s3().send(
        new PutObjectCommand({
            Bucket: PIPELINE_BUCKET,
            Key: key,
            Body: body,
            ContentType: 'application/json',
            // The digest travels with the object as well as in the response, so a
            // consumer that only has the object can still verify it.
            Metadata: { sha256 },
        }),
    );

    return { uri: `s3://${PIPELINE_BUCKET}/${key}`, sha256 };
}

/** Reset the cached S3 client. Test seam only. */
export function __resetS3Client(): void {
    s3Client = null;
}
