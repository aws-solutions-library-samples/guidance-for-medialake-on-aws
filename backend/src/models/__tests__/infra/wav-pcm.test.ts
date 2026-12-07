/**
 * Reading and cropping a PCM WAV by byte arithmetic, against synthetic files built
 * here: the chunk walk (chunks before and after the audio, odd-size pad bytes, an
 * unset data size, WAVE_FORMAT_EXTENSIBLE), the refusals, and the exact byte range
 * a crop reads and the file it writes.
 *
 * S3 is an in-memory fake injected through both seams — the reads go through
 * `_setWavS3Client`, the crop's write through `_setStreamUploadS3Client` — and it
 * answers a ranged GET the way S3 does, so the `Range` asserted is the one sent.
 *
 */

import { createHash } from 'node:crypto';
import { Readable } from 'node:stream';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { GetObjectCommand, HeadObjectCommand, PutObjectCommand, type S3Client } from '@aws-sdk/client-s3';

vi.mock('@aws-lambda-powertools/logger', () => ({
    Logger: class {
        debug = vi.fn();
        info = vi.fn();
        warn = vi.fn();
        error = vi.fn();
    },
}));

import { _resetStreamUploadS3Client, _setStreamUploadS3Client } from '../../infra/s3-stream-upload.js';
import {
    WavFormatError,
    _resetWavS3Client,
    _setWavS3Client,
    cropPcmWavRegion,
    readPcmWavInfo,
    type PcmWavInfo,
} from '../../infra/wav-pcm.js';

// ── Synthetic WAV files ───────────────────────────────────────────────

const PCM_GUID = Buffer.from('0100000000001000800000aa00389b71', 'hex');
const FLOAT_GUID = Buffer.from('0300000000001000800000aa00389b71', 'hex');

/** One RIFF chunk, with the pad byte RIFF adds after an odd-sized body. */
function chunk(id: string, body: Buffer): Buffer {
    const header = Buffer.alloc(8);
    header.write(id, 0, 'latin1');
    header.writeUInt32LE(body.length, 4);
    return Buffer.concat([header, body, Buffer.alloc(body.length % 2)]);
}

interface WavSpec {
    format?: number;
    channels?: number;
    sampleRate?: number;
    bits?: number;
    /** Overrides, to build a header that contradicts itself. */
    blockAlign?: number;
    byteRate?: number;
    /** WAVE_FORMAT_EXTENSIBLE only. */
    subFormat?: Buffer;
    /** Chunks between `WAVE` and `fmt `. */
    beforeFmt?: Buffer[];
    /** Chunks between `fmt ` and `data`. */
    before?: Buffer[];
    /** The `data` size field, when it should not be the true length. */
    dataSizeField?: number;
    data: Buffer;
    /** Chunks after the audio. */
    after?: Buffer[];
}

function fmtBody(spec: WavSpec): Buffer {
    const channels = spec.channels ?? 2;
    const sampleRate = spec.sampleRate ?? 44_100;
    const bits = spec.bits ?? 16;
    const blockAlign = spec.blockAlign ?? channels * Math.ceil(bits / 8);
    const byteRate = spec.byteRate ?? sampleRate * blockAlign;
    const format = spec.format ?? 1;
    const body = Buffer.alloc(format === 0xfffe ? 40 : 16);
    body.writeUInt16LE(format, 0);
    body.writeUInt16LE(channels, 2);
    body.writeUInt32LE(sampleRate, 4);
    body.writeUInt32LE(byteRate, 8);
    body.writeUInt16LE(blockAlign, 12);
    body.writeUInt16LE(bits, 14);
    if (format === 0xfffe) {
        body.writeUInt16LE(22, 16); // cbSize
        body.writeUInt16LE(bits, 18); // wValidBitsPerSample
        body.writeUInt32LE(0x3, 20); // dwChannelMask: front left + right
        (spec.subFormat ?? PCM_GUID).copy(body, 24);
    }
    return body;
}

