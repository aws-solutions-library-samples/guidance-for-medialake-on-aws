/**
 * Streaming a body of unknown length into S3 with bounded memory, hashing it on
 * the way through.
 *
 * Why this exists: the artifact path the media generators use (`fetchFalArtifact`
 * then `storeMediaArtifact`) holds the whole object in one Buffer. That is fine
 * for an image and fatal for what AudioShake returns — a WAV stem of a long asset
 * is hundreds of megabytes to gigabytes, per stem, and a worker that buffers a few
 * of them runs out of memory after the provider has already been paid. This module
 * never holds more than one part, whatever the object's size.
 *
 * The sha256 and size are computed WHILE streaming, because the separation manifest
 * records both and `stem-register` reads them. Hashing afterwards would mean reading
 * every byte back out of S3.
 *
 * Hand-rolled multipart on `@aws-sdk/client-s3`, not `@aws-sdk/lib-storage`: one
 * sequential part at a time is all a single copy needs, and lib-storage would be a
 * new dependency that has to track this lockfile's client-s3 exactly (both options were considered). The checksum contract is lib-storage's, so the two cannot
 * disagree: the upload is created with `ChecksumAlgorithm: CRC32`, every part is
 * sent with a CRC32, and completion names every part's CRC32. The SDK computes a
 * part CRC32 by default anyway — but S3 only validates and stores part checksums
 * when the upload was CREATED with the algorithm, and once it was, a completion
 * that omits one is refused.
 *
 * S3's own failures are not wrapped: they reach the caller as the SDK raised them
 * (`$retryable`, `$metadata.httpStatusCode` intact), after the upload is aborted.
 *
 */

import {
    AbortMultipartUploadCommand,
    CompleteMultipartUploadCommand,
    CreateMultipartUploadCommand,
    PutObjectCommand,
    S3Client,
    UploadPartCommand,
    type CompletedPart,
} from '@aws-sdk/client-s3';
import { Logger } from '@aws-lambda-powertools/logger';
import { createHash } from 'node:crypto';

const logger = new Logger({ serviceName: 'models-s3-stream-upload' });

/**
 * Default part size.
 *
 * Big enough that a 2 GB stem (AudioShake's input cap, and so roughly its output
 * size) is ~128 requests rather than thousands; small enough that the one buffered
 * part is a rounding error in a worker's memory.
 */
export const DEFAULT_STREAM_PART_SIZE_BYTES = 16 * 1024 * 1024;

/**
 * S3's minimum size for every part except the last.
 *
 * Enforced here because S3 does not refuse a small part when it is uploaded — it
 * refuses the whole upload at `CompleteMultipartUpload` (`EntityTooSmall`), after
 * every byte has been sent.
 */
export const S3_MIN_PART_SIZE_BYTES = 5 * 1024 * 1024;

/** S3's ceiling on parts per multipart upload. */
export const S3_MAX_PARTS = 10_000;

/** Where a streamed object landed, and what it was. */
export interface StreamUploadResult {
    bucket: string;
    key: string;
    /** `s3://bucket/key`. */
    uri: string;
    sizeBytes: number;
    /** Lowercase hex sha256 of exactly the bytes written. */
    sha256: string;
    contentType: string | null;
}

/** Why a streamed transfer stopped. */
export type StreamTransferErrorCode =
    | 'ARTIFACT_TOO_LARGE'
    | 'ARTIFACT_HOST_NOT_ALLOWED'
    | 'ARTIFACT_FETCH_FAILED'
    | 'ARTIFACT_FETCH_REJECTED';

/**
 * A streamed transfer failed for a reason the caller acts on.
 *
 * Shared by this module and `s3-stream-copy.ts`, so a caller classifies one class.
 * `retryable` separates "a later attempt can get past this" (a 5xx, a 429, a
 * dropped connection, a timeout) from "this will fail identically" (too large, a
 * refused host, any other 4xx). `statusCode` is the status this service answers
 * with — 503 for retryable, 422 otherwise, as the provider clients do — while
 * `upstreamStatus` is what the remote link itself answered, when it answered.
 *
 * `expired` is a hint, not a classification: a presigned link answers 403 once it
 * has expired, and the fix is to re-read the source for a fresh link rather than
 * to fail the job. The error stays non-retryable because the SAME link will fail
 * the same way.
 */
export class StreamTransferError extends Error {
    readonly code: StreamTransferErrorCode;
    readonly retryable: boolean;
    readonly statusCode: number;
    readonly upstreamStatus: number | null;
    readonly expired: boolean;

    constructor(
        message: string,
        options: {
            code: StreamTransferErrorCode;
            retryable: boolean;
            statusCode?: number;
            upstreamStatus?: number | null;
            expired?: boolean;
        },
    ) {
        super(message);
        this.name = 'StreamTransferError';
        this.code = options.code;
        this.retryable = options.retryable;
        this.statusCode = options.statusCode ?? (options.retryable ? 503 : 422);
        this.upstreamStatus = options.upstreamStatus ?? null;
        this.expired = options.expired ?? false;
    }
}

