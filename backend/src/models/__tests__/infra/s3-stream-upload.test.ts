/**
 * Streaming a body into S3: when it is one PutObject and when it is a multipart
 * upload, that the sha256 and size describe exactly the bytes written, and that a
 * started upload is aborted whenever anything fails.
 *
 * The S3 client is an in-memory fake injected through the module's seam. The
 * part-size floor is lowered through its own seam so a multipart split needs a few
 * bytes rather than 5 MiB a part; one test keeps the real floor to pin it.
 *
 */

import { createHash } from 'node:crypto';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import {
    AbortMultipartUploadCommand,
    CompleteMultipartUploadCommand,
    CreateMultipartUploadCommand,
    PutObjectCommand,
    UploadPartCommand,
    type S3Client,
} from '@aws-sdk/client-s3';

const { logged } = vi.hoisted(() => ({ logged: [] as { level: string; args: unknown[] }[] }));
vi.mock('@aws-lambda-powertools/logger', () => ({
    Logger: class {
        debug = (...args: unknown[]) => logged.push({ level: 'debug', args });
        info = (...args: unknown[]) => logged.push({ level: 'info', args });
        warn = (...args: unknown[]) => logged.push({ level: 'warn', args });
        error = (...args: unknown[]) => logged.push({ level: 'error', args });
    },
}));

import {
    DEFAULT_STREAM_PART_SIZE_BYTES,
    S3_MAX_PARTS,
    S3_MIN_PART_SIZE_BYTES,
    StreamTransferError,
    _resetStreamUploadMinPartSize,
    _resetStreamUploadS3Client,
    _setStreamUploadMinPartSize,
    _setStreamUploadS3Client,
    uploadStreamToS3,
} from '../../infra/s3-stream-upload.js';

// ── Fakes ─────────────────────────────────────────────────────────────

type CommandName = 'PutObject' | 'CreateMultipartUpload' | 'UploadPart' | 'CompleteMultipartUpload' | 'AbortMultipartUpload';

interface SentCommand {
    command: CommandName;
    // Loosely typed on purpose: assertions read whichever fields the command has.
    input: Record<string, any>;
    options: unknown;
}

function nameOf(command: unknown): CommandName {
    if (command instanceof PutObjectCommand) return 'PutObject';
    if (command instanceof CreateMultipartUploadCommand) return 'CreateMultipartUpload';
    if (command instanceof UploadPartCommand) return 'UploadPart';
    if (command instanceof CompleteMultipartUploadCommand) return 'CompleteMultipartUpload';
    if (command instanceof AbortMultipartUploadCommand) return 'AbortMultipartUpload';
    throw new Error('unexpected S3 command');
}

/**
 * An S3 client that records every command (with a COPY of any body, so a later
 * buffer reuse could not rewrite history) and answers like S3 would.
 */
function fakeS3(fail?: (command: CommandName, input: Record<string, unknown>) => Error | undefined) {
    const sent: SentCommand[] = [];
    const send = vi.fn(async (command: unknown, options?: unknown) => {
        const name = nameOf(command);
        const input = (command as { input: Record<string, unknown> }).input;
        const recorded: Record<string, unknown> = { ...input };
        if (input.Body instanceof Uint8Array) recorded.Body = Buffer.from(input.Body);
        sent.push({ command: name, input: recorded, options });
        const failure = fail?.(name, input);
        if (failure) throw failure;
        if (name === 'CreateMultipartUpload') return { UploadId: 'upload-1' };
        if (name === 'UploadPart') {
            return { ETag: `"etag-${input.PartNumber}"`, ChecksumCRC32: `crc-${input.PartNumber}` };
        }
        return {};
    });
    _setStreamUploadS3Client({ send } as unknown as S3Client);
    return {
        sent,
        names: () => sent.map((s) => s.command),
        of: (name: CommandName) => sent.filter((s) => s.command === name),
    };
}

/** Deterministic bytes, so a misplaced slice cannot pass by accident. */
function bytes(length: number, seed = 7): Buffer {
    const out = Buffer.alloc(length);
    for (let i = 0; i < length; i++) out[i] = (i * 31 + seed) % 251;
    return out;
}

function split(buffer: Buffer, sizes: number[]): Buffer[] {
    const chunks: Buffer[] = [];
    let offset = 0;
    for (const size of sizes) {
        chunks.push(buffer.subarray(offset, offset + size));
        offset += size;
    }
    if (offset !== buffer.length) throw new Error('sizes do not cover the buffer');
    return chunks;
}