/** A WAV file, and where its audio starts. */
function buildWav(spec: WavSpec): { file: Buffer; dataOffset: number } {
    const beforeData = Buffer.concat([...(spec.beforeFmt ?? []), chunk('fmt ', fmtBody(spec)), ...(spec.before ?? [])]);
    const dataHeader = Buffer.alloc(8);
    dataHeader.write('data', 0, 'latin1');
    dataHeader.writeUInt32LE(spec.dataSizeField ?? spec.data.length, 4);
    const riffBody = Buffer.concat([
        Buffer.from('WAVE', 'latin1'),
        beforeData,
        dataHeader,
        spec.data,
        ...(spec.after ?? []),
    ]);
    const riffHeader = Buffer.alloc(8);
    riffHeader.write('RIFF', 0, 'latin1');
    riffHeader.writeUInt32LE(riffBody.length, 4);
    return { file: Buffer.concat([riffHeader, riffBody]), dataOffset: 12 + beforeData.length + 8 };
}

/** Deterministic audio bytes, so a misplaced slice cannot pass by accident. */
function bytes(length: number, seed = 5): Buffer {
    const out = Buffer.alloc(length);
    for (let i = 0; i < length; i++) out[i] = (i * 31 + seed) % 251;
    return out;
}

const sha256 = (data: Uint8Array) => createHash('sha256').update(data).digest('hex');

/** The fields of a canonical 44-byte header, read back. */
function readCanonicalHeader(file: Buffer) {
    return {
        riff: file.toString('latin1', 0, 4),
        riffSize: file.readUInt32LE(4),
        wave: file.toString('latin1', 8, 12),
        fmt: file.toString('latin1', 12, 16),
        fmtSize: file.readUInt32LE(16),
        audioFormat: file.readUInt16LE(20),
        channels: file.readUInt16LE(22),
        sampleRate: file.readUInt32LE(24),
        byteRate: file.readUInt32LE(28),
        blockAlign: file.readUInt16LE(32),
        bitsPerSample: file.readUInt16LE(34),
        data: file.toString('latin1', 36, 40),
        dataSize: file.readUInt32LE(40),
    };
}

// ── Fake S3 ───────────────────────────────────────────────────────────

const SOURCE_BUCKET = 'derived-bucket';
const SOURCE_KEY = 'tenant/t-1/assets/a-1/representations/r-1/normalized.wav';
const SOURCE_URI = `s3://${SOURCE_BUCKET}/${SOURCE_KEY}`;

/** Split into fixed-size pieces, as a socket would deliver them. */
function pieces(buffer: Buffer, size: number): Buffer[] {
    const out: Buffer[] = [];
    for (let offset = 0; offset < buffer.length; offset += size) out.push(buffer.subarray(offset, offset + size));
    return out;
}

/**
 * Objects by `bucket/key`. A ranged GET answers like S3: the bytes in the range,
 * cut off at the end of the object. `shortBy` makes a ranged body end early, as an
 * object replaced mid-read would.
 */
function fakeS3(objects: Record<string, Buffer>) {
    // Loosely typed on purpose: assertions read whichever fields the command has.
    const sent: { command: string; input: Record<string, any> }[] = [];
    const state = { shortBy: 0 };
    const send = vi.fn(async (command: unknown) => {
        const input = (command as { input: Record<string, any> }).input;
        const object = objects[`${input.Bucket}/${input.Key}`];
        if (command instanceof HeadObjectCommand) {
            sent.push({ command: 'HeadObject', input });
            if (!object) throw Object.assign(new Error('NotFound'), { name: 'NotFound' });
            return { ContentLength: object.length };
        }
        if (command instanceof GetObjectCommand) {
            sent.push({ command: 'GetObject', input });
            const range = /^bytes=(\d+)-(\d+)$/.exec(String(input.Range));
            if (!object || !range) throw new Error('unexpected GetObject');
            const end = Math.min(object.length, Number(range[2]) + 1) - state.shortBy;
            return { Body: Readable.from(pieces(object.subarray(Number(range[1]), end), 4093)) };
        }
        if (command instanceof PutObjectCommand) {
            const body = Buffer.from(input.Body as Uint8Array);
            sent.push({ command: 'PutObject', input: { ...input, Body: body } });
            objects[`${input.Bucket}/${input.Key}`] = body;
            return {};
        }
        throw new Error('unexpected S3 command');
    });
    const client = { send } as unknown as S3Client;
    _setWavS3Client(client);
    _setStreamUploadS3Client(client);
    return { sent, state, of: (name: string) => sent.filter((s) => s.command === name) };
}