// ─── Injectable seams for tests ───────────────────────────────────────

let s3Client: S3Client | null = null;

/**
 * Built on first use, so importing this module constructs nothing and a test's
 * injected client is the only one that ever exists.
 */
function client(): S3Client {
    // `||` so an empty-string AWS_REGION (as CI sets) falls back too, matching
    // asset-resolver.ts.
    s3Client ??= new S3Client({ region: process.env.AWS_REGION || 'us-east-1' });
    return s3Client;
}

/** Visible for testing — inject a fake S3 client. */
export function _setStreamUploadS3Client(c: S3Client): void {
    s3Client = c;
}

/** Reset to a real client, built on next use. */
export function _resetStreamUploadS3Client(): void {
    s3Client = null;
}

let minPartSizeBytes = S3_MIN_PART_SIZE_BYTES;

/** Visible for testing — lower the part-size floor, so a multipart split needs bytes rather than mebibytes. */
export function _setStreamUploadMinPartSize(bytes: number): void {
    minPartSizeBytes = bytes;
}

/** Restore S3's real 5 MiB floor. */
export function _resetStreamUploadMinPartSize(): void {
    minPartSizeBytes = S3_MIN_PART_SIZE_BYTES;
}

// ─── Multipart ────────────────────────────────────────────────────────

type SendOptions = { abortSignal: AbortSignal } | undefined;

/**
 * The part size actually used: the caller's (or the default), never under S3's
 * floor, and raised when `maxBytes` would otherwise need more than 10,000 parts —
 * so any object the cap admits can be written.
 */
function partSizeFor(requested: number | undefined, maxBytes: number | undefined): number {
    const asked =
        requested !== undefined && Number.isFinite(requested) ? Math.floor(requested) : DEFAULT_STREAM_PART_SIZE_BYTES;
    const fitsCap = maxBytes === undefined ? 0 : Math.ceil(maxBytes / S3_MAX_PARTS);
    return Math.max(asked, minPartSizeBytes, fitsCap, 1);
}

function errorName(error: unknown): string {
    return error instanceof Error ? error.name : typeof error;
}

/** One multipart upload, created lazily by its first part. */
class MultipartUpload {
    private uploadId: string | null = null;
    private readonly parts: CompletedPart[] = [];
    private readonly s3: S3Client;
    private readonly bucket: string;
    private readonly key: string;
    private readonly contentType: string | null;
    private readonly partSize: number;
    private readonly sendOptions: SendOptions;

    constructor(args: {
        s3: S3Client;
        bucket: string;
        key: string;
        contentType: string | null;
        partSize: number;
        sendOptions: SendOptions;
    }) {
        this.s3 = args.s3;
        this.bucket = args.bucket;
        this.key = args.key;
        this.contentType = args.contentType;
        this.partSize = args.partSize;
        this.sendOptions = args.sendOptions;
    }

    get started(): boolean {
        return this.uploadId !== null;
    }

    get partCount(): number {
        return this.parts.length;
    }

    async uploadPart(body: Buffer): Promise<void> {
        const partNumber = this.parts.length + 1;
        if (partNumber > S3_MAX_PARTS) {
            throw new StreamTransferError(
                `The object needs more than ${S3_MAX_PARTS} parts of ${this.partSize} bytes; ` +
                    'pass maxBytes so the part size is chosen to fit',
                { code: 'ARTIFACT_TOO_LARGE', retryable: false },
            );
        }
        const uploadId = this.uploadId ?? (await this.create());
        const answer = await this.s3.send(
            new UploadPartCommand({
                Bucket: this.bucket,
                Key: this.key,
                UploadId: uploadId,
                PartNumber: partNumber,
                Body: body,
                ContentLength: body.length,
                ChecksumAlgorithm: 'CRC32',
            }),
            this.sendOptions,
        );
        if (!answer.ETag) throw new Error(`S3 returned no ETag for part ${partNumber}`);
        this.parts.push({
            PartNumber: partNumber,
            ETag: answer.ETag,
            ...(answer.ChecksumCRC32 ? { ChecksumCRC32: answer.ChecksumCRC32 } : {}),
        });
    }

    async complete(): Promise<void> {
        if (this.uploadId === null) throw new Error('There is no multipart upload to complete');
        await this.s3.send(
            new CompleteMultipartUploadCommand({
                Bucket: this.bucket,
                Key: this.key,
                UploadId: this.uploadId,
                MultipartUpload: { Parts: this.parts },
            }),
            this.sendOptions,
        );
    }

    /**
     * Best-effort abort. Never throws, so it cannot mask the failure that caused it.
     *
     * Sent WITHOUT the caller's abort signal: when a timeout is what failed the
     * transfer, that signal has already fired, and the abort must still go out —
     * uploaded parts are billed as storage until something removes them.
     */
    async abort(cause: unknown): Promise<void> {
        if (this.uploadId === null) return;
        const context = { bucket: this.bucket, key: this.key, uploadId: this.uploadId, partsUploaded: this.parts.length };
        try {
            await this.s3.send(
                new AbortMultipartUploadCommand({ Bucket: this.bucket, Key: this.key, UploadId: this.uploadId }),
            );
            logger.info('Aborted the multipart upload after a failure', { ...context, cause: errorName(cause) });
        } catch (abortError) {
            logger.warn(
                'Could not abort the multipart upload; its parts are billed until an abort or a lifecycle rule removes them',
                { ...context, cause: errorName(cause), error: errorName(abortError) },
            );
        }
    }