const sha256 = (data: Uint8Array) => createHash('sha256').update(data).digest('hex');

/** An async body over `chunks` that records how far it was read and whether it was closed. */
function source(chunks: Uint8Array[], failWith?: Error) {
    const state = { pulled: 0, closed: false };
    async function* generate(): AsyncGenerator<Uint8Array> {
        try {
            for (const chunk of chunks) {
                state.pulled += 1;
                yield chunk;
            }
            if (failWith) throw failWith;
        } finally {
            state.closed = true;
        }
    }
    return { body: generate(), state };
}

const target = { bucket: 'out-bucket', key: 'tenants/t-1/jobs/j-1/stems/vocals.wav' };

beforeEach(() => {
    logged.length = 0;
});

afterEach(() => {
    _resetStreamUploadS3Client();
    _resetStreamUploadMinPartSize();
});

// ── Single PutObject ──────────────────────────────────────────────────

describe('a body that ends before the first part fills', () => {
    it('goes up as one PutObject, with the sha256 and size of exactly those bytes', async () => {
        const s3 = fakeS3();
        const data = bytes(1000);
        const result = await uploadStreamToS3({
            ...target,
            body: source(split(data, [1, 499, 500])).body,
            contentType: 'audio/wav',
        });

        expect(s3.names()).toEqual(['PutObject']);
        const put = s3.of('PutObject')[0].input;
        expect(put).toMatchObject({ Bucket: target.bucket, Key: target.key, ContentType: 'audio/wav', ContentLength: 1000 });
        expect(Buffer.compare(put.Body, data)).toBe(0);
        expect(result).toEqual({
            bucket: target.bucket,
            key: target.key,
            uri: `s3://${target.bucket}/${target.key}`,
            sizeBytes: 1000,
            sha256: sha256(data),
            contentType: 'audio/wav',
        });
    });

    it('writes an empty body as a zero-byte object with the empty sha256', async () => {
        const s3 = fakeS3();
        const result = await uploadStreamToS3({ ...target, body: source([]).body });
        expect(s3.names()).toEqual(['PutObject']);
        expect(s3.of('PutObject')[0].input.Body).toHaveLength(0);
        expect(s3.of('PutObject')[0].input.ContentType).toBeUndefined();
        expect(result).toMatchObject({ sizeBytes: 0, sha256: sha256(Buffer.alloc(0)), contentType: null });
    });

    it('is still one PutObject when the body is exactly one part long', async () => {
        _setStreamUploadMinPartSize(1);
        const s3 = fakeS3();
        const data = bytes(8);
        await uploadStreamToS3({ ...target, body: source(split(data, [5, 3])).body, partSizeBytes: 8 });
        expect(s3.names()).toEqual(['PutObject']);
        expect(Buffer.compare(s3.of('PutObject')[0].input.Body, data)).toBe(0);
    });
});

// ── Multipart ─────────────────────────────────────────────────────────