/** Put `file` at the source URI and read its header. */
async function infoFor(file: Buffer): Promise<{ info: PcmWavInfo; s3: ReturnType<typeof fakeS3> }> {
    const s3 = fakeS3({ [`${SOURCE_BUCKET}/${SOURCE_KEY}`]: file });
    return { info: await readPcmWavInfo(SOURCE_URI), s3 };
}

async function wavError(promise: Promise<unknown>): Promise<WavFormatError> {
    const error = await promise.catch((e: unknown) => e);
    expect(error).toBeInstanceOf(WavFormatError);
    expect(error).toMatchObject({ name: 'WavFormatError', retryable: false, statusCode: 422 });
    return error as WavFormatError;
}

afterEach(() => {
    _resetWavS3Client();
    _resetStreamUploadS3Client();
});

// ── readPcmWavInfo ────────────────────────────────────────────────────

describe('readPcmWavInfo', () => {
    it('reads a canonical PCM header with one HEAD and one ranged GET of the first 64 KiB', async () => {
        const { file } = buildWav({ data: bytes(176_400) }); // 1 s of 44.1 kHz stereo 16-bit
        const { info, s3 } = await infoFor(file);

        expect(info).toEqual({
            audioFormat: 1,
            channels: 2,
            sampleRate: 44_100,
            bitsPerSample: 16,
            blockAlign: 4,
            byteRate: 176_400,
            dataOffset: 44,
            dataSize: 176_400,
            durationSeconds: 1,
            objectSize: 176_444,
        });
        expect(s3.sent.map((s) => s.command)).toEqual(['HeadObject', 'GetObject']);
        expect(s3.of('GetObject')[0].input).toEqual({ Bucket: SOURCE_BUCKET, Key: SOURCE_KEY, Range: 'bytes=0-65535' });
    });

    it('skips JUNK, LIST and fact chunks, counting the pad byte after an odd-sized chunk', async () => {
        const data = bytes(4000);
        const { file, dataOffset } = buildWav({
            beforeFmt: [chunk('JUNK', Buffer.alloc(5))],
            before: [
                // ffmpeg's encoder tag: a 13-byte NUL-terminated ISFT makes the LIST body 25 bytes, so it is padded.
                chunk('LIST', Buffer.from('INFOISFT\x0d\x00\x00\x00Lavf61.7.100\x00', 'latin1')),
                chunk('JUNK', Buffer.alloc(3)),
                chunk('fact', Buffer.from([0xe8, 0x03, 0x00, 0x00])),
            ],
            data,
        });
        // RIFF+WAVE 12, JUNK 8+5+1, fmt 8+16, LIST 8+25+1, JUNK 8+3+1, fact 8+4, data header 8.
        expect(dataOffset).toBe(12 + 14 + 24 + 34 + 12 + 12 + 8);

        const { info, s3 } = await infoFor(file);

        expect(info).toMatchObject({ dataOffset, dataSize: data.length, objectSize: file.length });
        // An object under 64 KiB is read whole, and no further.
        expect(s3.of('GetObject')[0].input.Range).toBe(`bytes=0-${file.length - 1}`);
    });

    it.each([
        ['0', 0],
        ['0xFFFFFFFF', 0xffffffff],
        ['larger than the object', 1_000_000],
    ])('uses the rest of the object when the data size field is %s', async (_case, dataSizeField) => {
        const data = bytes(8_000);
        const { file, dataOffset } = buildWav({ data, dataSizeField, sampleRate: 8_000, channels: 1 });
        const { info } = await infoFor(file);
        expect(info.dataSize).toBe(file.length - dataOffset);
        expect(info.dataSize).toBe(8_000);
        expect(info.durationSeconds).toBe(0.5);
    });

    it('keeps a valid data size when chunks follow the audio', async () => {
        const data = bytes(8_000);
        const { file } = buildWav({ data, after: [chunk('LIST', Buffer.alloc(20, 0x41))] });
        const { info } = await infoFor(file);
        expect(info.dataSize).toBe(8_000);
        expect(info.objectSize).toBe(file.length);
    });

    it('accepts WAVE_FORMAT_EXTENSIBLE whose sub-format is PCM', async () => {
        const { file } = buildWav({ format: 0xfffe, channels: 2, bits: 24, data: bytes(6 * 1000) });
        const { info } = await infoFor(file);
        expect(info).toMatchObject({
            audioFormat: 0xfffe,
            channels: 2,
            bitsPerSample: 24,
            blockAlign: 6,
            byteRate: 264_600,
            dataOffset: 12 + 8 + 40 + 8,
            dataSize: 6000,
        });
    });

    it.each([
        ['IEEE float', { format: 3, bits: 32 }, /0x0003 \(IEEE float\)/],
        ['MP3 in a WAV container', { format: 0x55, bits: 0, blockAlign: 1, byteRate: 16_000 }, /0x0055 \(MPEG Layer III\)/],
        ['A-law', { format: 6, bits: 8, channels: 1 }, /0x0006 \(A-law\)/],
        ['EXTENSIBLE carrying float', { format: 0xfffe, bits: 32, subFormat: FLOAT_GUID }, /EXTENSIBLE with sub-format 0x0003/],
    ])('refuses %s as WAV_NOT_PCM', async (_case, spec, message) => {
        const { file } = buildWav({ ...spec, data: bytes(4000) });
        fakeS3({ [`${SOURCE_BUCKET}/${SOURCE_KEY}`]: file });
        const error = await wavError(readPcmWavInfo(SOURCE_URI));
        expect(error.code).toBe('WAV_NOT_PCM');
        expect(error.message).toMatch(message);
    });

    const valid = buildWav({ data: bytes(4000) }).file;
    const riffWith = (body: Buffer) => {
        const header = Buffer.alloc(8);
        header.write('RIFF', 0, 'latin1');
        header.writeUInt32LE(body.length, 4);
        return Buffer.concat([header, body]);
    };
    const fmt16 = chunk('fmt ', fmtBody({ data: Buffer.alloc(0) }));

    it.each([
        ['an MP3', Buffer.concat([Buffer.from('ID3\x04', 'latin1'), bytes(5000)]), /not a RIFF\/WAVE/],
        ['a RIFF file that is not WAVE', riffWith(Buffer.concat([Buffer.from('AVI ', 'latin1'), bytes(100)])), /not a RIFF\/WAVE/],
        ['an RF64 file', Buffer.concat([Buffer.from('RF64', 'latin1'), valid.subarray(4)]), /RF64/],
        ['a file too short to be a WAV', Buffer.from('RIFF', 'latin1'), /too short/],
        ['a truncated fmt chunk', valid.subarray(0, 30), /fmt chunk is truncated/],
        ['data before fmt', riffWith(Buffer.concat([Buffer.from('WAVE', 'latin1'), chunk('data', bytes(8)), fmt16])), /before its fmt/],
        ['no data chunk', riffWith(Buffer.concat([Buffer.from('WAVE', 'latin1'), fmt16])), /has no data chunk/],
        ['no fmt chunk', riffWith(Buffer.concat([Buffer.from('WAVE', 'latin1'), chunk('LIST', bytes(10))])), /has no fmt chunk/],
        [
            'audio that starts past the first 64 KiB',
            buildWav({ before: [chunk('JUNK', Buffer.alloc(70_000))], data: bytes(4000) }).file,
            /data chunk does not start within the first 64 KiB/,
        ],
        ['a fmt chunk that contradicts itself', buildWav({ blockAlign: 3, data: bytes(4000) }).file, /inconsistent/],
    ])('refuses %s as WAV_UNREADABLE', async (_case, file, message) => {
        fakeS3({ [`${SOURCE_BUCKET}/${SOURCE_KEY}`]: file });
        const error = await wavError(readPcmWavInfo(SOURCE_URI));
        expect(error.code).toBe('WAV_UNREADABLE');
        expect(error.message).toMatch(message);
    });

    it('refuses an empty object without reading it', async () => {
        const s3 = fakeS3({ [`${SOURCE_BUCKET}/${SOURCE_KEY}`]: Buffer.alloc(0) });
        const error = await wavError(readPcmWavInfo(SOURCE_URI));
        expect(error.code).toBe('WAV_UNREADABLE');
        expect(error.message).toMatch(/empty/);
        expect(s3.sent.map((s) => s.command)).toEqual(['HeadObject']);
    });

    it('refuses a source that is not an s3:// URI without calling S3', async () => {
        const s3 = fakeS3({});
        const error = await wavError(readPcmWavInfo('https://example.test/normalized.wav'));
        expect(error.code).toBe('WAV_UNREADABLE');
        expect(s3.sent).toHaveLength(0);
    });

    it('lets an S3 failure through unchanged, for the caller to classify', async () => {
        fakeS3({});
        const error = await readPcmWavInfo(SOURCE_URI).catch((e: unknown) => e);
        expect(error).not.toBeInstanceOf(WavFormatError);
        expect(error).toMatchObject({ name: 'NotFound' });
    });
});

