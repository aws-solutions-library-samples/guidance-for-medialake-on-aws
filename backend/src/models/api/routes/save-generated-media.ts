/**
 * POST /models/jobs/{jobId}/save — keep a generated artifact as an asset.
 *
 * A **tagged copy** into the connector-watched intake bucket, and nothing more.
 * The connector worker sees the object, registers the asset and the default
 * pipelines run — so the saved media is indexed, searchable and has a proxy
 * exactly like an upload, with no code here participating in registration.
 *
 * Registering directly would be worse in two ways: the core emits `AssetCreated`,
 * which the shipped pipeline templates do not trigger on (the asset would exist
 * with no proxy, thumbnail or embeddings), and the connector would then register
 * the same object again.
 *
 * The asset id is therefore NOT available synchronously. That is inherent, not a
 * shortcut — registration happens after this returns. The response says so, and
 * the caller polls.
 *
 */

import { CopyObjectCommand, S3Client } from '@aws-sdk/client-s3';
import { Logger } from '@aws-lambda-powertools/logger';
import { jsonResponse, errorResponse } from '@medialake/utilities';

import type { RouteHandler } from '../router.js';
import { getJob } from '../../infra/invocation-repository.js';
import { loadPayload } from '../../infra/job-payload-store.js';
import { getProvider, getProviderModel } from '../../infra/catalog-repository.js';
import { declareProvenance, ProvenanceDeclarationError } from '../../infra/assets-client.js';
import { effectiveJobStatus } from '../../domain/job-status.js';
import {
    InvalidSaveRequestError,
    assertSaveRequestCoherent,
    saveDestinationKey,
    saveObjectTags,
    saveIntentDeclaration,
    buildSaveProducedBy,
    type AgentRunFacts,
    type SaveIntent,
    type SaveOwner,
    type SaveRequest,
} from '../../application/save-generated.js';
import { managedIntakeRootId } from '../../domain/intake-root.js';

const logger = new Logger({ serviceName: 'models-save-generated' });

/**
 * The sources named by a save request (`sourceAssetIds`).
 *
 * De-duplicated in first-seen order so the primary source stays the head, which
 * is what the single-target intents claim against.
 */
function readSourceAssetIds(body: Record<string, unknown>): string[] {
    const raw = Array.isArray(body.sourceAssetIds) ? body.sourceAssetIds : [];
    const ids = raw.map((value) => String(value).trim()).filter((value) => value.length > 0);
    return [...new Set(ids)];
}

const s3 = new S3Client({});

/** The intake bucket, published by the UploadsBucket construct to SSM. */
const UPLOADS_BUCKET = process.env.UPLOADS_BUCKET ?? '';

const INTENTS: readonly SaveIntent[] = [
    'new_asset',
    'derivative_of',
    'representation_of',
    'version_of',
];

const OWNERS: readonly SaveOwner[] = ['shared', 'user'];