    private async create(): Promise<string> {
        const created = await this.s3.send(
            new CreateMultipartUploadCommand({
                Bucket: this.bucket,
                Key: this.key,
                ChecksumAlgorithm: 'CRC32',
                ...(this.contentType ? { ContentType: this.contentType } : {}),
            }),
            this.sendOptions,
        );
        if (!created.UploadId) throw new Error('S3 returned no UploadId for the multipart upload');
        this.uploadId = created.UploadId;
        return created.UploadId;
    }
}

// ─── Upload ───────────────────────────────────────────────────────────

/**
 * Stream `body` into `s3://bucket/key`, computing its sha256 and size as it goes.
 *
 * A body that ends before the first part fills goes up as one `PutObject`;
 * anything longer becomes a multipart upload, one part buffered at a time. A full
 * part is only sent once a further byte exists, so a body of exactly one part is
 * still a single `PutObject` and the final part is never empty.
 *
 * On ANY failure — the body throwing, an S3 error, the cap — a started multipart
 * upload is aborted (best-effort, logged) and the original error is rethrown. The
 * body's iterator is closed when the upload stops early, which is what releases an
 * HTTP connection or a file handle behind it.
 *
 * @param args.maxBytes - refuse a body larger than this, as soon as it is exceeded
 * @param args.partSizeBytes - defaults to {@link DEFAULT_STREAM_PART_SIZE_BYTES};
 *   never below {@link S3_MIN_PART_SIZE_BYTES}
 * @param args.signal - aborts in-flight S3 requests (never the cleanup abort), so a
 *   caller's deadline covers the upload as well as whatever produces the body
 * @throws {StreamTransferError} `ARTIFACT_TOO_LARGE` when `maxBytes` is exceeded or
 *   the object would need more than {@link S3_MAX_PARTS} parts
 */
export async function uploadStreamToS3(args: {
    bucket: string;
    key: string;
    body: AsyncIterable<Uint8Array>;
    contentType?: string | null;
    maxBytes?: number;
    partSizeBytes?: number;
    signal?: AbortSignal;
}): Promise<StreamUploadResult> {
    const { bucket, key, maxBytes } = args;
    if (maxBytes !== undefined && !(Number.isFinite(maxBytes) && maxBytes >= 0)) {
        throw new RangeError('maxBytes must be a finite, non-negative number of bytes');
    }
    const contentType = args.contentType ?? null;
    const partSize = partSizeFor(args.partSizeBytes, maxBytes);
    const s3 = client();
    const sendOptions: SendOptions = args.signal ? { abortSignal: args.signal } : undefined;
    const upload = new MultipartUpload({ s3, bucket, key, contentType, partSize, sendOptions });

    const hash = createHash('sha256');
    let sizeBytes = 0;
    let part: Buffer | null = null;
    let filled = 0;

    try {
        for await (const chunk of args.body) {
            sizeBytes += chunk.byteLength;
            if (maxBytes !== undefined && sizeBytes > maxBytes) {
                throw new StreamTransferError(`The object is larger than the ${maxBytes}-byte limit`, {
                    code: 'ARTIFACT_TOO_LARGE',
                    retryable: false,
                });
            }
            hash.update(chunk);

            let offset = 0;
            while (offset < chunk.byteLength) {
                if (part !== null && filled === partSize) {
                    await upload.uploadPart(part);
                    // A fresh buffer per part rather than a reused one: the previous part
                    // is unreferenced once its request settles, so memory stays at one
                    // part, and nothing that kept a reference to a sent body (a retrying
                    // middleware, a test double) can see it overwritten.
                    part = null;
                    filled = 0;
                }
                part ??= Buffer.allocUnsafe(partSize);
                const take = Math.min(partSize - filled, chunk.byteLength - offset);
                part.set(chunk.subarray(offset, offset + take), filled);
                filled += take;
                offset += take;
            }
        }

        const tail = part === null ? Buffer.alloc(0) : part.subarray(0, filled);
        if (!upload.started) {
            await s3.send(
                new PutObjectCommand({
                    Bucket: bucket,
                    Key: key,
                    Body: tail,
                    ContentLength: tail.length,
                    ...(contentType ? { ContentType: contentType } : {}),
                }),
                sendOptions,
            );
        } else {
            await upload.uploadPart(tail);
            await upload.complete();
        }
    } catch (error) {
        await upload.abort(error);
        throw error;
    }

    const sha256 = hash.digest('hex');
    logger.info('Streamed object to S3', {
        bucket,
        key,
        sizeBytes,
        parts: upload.started ? upload.partCount : 1,
    });
    return { bucket, key, uri: `s3://${bucket}/${key}`, sizeBytes, sha256, contentType };
}