describe('a body longer than one part', () => {
    it('is split into parts of exactly partSizeBytes, whatever the chunking, the last part shorter', async () => {
        _setStreamUploadMinPartSize(1);
        const s3 = fakeS3();
        const data = bytes(30);
        const result = await uploadStreamToS3({
            ...target,
            body: source(split(data, [3, 10, 1, 7, 9])).body,
            contentType: 'audio/wav',
            partSizeBytes: 8,
        });

        expect(s3.names()).toEqual([
            'CreateMultipartUpload',
            'UploadPart',
            'UploadPart',
            'UploadPart',
            'UploadPart',
            'CompleteMultipartUpload',
        ]);
        expect(s3.of('CreateMultipartUpload')[0].input).toEqual({
            Bucket: target.bucket,
            Key: target.key,
            ContentType: 'audio/wav',
            ChecksumAlgorithm: 'CRC32',
        });

        const parts = s3.of('UploadPart').map((s) => s.input);
        expect(parts.map((p) => p.Body.length)).toEqual([8, 8, 8, 6]);
        expect(parts.map((p) => p.PartNumber)).toEqual([1, 2, 3, 4]);
        for (const part of parts) {
            expect(part).toMatchObject({ UploadId: 'upload-1', ChecksumAlgorithm: 'CRC32', ContentLength: part.Body.length });
        }
        expect(Buffer.compare(Buffer.concat(parts.map((p) => p.Body)), data)).toBe(0);

        // Every part's CRC32 is named at completion: the upload was created with the
        // algorithm, and S3 refuses a completion that omits one.
        expect(s3.of('CompleteMultipartUpload')[0].input).toEqual({
            Bucket: target.bucket,
            Key: target.key,
            UploadId: 'upload-1',
            MultipartUpload: {
                Parts: [1, 2, 3, 4].map((n) => ({ PartNumber: n, ETag: `"etag-${n}"`, ChecksumCRC32: `crc-${n}` })),
            },
        });
        expect(result).toMatchObject({ sizeBytes: 30, sha256: sha256(data), contentType: 'audio/wav' });
    });

    it('starts the multipart upload once a byte beyond the first part exists', async () => {
        _setStreamUploadMinPartSize(1);
        const s3 = fakeS3();
        await uploadStreamToS3({ ...target, body: source([bytes(9)]).body, partSizeBytes: 8 });
        expect(s3.of('UploadPart').map((s) => s.input.Body.length)).toEqual([8, 1]);
    });

    it("never cuts a non-final part below S3's 5 MiB minimum", async () => {
        expect(S3_MIN_PART_SIZE_BYTES).toBe(5 * 1024 * 1024);
        expect(DEFAULT_STREAM_PART_SIZE_BYTES).toBe(16 * 1024 * 1024);
        const s3 = fakeS3();
        const MiB = 1024 * 1024;
        const data = bytes(5 * MiB + 3);
        const result = await uploadStreamToS3({
            ...target,
            body: source(split(data, [MiB, MiB, MiB, MiB, MiB, 3])).body,
            partSizeBytes: 1024,
        });
        expect(s3.of('UploadPart').map((s) => s.input.Body.length)).toEqual([5 * MiB, 3]);
        expect(result.sha256).toBe(sha256(data));
    });

    it('raises the part size when maxBytes would otherwise need more than 10,000 parts', async () => {
        _setStreamUploadMinPartSize(1);
        const s3 = fakeS3();
        // ceil(100,000 / 10,000) = 10-byte parts, not the 2 that were asked for.
        await uploadStreamToS3({ ...target, body: source([bytes(25)]).body, partSizeBytes: 2, maxBytes: 100_000 });
        expect(s3.of('UploadPart').map((s) => s.input.Body.length)).toEqual([10, 10, 5]);
    });

    it('refuses, and aborts, an object that would need more than 10,000 parts', async () => {
        _setStreamUploadMinPartSize(1);
        const s3 = fakeS3();
        const error = await uploadStreamToS3({ ...target, body: source([bytes(S3_MAX_PARTS + 1)]).body, partSizeBytes: 1 }).catch(
            (e: unknown) => e,
        );
        expect(error).toBeInstanceOf(StreamTransferError);
        expect(error).toMatchObject({ code: 'ARTIFACT_TOO_LARGE', retryable: false, statusCode: 422 });
        expect(s3.of('UploadPart')).toHaveLength(S3_MAX_PARTS);
        expect(s3.names()).toContain('AbortMultipartUpload');
        expect(s3.names()).not.toContain('CompleteMultipartUpload');
    });
});

// ── Failure ───────────────────────────────────────────────────────────