export const saveGeneratedMedia: RouteHandler = async (event, ctx, params) => {
    const jobId = params.jobId;
    if (!jobId) {
        return errorResponse(400, 'VALIDATION_ERROR', 'jobId parameter is required');
    }
    if (!UPLOADS_BUCKET) {
        // Configuration, not user error: without the intake bucket there is nowhere
        // a save could land, and copying into the async-output bucket would produce
        // an asset that expires.
        logger.error('UPLOADS_BUCKET is not configured; cannot save generated media');
        return errorResponse(
            503,
            'SAVE_DESTINATION_UNAVAILABLE',
            'No intake bucket is configured for saving generated media',
        );
    }

    const body = event.body ? JSON.parse(event.body) : {};
    const intent = body.intent as SaveIntent;
    const owner = (body.owner ?? 'shared') as SaveOwner;

    if (!INTENTS.includes(intent)) {
        return errorResponse(
            422,
            'VALIDATION_ERROR',
            `intent must be one of: ${INTENTS.join(', ')}`,
        );
    }
    if (!OWNERS.includes(owner)) {
        return errorResponse(422, 'VALIDATION_ERROR', `owner must be one of: ${OWNERS.join(', ')}`);
    }

    const sourceAssetIds = readSourceAssetIds(body);

    const request: SaveRequest = {
        jobId,
        intent,
        owner,
        ...(sourceAssetIds.length > 0 ? { sourceAssetIds } : {}),
        ...(body.representationId ? { representationId: String(body.representationId) } : {}),
    };

    // Coherence first, before any copy. A save that landed bytes and then failed to
    // link them would leave an unattached asset that looks deliberate.
    try {
        assertSaveRequestCoherent(request);
    } catch (error) {
        if (error instanceof InvalidSaveRequestError) {
            return errorResponse(422, error.code, error.message);
        }
        throw error;
    }

    const job = await getJob(ctx.tenantId, jobId);
    if (!job) {
        return errorResponse(404, 'NOT_FOUND', `Job '${jobId}' not found`);
    }

    const { status } = effectiveJobStatus(job as Parameters<typeof effectiveJobStatus>[0]);
    if (status !== 'succeeded') {
        // Naming the status matters: "still running" and "failed" call for different
        // things from the caller, and both are common here.
        return errorResponse(
            409,
            'JOB_NOT_SAVEABLE',
            `Job '${jobId}' is ${status}; only a succeeded job has media to save`,
        );
    }

    const outputs = (job.mediaOutputs ?? []) as Record<string, unknown>[];
    const stored = outputs.filter(
        (o) => typeof o.s3Bucket === 'string' && typeof o.s3Key === 'string',
    );
    if (stored.length === 0) {
        // A succeeded job with no stored artifact is a chat completion, or one whose
        // artifact aged out of the working bucket. Either way there is nothing to
        // copy, and saying so beats registering an empty asset.
        return errorResponse(
            409,
            'NO_MEDIA_TO_SAVE',
            `Job '${jobId}' has no stored media artifact to save`,
        );
    }

    const provider = typeof job.provider === 'string' ? job.provider : '';
    const modelId = typeof job.providerModelId === 'string' ? job.providerModelId : '';
    const tags = saveObjectTags({
        request,
        userId: ctx.userId,
        provider,
        modelId,
    });

    // The stamp the asset owner records for each saved copy: the model as the
    // catalog names it now, the prompt as sent, the caller's parameters, the
    // sources. Declared BEFORE the copy so the connector's registration of the
    // copy finds it (the object tags above remain only as a fallback for
    // readers that see the object without its registration).
    const requestPayload = await savedRequestPayload(job);
    // The model as the catalog names it, and the provider as ITS record names it
    // (a model's `providerName` is the vendor — "Amazon" for Nova — not the
    // provider the call went through, "Amazon Bedrock").
    const [catalogModel, providerRecord] =
        provider && modelId
            ? await Promise.all([
                  getProviderModel(ctx.tenantId, provider, modelId).catch(() => null),
                  getProvider(ctx.tenantId, provider).catch(() => null),
              ])
            : [null, null];
    const agentRun = gatewayAgentRun(ctx);
    const producedBy = buildSaveProducedBy({
        request,
        userId: ctx.userId,
        modelName: catalogModel?.modelName ?? null,
        providerName: providerRecord?.displayName ?? null,
        job: {
            jobId,
            provider,
            providerModelId: modelId,
            logicalModelId: typeof job.logicalModelId === 'string' ? job.logicalModelId : null,
            requestPayload,
            timing: job.timing ?? null,
        },
    });
    if (agentRun) producedBy.agentRun = agentRun;
    // S3 takes tags on a copy as a URL-encoded query string.
    const tagging = Object.entries(tags)
        .map(([k, v]) => `${encodeURIComponent(k)}=${encodeURIComponent(v)}`)
        .join('&');

    const declaredIntent = saveIntentDeclaration({
        intent,
        ...(request.sourceAssetIds ? { sourceAssetIds: request.sourceAssetIds } : {}),
        ...(request.representationId ? { representationId: request.representationId } : {}),
    });
    // Destinations first, then every declaration, then every copy: a declaration
    // the owner refuses must stop the save before ANY byte lands, or a multi-output
    // job would leave some outputs saved with full provenance and others not at all.
    const plans = stored.map((output, index) => {
        const fileName = String(output.s3Key).split('/').pop() ?? 'generated';
        const destinationKey = saveDestinationKey({
            owner,
            tenantId: ctx.tenantId,
            userId: ctx.userId,
            jobId,
            fileName,
            index,
            intent,
            ...(request.sourceAssetIds ? { sourceAssetIds: request.sourceAssetIds } : {}),
            ...(request.representationId ? { representationId: request.representationId } : {}),
        });
        return { index, output, destinationKey };
    });

    try {
        for (const plan of plans) {
            await declareProvenance({
                tenantId: ctx.tenantId,
                storageUri: `s3://${UPLOADS_BUCKET}/${plan.destinationKey}`,
                producedBy,
                ...(declaredIntent ? { intent: declaredIntent } : {}),
            });
        }
    } catch (error) {
        if (error instanceof ProvenanceDeclarationError) {
            logger.error('Provenance declaration refused; nothing copied', {
                jobId,
                status: error.status,
                error: error.message,
            });
            return errorResponse(
                502,
                'PROVENANCE_DECLARATION_FAILED',
                'The asset service did not accept the provenance for this save; nothing was saved',
            );
        }
        throw error;
    }

    const saved: Record<string, unknown>[] = [];
    for (const { index, output, destinationKey } of plans) {
        await s3.send(
            new CopyObjectCommand({
                Bucket: UPLOADS_BUCKET,
                Key: destinationKey,
                CopySource: `${output.s3Bucket}/${encodeURIComponent(String(output.s3Key))}`,
                TaggingDirective: 'REPLACE',
                Tagging: tagging,
                ...(typeof output.contentType === 'string'
                    ? {
                          ContentType: output.contentType,
                          MetadataDirective: 'REPLACE' as const,
                      }
                    : {}),
            }),
        );
        saved.push({
            index,
            bucket: UPLOADS_BUCKET,
            key: destinationKey,
            // The storage root the asset service addresses this object by (with `key`).
            rootId: managedIntakeRootId(ctx.tenantId, UPLOADS_BUCKET),
            ...(typeof output.contentType === 'string' ? { contentType: output.contentType } : {}),
            ...(typeof output.sizeBytes === 'number' ? { sizeBytes: output.sizeBytes } : {}),
        });
    }
    logger.info('Saved generated media to intake', {
        jobId,
        intent,
        owner,
        objectCount: saved.length,
        sourceAssetIds: request.sourceAssetIds,
    });

    return jsonResponse(
        {
            jobId,
            intent,
            owner,
            saved,
            // Deliberately explicit. The asset does not exist yet: the connector
            // worker registers it from the object that just landed, and the linking
            // a derivative or version needs can only happen once it does.
            registration: 'pending',
            message:
                'Media copied to intake. The asset is registered asynchronously by the connector; poll for it.',
        },
        202,
    );
};

