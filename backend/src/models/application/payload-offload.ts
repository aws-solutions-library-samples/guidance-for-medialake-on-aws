/**
 * Offload an oversized execution payload to S3.
 *
 * An invocation records the FULL compiled prompt and the variable values, never a
 * truncation. EventBridge caps an event at 256 KB, so when the two together would
 * not fit beside the rest of the event, they go to the runtime-data bucket under
 * `prompts/{tenant}/` (encrypted with the core CMK, expiring with the execution
 * records) and `payloadRef` points at them on the event and on the invocation
 * record. The Prompts usage ingest stores the pointer; its execution read resolves
 * it. With no bucket configured the snapshot is dropped to the hash and the fact
 * is logged, because an event that cannot be published records nothing at all.
 */

import { Logger } from '@aws-lambda-powertools/logger';
import { PutObjectCommand, S3Client } from '@aws-sdk/client-s3';

const logger = new Logger({ serviceName: 'models-payload-offload' });

/** EventBridge's 256 KB, less the room the rest of the event needs. */
export const PAYLOAD_INLINE_BUDGET_BYTES = 200 * 1024;

let client: S3Client | null = null;
function s3(): S3Client {
    if (!client) client = new S3Client({});
    return client;
}

/** Test seam. */
export function _setS3Client(next: S3Client | null): void {
    client = next;
}

export interface OffloadableAttribution {
    promptId?: string;
    compiledPrompt?: unknown;
    promptVariables?: Record<string, unknown>;
    payloadRef?: string;
    payloadTruncated?: boolean;
}

export function payloadKey(tenantId: string, promptId: string, invocationId: string): string {
    return `prompts/${tenantId}/${promptId}/${invocationId}.json`;
}

/**
 * Return the attribution as it should be recorded: unchanged when it fits, with the
 * snapshot and variables replaced by `payloadRef` when they do not.
 */
export async function offloadIfOversized<T extends OffloadableAttribution>(
    attribution: T,
    args: { tenantId: string; invocationId: string; bucket?: string },
): Promise<T> {
    if (!attribution.compiledPrompt && !attribution.promptVariables) return attribution;
    const payload = JSON.stringify({
        compiledPrompt: attribution.compiledPrompt ?? null,
        variables: attribution.promptVariables ?? {},
    });
    if (Buffer.byteLength(payload, 'utf8') <= PAYLOAD_INLINE_BUDGET_BYTES) return attribution;

    const { compiledPrompt: _snapshot, promptVariables: _variables, ...rest } = attribution;
    const bucket = args.bucket ?? process.env.RUNTIME_DATA_BUCKET;
    if (!bucket) {
        logger.warn('Execution payload exceeds the inline budget and no payload bucket is configured; recording the hash only', {
            invocationId: args.invocationId,
            bytes: Buffer.byteLength(payload, 'utf8'),
        });
        return { ...rest, payloadTruncated: true } as T;
    }
    const key = payloadKey(args.tenantId, attribution.promptId ?? 'inline', args.invocationId);
    await s3().send(
        new PutObjectCommand({ Bucket: bucket, Key: key, Body: payload, ContentType: 'application/json' }),
    );
    return { ...rest, payloadRef: `s3://${bucket}/${key}` } as T;
}