describe('a failure', () => {
    beforeEach(() => _setStreamUploadMinPartSize(1));

    it('mid-stream aborts the multipart upload and rethrows the original error', async () => {
        const s3 = fakeS3();
        const broken = new TypeError('terminated');
        const { body, state } = source([bytes(5), bytes(5)], broken);

        const error = await uploadStreamToS3({ ...target, body, partSizeBytes: 4 }).catch((e: unknown) => e);

        expect(error).toBe(broken);
        expect(s3.names()).toEqual([
            'CreateMultipartUpload',
            'UploadPart',
            'UploadPart',
            'AbortMultipartUpload',
        ]);
        expect(s3.of('AbortMultipartUpload')[0].input).toEqual({
            Bucket: target.bucket,
            Key: target.key,
            UploadId: 'upload-1',
        });
        expect(state.closed).toBe(true);
        expect(logged.some((l) => l.level === 'info' && String(l.args[0]).startsWith('Aborted'))).toBe(true);
    });

    it('from S3 on a part aborts the upload and rethrows the SDK error unchanged', async () => {
        const slowDown = Object.assign(new Error('Please reduce your request rate.'), { name: 'SlowDown' });
        const s3 = fakeS3((command, input) => (command === 'UploadPart' && input.PartNumber === 2 ? slowDown : undefined));
        const { body, state } = source([bytes(4), bytes(4), bytes(4), bytes(4)]);

        const error = await uploadStreamToS3({ ...target, body, partSizeBytes: 4 }).catch((e: unknown) => e);

        expect(error).toBe(slowDown);
        expect(s3.names()).toEqual(['CreateMultipartUpload', 'UploadPart', 'UploadPart', 'AbortMultipartUpload']);
        // The body was closed rather than left half-read behind a dead upload.
        expect(state.pulled).toBe(3);
        expect(state.closed).toBe(true);
    });

    it('at completion still aborts the upload', async () => {
        const failed = new Error('InternalError');
        const s3 = fakeS3((command) => (command === 'CompleteMultipartUpload' ? failed : undefined));
        const error = await uploadStreamToS3({ ...target, body: source([bytes(10)]).body, partSizeBytes: 4 }).catch(
            (e: unknown) => e,
        );
        expect(error).toBe(failed);
        expect(s3.names().slice(-2)).toEqual(['CompleteMultipartUpload', 'AbortMultipartUpload']);
    });

    it('over maxBytes aborts and stops reading as soon as the cap is passed', async () => {
        const s3 = fakeS3();
        const { body, state } = source([bytes(4), bytes(4), bytes(4), bytes(4)]);

        const error = await uploadStreamToS3({ ...target, body, partSizeBytes: 4, maxBytes: 10 }).catch((e: unknown) => e);

        expect(error).toBeInstanceOf(StreamTransferError);
        expect(error).toMatchObject({ code: 'ARTIFACT_TOO_LARGE', retryable: false, statusCode: 422 });
        expect((error as Error).message).toContain('10-byte limit');
        expect(state.pulled).toBe(3);
        expect(state.closed).toBe(true);
        expect(s3.names()).toEqual(['CreateMultipartUpload', 'UploadPart', 'AbortMultipartUpload']);
    });

    it('over maxBytes before a part fills writes nothing at all', async () => {
        _resetStreamUploadMinPartSize();
        const s3 = fakeS3();
        const error = await uploadStreamToS3({ ...target, body: source([bytes(6)]).body, maxBytes: 5 }).catch(
            (e: unknown) => e,
        );
        expect(error).toMatchObject({ code: 'ARTIFACT_TOO_LARGE', retryable: false });
        expect(s3.sent).toHaveLength(0);
    });

    it('keeps the original error when the abort itself fails, and logs the stranded upload', async () => {
        fakeS3((command) => (command === 'AbortMultipartUpload' ? new Error('AccessDenied') : undefined));
        const broken = new Error('source broke');
        const error = await uploadStreamToS3({
            ...target,
            body: source([bytes(9)], broken).body,
            partSizeBytes: 4,
        }).catch((e: unknown) => e);

        expect(error).toBe(broken);
        const warning = logged.find((l) => l.level === 'warn');
        expect(String(warning?.args[0])).toMatch(/Could not abort/);
        expect(warning?.args[1]).toMatchObject({ uploadId: 'upload-1', key: target.key });
    });

    it("sends the caller's signal with every S3 request except the cleanup abort", async () => {
        const s3 = fakeS3((command) => (command === 'CompleteMultipartUpload' ? new Error('boom') : undefined));
        const signal = new AbortController().signal;
        await uploadStreamToS3({ ...target, body: source([bytes(10)]).body, partSizeBytes: 4, signal }).catch(
            () => undefined,
        );

        for (const sent of s3.sent.filter((s) => s.command !== 'AbortMultipartUpload')) {
            expect(sent.options).toEqual({ abortSignal: signal });
        }
        // The abort must go out even when the signal is what failed the transfer.
        expect(s3.of('AbortMultipartUpload')[0].options).toBeUndefined();
    });

    it('rejects a maxBytes that is not a non-negative number before touching S3', async () => {
        const s3 = fakeS3();
        await expect(uploadStreamToS3({ ...target, body: source([]).body, maxBytes: -1 })).rejects.toThrow(RangeError);
        expect(s3.sent).toHaveLength(0);
    });
});