// ── cropPcmWavRegion ──────────────────────────────────────────────────

describe('cropPcmWavRegion', () => {
    const DESTINATION = { bucket: 'out-bucket', key: 'tenants/t-1/jobs/j-1/regions/0.wav' };

    it('reads exactly the frame-aligned byte range and writes a canonical PCM header in front of it', async () => {
        // 3 s of the analysis-master format, with a LIST chunk so the audio does not
        // start at byte 44.
        const data = bytes(3 * 176_400);
        const { file, dataOffset } = buildWav({ before: [chunk('LIST', bytes(27))], data });
        expect(dataOffset).toBe(80);
        const { info, s3 } = await infoFor(file);

        const result = await cropPcmWavRegion({ sourceUri: SOURCE_URI, info, startMs: 1001, endMs: 2002, ...DESTINATION });

        // 1001 ms × 44.1 = frame 44144.1 → 44144; 2002 ms × 44.1 = 88288.2 → 88288.
        // 44144 frames × 4 bytes = 176576, from byte 80 + 176576 = 176656.
        const reads = s3.of('GetObject');
        expect(reads).toHaveLength(2);
        expect(reads[1].input).toEqual({ Bucket: SOURCE_BUCKET, Key: SOURCE_KEY, Range: 'bytes=176656-353231' });

        const puts = s3.of('PutObject');
        expect(puts).toHaveLength(1);
        expect(puts[0].input).toMatchObject({ Bucket: DESTINATION.bucket, Key: DESTINATION.key, ContentType: 'audio/wav' });
        const out: Buffer = puts[0].input.Body;
        expect(out.length).toBe(44 + 176_576);
        expect(readCanonicalHeader(out)).toEqual({
            riff: 'RIFF',
            riffSize: 36 + 176_576,
            wave: 'WAVE',
            fmt: 'fmt ',
            fmtSize: 16,
            audioFormat: 1,
            channels: 2,
            sampleRate: 44_100,
            byteRate: 176_400,
            blockAlign: 4,
            bitsPerSample: 16,
            data: 'data',
            dataSize: 176_576,
        });
        expect(Buffer.compare(out.subarray(44), data.subarray(176_576, 353_152))).toBe(0);

        expect(result).toEqual({
            bucket: DESTINATION.bucket,
            key: DESTINATION.key,
            uri: `s3://${DESTINATION.bucket}/${DESTINATION.key}`,
            sizeBytes: 44 + 176_576,
            sha256: sha256(out),
            contentType: 'audio/wav',
            durationSeconds: 44_144 / 44_100,
            startMs: 1001,
            endMs: 2002,
        });

        // The output is itself a readable PCM WAV whose audio starts at byte 44.
        const reread = await readPcmWavInfo(`s3://${DESTINATION.bucket}/${DESTINATION.key}`);
        expect(reread).toMatchObject({ audioFormat: 1, dataOffset: 44, dataSize: 176_576, blockAlign: 4 });
    });

    it('aligns both ends to whole frames for an odd frame size, and pads an odd data length', async () => {
        // 24-bit mono at 11,025 Hz: 3-byte frames, 11.025 frames per millisecond.
        const data = bytes(33_075);
        const { file } = buildWav({ channels: 1, bits: 24, sampleRate: 11_025, data });
        const { info, s3 } = await infoFor(file);
        expect(info.blockAlign).toBe(3);

        const result = await cropPcmWavRegion({ sourceUri: SOURCE_URI, info, startMs: 3, endMs: 10, ...DESTINATION });

        // 3 ms → frame 33.075 → 33 (byte 99); 10 ms → frame 110.25 → 110. 77 frames = 231 bytes.
        expect(s3.of('GetObject')[1].input.Range).toBe(`bytes=${44 + 99}-${44 + 99 + 231 - 1}`);
        expect(99 % 3).toBe(0);
        expect(231 % 3).toBe(0);

        const out: Buffer = s3.of('PutObject')[0].input.Body;
        // 231 is odd, so RIFF's pad byte follows the audio and is counted in the RIFF size only.
        expect(out.length).toBe(44 + 231 + 1);
        expect(readCanonicalHeader(out)).toMatchObject({
            riffSize: 36 + 231 + 1,
            channels: 1,
            sampleRate: 11_025,
            byteRate: 33_075,
            blockAlign: 3,
            bitsPerSample: 24,
            dataSize: 231,
        });
        expect(Buffer.compare(out.subarray(44, 44 + 231), data.subarray(99, 330))).toBe(0);
        expect(out[out.length - 1]).toBe(0);
        expect(result).toMatchObject({ sizeBytes: 276, durationSeconds: 77 / 11_025, startMs: 3, endMs: 10 });
    });

    it('clamps the region to the audio and drops a trailing partial frame', async () => {
        // A streamed writer's file: data size unset, and three stray bytes after the
        // last whole 4-byte frame.
        const data = bytes(4 * 1000 + 3);
        const { file } = buildWav({ sampleRate: 8_000, data, dataSizeField: 0 });
        const { info, s3 } = await infoFor(file);
        expect(info.dataSize).toBe(4003);

        const result = await cropPcmWavRegion({ sourceUri: SOURCE_URI, info, startMs: -500, endMs: 600_000, ...DESTINATION });

        expect(s3.of('GetObject')[1].input.Range).toBe(`bytes=44-${44 + 4000 - 1}`);
        expect(readCanonicalHeader(s3.of('PutObject')[0].input.Body).dataSize).toBe(4000);
        expect(result).toMatchObject({ startMs: 0, endMs: 125, durationSeconds: 0.125, sizeBytes: 4044 });
    });

    it.each([
        ['ends before it starts', 2000, 1000, /must end after it starts/],
        ['ends where it starts', 1000, 1000, /must end after it starts/],
        ['starts after the audio ends', 5000, 6000, /holds no audio/],
        ['is shorter than one frame', 0, 0.01, /holds no audio/],
        ['is not a number', Number.NaN, 1000, /finite/],
    ])('refuses a region that %s, reading and writing nothing', async (_case, startMs, endMs, message) => {
        const { file } = buildWav({ data: bytes(176_400) });
        const { info, s3 } = await infoFor(file);
        const before = s3.sent.length;

        const error = await wavError(cropPcmWavRegion({ sourceUri: SOURCE_URI, info, startMs, endMs, ...DESTINATION }));

        expect(error.code).toBe('WAV_UNREADABLE');
        expect(error.message).toMatch(message);
        expect(s3.sent.length).toBe(before);
    });

    it('fails, writing nothing, when the source ends before the region does', async () => {
        const { file } = buildWav({ data: bytes(176_400) });
        const { info, s3 } = await infoFor(file);
        s3.state.shortBy = 10;

        const error = await wavError(
            cropPcmWavRegion({ sourceUri: SOURCE_URI, info, startMs: 0, endMs: 500, ...DESTINATION }),
        );

        expect(error.code).toBe('WAV_UNREADABLE');
        expect(error.message).toMatch(/ended 10 bytes short/);
        expect(s3.of('PutObject')).toHaveLength(0);
    });
});