/**
 * The job's request payload as the caller sent it.
 *
 * A large request is offloaded to the payload store and the job row keeps only a
 * reference; reading `requestPayload` alone would then record no prompt at all.
 * An unreadable offload degrades to "no prompt recorded" rather than failing the
 * save — the media is still the caller's to keep.
 */
async function savedRequestPayload(job: {
    requestPayload?: Record<string, unknown> | null;
    requestRef?: unknown;
}): Promise<Record<string, unknown>> {
    const inline = job.requestPayload ?? {};
    if (Object.keys(inline).length > 0 || !job.requestRef) return inline;
    try {
        return await loadPayload(job.requestRef as Parameters<typeof loadPayload>[0]);
    } catch (error) {
        logger.warn('Offloaded request payload unreadable; saving without the prompt', {
            error: (error as Error).message,
        });
        return {};
    }
}

/** Agent invocation ids as the Agents service mints them; anything else is ignored. */
/**
 * The agent run a gateway call was bound to.
 *
 * The custom authorizer admitted the call on the gateway path only after binding
 * it to an open run of the user, and named the run's agent from the run row; it
 * puts those facts in its context. No header is read, so a person calling the API
 * cannot attach a run. A run with no agent (an external MCP client) names none.
 */
function gatewayAgentRun(ctx: {
    userId?: string;
    rawClaims?: Record<string, unknown>;
}): AgentRunFacts | undefined {
    const claims = ctx.rawClaims ?? {};
    const text = (key: string): string => {
        const value = claims[key];
        return typeof value === 'string' ? value.trim() : '';
    };
    if (claims.principalType !== 'service' || !text('actingService')) return undefined;
    const invocationId = text('runId');
    const agentId = text('agentId');
    if (!invocationId || !agentId) return undefined;
    const version = text('agentVersion');
    const sessionId = text('agentSessionId');
    return {
        verified: true,
        invocationId,
        agent: { kind: 'agent', id: agentId, nameAtWrite: '', ...(version ? { version } : {}) },
        kind: text('runKind'),
        principalId: ctx.userId ?? '',
        ...(sessionId ? { sessionId } : {}),
    };
}
