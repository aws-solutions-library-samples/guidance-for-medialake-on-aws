/**
 * The per-run generation cap: how many audio and video generation jobs one
 * pipeline run may start (tenant setting `pipelines.maxGenerationsPerRun`).
 *
 * Counted: `audio_generation` and `video_generation` jobs from the `pipeline-node`
 * service principal (the authorizer's signed identity), and any call that says
 * `X-Source-Service: pipeline-node` (counting more is safe). People and agents are
 * not counted. A run started by another run counts against the ROOT run
 * (`callerContext.rootExecutionId`), so a fan-out of child runs shares one budget.
 * `enqueueJob` takes the slot before it writes a NEW job and gives it
 * back on a replay by key or a failed enqueue, so only a queued new job counts.
 *
 * Store: one row per run in the invocations table,
 * `PK = TENANT#{tenantId}`, `SK = RUNGEN#{rootExecutionId or executionId}`, attribute `used`, `ttl`
 * 30 days ahead. One conditional `ADD`, so parallel calls (a Map of many items)
 * cannot pass the cap together.
 */

import { Logger } from '@aws-lambda-powertools/logger';
import { ConditionalCheckFailedException, DynamoDBClient } from '@aws-sdk/client-dynamodb';
import { DynamoDBDocumentClient, UpdateCommand } from '@aws-sdk/lib-dynamodb';
import type { InvocationType } from '../domain/events.js';

const logger = new Logger({ serviceName: 'models-run-generation-cap' });
const client = DynamoDBDocumentClient.from(new DynamoDBClient({}));

export const PIPELINE_NODE_SERVICE = 'pipeline-node';

/** The job types the cap counts, together, per run. */
export const COUNTED_INVOCATION_TYPES: ReadonlySet<InvocationType> = new Set<InvocationType>([
    'audio_generation',
    'video_generation',
]);

/** Kept long after any run ends; DynamoDB deletes the row after that. */
export const RUN_GENERATION_TTL_SECONDS = 30 * 24 * 60 * 60;

/** Who made the call, from the authorizer context (`principalType`, `principalId`). */
export interface CallerPrincipal {
    type: string;
    id: string;
    /** The pipeline of a signed pipeline-role caller (authorizer `callerPipelineId`); absent for others. */
    pipelineId?: string;
}

/** The run has started as many generation jobs as the tenant allows (429). */
export class RunGenerationLimitError extends Error {
    readonly code = 'RUN_GENERATION_LIMIT';
    readonly statusCode = 429;
    readonly details: { limit: number; used: number };

    constructor(
        readonly limit: number,
        readonly used: number,
    ) {
        super(
            `This pipeline run has started ${used} of its ${limit} allowed generation jobs ` +
                '(tenant setting pipelines.maxGenerationsPerRun).',
        );
        this.name = 'RunGenerationLimitError';
        this.details = { limit, used };
    }
}

/** A counted call named no run, so it cannot be counted (400). */
export class RunIdRequiredError extends Error {
    readonly code = 'RUN_ID_REQUIRED';
    readonly statusCode = 400;

    constructor() {
        super('A pipeline generation call must carry callerContext.executionId.');
        this.name = 'RunIdRequiredError';
    }
}

/** A pipeline node named a pipeline other than the one its signed role belongs to (403). */
export class PipelineMismatchError extends Error {
    readonly code = 'PIPELINE_MISMATCH';
    readonly statusCode = 403;

    constructor() {
        super('callerContext.pipelineId does not match the pipeline this caller is signed for.');
        this.name = 'PipelineMismatchError';
    }
}

/** The caller from the authorizer claims, or undefined when the context names none. */
export function principalFrom(rawClaims: Record<string, unknown> | undefined): CallerPrincipal | undefined {
    const type = rawClaims?.principalType;
    const id = rawClaims?.principalId;
    if (typeof type !== 'string' || !type || typeof id !== 'string' || !id) return undefined;
    const pipelineId = rawClaims?.callerPipelineId;
    return {
        type,
        id,
        ...(typeof pipelineId === 'string' && pipelineId ? { pipelineId } : {}),
    };
}

/** The signed caller is the pipeline-node service principal. */
export function isSignedPipelineNode(principal: CallerPrincipal | undefined): boolean {
    return principal?.type === 'service' && principal.id === PIPELINE_NODE_SERVICE;
}

/** Whether this submission is held to the per-run cap. */
export function isCountedCall(args: {
    invocationType: InvocationType;
    principal?: CallerPrincipal;
    sourceService?: string;
}): boolean {
    if (!COUNTED_INVOCATION_TYPES.has(args.invocationType)) return false;
    return isSignedPipelineNode(args.principal) || args.sourceService === PIPELINE_NODE_SERVICE;
}

function key(tenantId: string, executionId: string) {
    return { PK: `TENANT#${tenantId}`, SK: `RUNGEN#${executionId}` };
}

function tableName(): string {
    return process.env.MODELS_INVOCATIONS_TABLE_NAME ?? '';
}

/**
 * Take one slot for the run, atomically.
 *
 * @returns `used` after the take.
 * @throws RunGenerationLimitError when `used` is already at `limit`.
 */
export async function takeGenerationSlot(
    tenantId: string,
    executionId: string,
    limit: number,
): Promise<number> {
    try {
        const result = await client.send(
            new UpdateCommand({
                TableName: tableName(),
                Key: key(tenantId, executionId),
                UpdateExpression: 'ADD used :delta SET #ttl = :ttl, entityType = :entityType',
                ConditionExpression: 'attribute_not_exists(used) OR used < :limit',
                ExpressionAttributeNames: { '#ttl': 'ttl' },
                ExpressionAttributeValues: {
                    ':delta': 1,
                    ':limit': limit,
                    ':ttl': Math.floor(Date.now() / 1000) + RUN_GENERATION_TTL_SECONDS,
                    ':entityType': 'RunGenerationCount',
                },
                ReturnValues: 'UPDATED_NEW',
                ReturnValuesOnConditionCheckFailure: 'ALL_OLD',
            }),
        );
        const used = result.Attributes?.used;
        return typeof used === 'number' ? used : Number(used ?? 1);
    } catch (error) {
        if (
            error instanceof ConditionalCheckFailedException ||
            (error as Error)?.name === 'ConditionalCheckFailedException'
        ) {
            // The exception carries the old item in wire format (`{used: {N: "2"}}`).
            const raw = (error as { Item?: { used?: { N?: string } } }).Item?.used?.N;
            const used = raw === undefined ? limit : Number(raw);
            throw new RunGenerationLimitError(limit, used);
        }
        throw error;
    }
}

/**
 * Give one slot back (a replay by key, or a job that could not be queued).
 *
 * Never below zero. A failure here is swallowed: the slot stays spent, which is
 * the safe side (fewer generations, never more).
 */
export async function releaseGenerationSlot(tenantId: string, executionId: string): Promise<void> {
    try {
        await client.send(
            new UpdateCommand({
                TableName: tableName(),
                Key: key(tenantId, executionId),
                UpdateExpression: 'ADD used :delta',
                ConditionExpression: 'used > :zero',
                ExpressionAttributeValues: { ':delta': -1, ':zero': 0 },
            }),
        );
    } catch (error) {
        // A missing row or a count already at zero fails the condition: nothing to give back.
        if ((error as Error)?.name === 'ConditionalCheckFailedException') return;
        // See above: a slot that cannot be given back stays spent.
        logger.warn('Could not give a generation slot back', {
            tenantId,
            executionId,
            error: error instanceof Error ? error.message : String(error),
        });
    }
}
