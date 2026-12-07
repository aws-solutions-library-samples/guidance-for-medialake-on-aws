/**
 * Reading and cropping the PCM WAV analysis master by byte arithmetic.
 *
 * Why this exists: AudioShake separates whatever file it is given — there is no
 * time-range parameter — and bills per minute of source audio, per target.
 * Separating only the music regions of a long asset therefore means handing it
 * only those regions, as files of their own. The analysis master the
 * `audio-normalize` node writes is uncompressed PCM (`pcm_s16le`, 44.1 kHz, 2 ch by
 * default), so a region is one contiguous, frame-aligned byte range of the data
 * chunk: a ranged GET streamed behind a new 44-byte header is the whole crop. No
 * ffmpeg, no decode, and memory bounded by one upload part however long the
 * region is.
 *
 * The same header read answers both pre-submit guards before any
 * credit is spent: the object's size (from HEAD) and its duration
 * (`dataSize / byteRate`).
 *
 * Only integer PCM is accepted (`WAV_NOT_PCM` otherwise): a compressed format has
 * no fixed frame to cut on, and a float file re-headed as PCM would play as noise.
 * S3 failures propagate as the SDK raised them — a missing object and a throttled
 * read call for different handling, and only the caller knows which it can retry.
 *
 */

import { GetObjectCommand, HeadObjectCommand, S3Client } from '@aws-sdk/client-s3';
import { Logger } from '@aws-lambda-powertools/logger';
import { uploadStreamToS3, type StreamUploadResult } from './s3-stream-upload.js';

const logger = new Logger({ serviceName: 'models-wav-pcm' });

/**
 * How much of the object is read to find `fmt ` and `data`.
 *
 * Every chunk before the audio has to fit: ffmpeg's `LIST`/`INFO`, a `fact`, a
 * `JUNK` reservation and a broadcast-WAV `bext` together are a few KiB, so 64 KiB
 * is generous without reading meaningfully into the audio.
 */
const HEADER_WINDOW_BYTES = 64 * 1024;

const WAVE_FORMAT_PCM = 0x0001;
const WAVE_FORMAT_EXTENSIBLE = 0xfffe;

/** KSDATAFORMAT_SUBTYPE_PCM, {00000001-0000-0010-8000-00AA00389B71}, in its on-disk byte order. */
const KSDATAFORMAT_SUBTYPE_PCM = Buffer.from('0100000000001000800000aa00389b71', 'hex');

/** A canonical header: RIFF/WAVE, a 16-byte `fmt `, and the `data` chunk header. */
const CANONICAL_HEADER_BYTES = 44;

/** The RIFF size field is 32 bits. */
const MAX_RIFF_SIZE = 0xffffffff;

/** Names for the non-PCM formats a caller is likely to meet, so a refusal says what it saw. */
const FORMAT_NAMES: Readonly<Record<number, string>> = {
    0x0002: 'Microsoft ADPCM',
    0x0003: 'IEEE float',
    0x0006: 'A-law',
    0x0007: 'mu-law',
    0x0011: 'IMA ADPCM',
    0x0055: 'MPEG Layer III',
};

/** What the header of a PCM WAV object says, plus the object's size. */
export interface PcmWavInfo {
    /** The header's format tag: 1 (PCM) or 0xFFFE (WAVE_FORMAT_EXTENSIBLE with the PCM sub-format). */
    audioFormat: number;
    channels: number;
    sampleRate: number;
    bitsPerSample: number;
    /** Bytes per frame (one sample for every channel). */
    blockAlign: number;
    byteRate: number;
    /** Where the audio starts in the object. */
    dataOffset: number;
    /** Bytes of audio — the rest of the object when the writer left the size unset. */
    dataSize: number;
    durationSeconds: number;
    objectSize: number;
}

/**
 * The object is not a PCM WAV this module can read or cut.
 *
 * Never retryable: the same bytes fail the same way. `WAV_NOT_PCM` is a valid WAV
 * in another encoding; `WAV_UNREADABLE` is anything structurally wrong, including
 * a crop region that holds no audio.
 */
export class WavFormatError extends Error {
    readonly code: 'WAV_UNREADABLE' | 'WAV_NOT_PCM';
    readonly retryable = false;
    readonly statusCode = 422;

    constructor(code: 'WAV_UNREADABLE' | 'WAV_NOT_PCM', message: string) {
        super(message);
        this.name = 'WavFormatError';
        this.code = code;
    }
}

const unreadable = (message: string) => new WavFormatError('WAV_UNREADABLE', message);
const notPcm = (message: string) => new WavFormatError('WAV_NOT_PCM', message);

// ─── Injectable seams for tests ───────────────────────────────────────

let s3Client: S3Client | null = null;

/** Built on first use, so importing this module constructs nothing. */
function client(): S3Client {
    // `||` so an empty-string AWS_REGION (as CI sets) falls back too, matching
    // asset-resolver.ts.
    s3Client ??= new S3Client({ region: process.env.AWS_REGION || 'us-east-1' });
    return s3Client;
}

/**
 * Visible for testing — inject a fake S3 client for the reads. The crop's write
 * goes through `uploadStreamToS3`, whose own seam is `_setStreamUploadS3Client`.
 */
export function _setWavS3Client(c: S3Client): void {
    s3Client = c;
}

/** Reset to a real client, built on next use. */
export function _resetWavS3Client(): void {
    s3Client = null;
}

// ─── S3 plumbing ──────────────────────────────────────────────────────

function parseS3Uri(uri: string): { bucket: string; key: string } {
    const match = /^s3:\/\/([^/]+)\/(.+)$/.exec(uri);
    if (!match) throw unreadable('The WAV source is not an s3://bucket/key URI');
    return { bucket: match[1], key: match[2] };
}

/** A GetObject body as chunks. In Node the SDK hands back an async-iterable stream. */
function chunksOf(body: unknown): AsyncIterable<Uint8Array> {
    if (body && typeof (body as AsyncIterable<Uint8Array>)[Symbol.asyncIterator] === 'function') {
        return body as AsyncIterable<Uint8Array>;
    }
    throw unreadable('S3 returned no readable body for the WAV read');
}

async function readBytes(body: unknown, limit: number): Promise<Buffer> {
    const chunks: Uint8Array[] = [];
    let total = 0;
    for await (const chunk of chunksOf(body)) {
        const take = Math.min(chunk.byteLength, limit - total);
        chunks.push(chunk.subarray(0, take));
        total += take;
        if (total >= limit) break;
    }
    return Buffer.concat(chunks, total);
}

// ─── Header parsing ───────────────────────────────────────────────────

type FmtChunk = Pick<PcmWavInfo, 'audioFormat' | 'channels' | 'sampleRate' | 'bitsPerSample' | 'blockAlign' | 'byteRate'>;

function describeFormat(tag: number): string {
    const hex = `0x${tag.toString(16).padStart(4, '0')}`;
    return FORMAT_NAMES[tag] ? `${hex} (${FORMAT_NAMES[tag]})` : hex;
}

/**
 * A sub-format GUID as text. The standard KSDATAFORMAT_SUBTYPE_* GUIDs share
 * PCM's tail and carry the plain format tag in their first two bytes, so those
 * are named by tag (`0x0003 (IEEE float)`); anything else is printed in full.
 */
function describeSubFormat(guid: Buffer): string {
    if (guid.subarray(2).equals(KSDATAFORMAT_SUBTYPE_PCM.subarray(2))) return describeFormat(guid.readUInt16LE(0));
    const hex = (value: number, digits: number) => value.toString(16).padStart(digits, '0');
    return (
        `{${hex(guid.readUInt32LE(0), 8)}-${hex(guid.readUInt16LE(4), 4)}-${hex(guid.readUInt16LE(6), 4)}-` +
        `${guid.subarray(8, 10).toString('hex')}-${guid.subarray(10, 16).toString('hex')}}`
    );
}

function parseFmt(chunk: Buffer): FmtChunk {
    if (chunk.length < 16) throw unreadable('The WAV fmt chunk is shorter than 16 bytes');
    const audioFormat = chunk.readUInt16LE(0);
    if (audioFormat === WAVE_FORMAT_EXTENSIBLE) {
        if (chunk.length < 40) throw unreadable('The WAVE_FORMAT_EXTENSIBLE fmt chunk is shorter than 40 bytes');
        const subFormat = chunk.subarray(24, 40);
        if (!subFormat.equals(KSDATAFORMAT_SUBTYPE_PCM)) {
            throw notPcm(`The WAV is WAVE_FORMAT_EXTENSIBLE with sub-format ${describeSubFormat(subFormat)}, not PCM`);
        }
    } else if (audioFormat !== WAVE_FORMAT_PCM) {
        throw notPcm(`The WAV audio format is ${describeFormat(audioFormat)}, not PCM`);
    }

    const channels = chunk.readUInt16LE(2);
    const sampleRate = chunk.readUInt32LE(4);
    const byteRate = chunk.readUInt32LE(8);
    const blockAlign = chunk.readUInt16LE(12);
    const bitsPerSample = chunk.readUInt16LE(14);
    if (channels === 0 || sampleRate === 0 || bitsPerSample === 0) {
        throw unreadable('The WAV fmt chunk declares no channels, no sample rate or no sample size');
    }
    // The crop's arithmetic is built on these two, so a header that contradicts
    // itself is refused rather than cut at a guess.
    if (blockAlign !== channels * Math.ceil(bitsPerSample / 8) || byteRate !== sampleRate * blockAlign) {
        throw unreadable(
            `The WAV fmt chunk is inconsistent: blockAlign ${blockAlign} and byteRate ${byteRate} do not match ` +
                `${channels} channel(s) of ${bitsPerSample}-bit samples at ${sampleRate} Hz`,
        );
    }
    return { audioFormat, channels, sampleRate, bitsPerSample, blockAlign, byteRate };
}

/**
 * Walk the RIFF chunks in `view` (the start of an object of `objectSize` bytes)
 * up to the `data` chunk.
 *
 * Chunks other than `fmt ` and `data` — `LIST`, `JUNK`, `fact`, `bext`, … — are
 * skipped, including the pad byte RIFF adds after an odd-sized chunk and does not
 * count in its size. The walk stops at `data`, because the audio follows it and
 * its declared size may be unset.
 */
function parseHeader(view: Buffer, objectSize: number): PcmWavInfo {
    if (view.length < 12) throw unreadable('The object is too short to be a WAV file');
    const riff = view.toString('latin1', 0, 4);
    if (riff === 'RF64') throw unreadable('RF64 (64-bit) WAV files are not supported');
    if (riff !== 'RIFF' || view.toString('latin1', 8, 12) !== 'WAVE') {
        throw unreadable('The object is not a RIFF/WAVE file');
    }

    let fmt: FmtChunk | null = null;
    let offset = 12;
    while (offset + 8 <= view.length) {
        const id = view.toString('latin1', offset, offset + 4);
        const size = view.readUInt32LE(offset + 4);
        const body = offset + 8;
        if (id === 'data') {
            if (fmt === null) throw unreadable('The WAV data chunk comes before its fmt chunk');
            return infoFrom(fmt, body, size, objectSize);
        }
        if (id === 'fmt ') {
            if (body + size > view.length) throw unreadable('The WAV fmt chunk is truncated');
            fmt = parseFmt(view.subarray(body, body + size));
        }
        offset = body + size + (size % 2);
    }

    const missing = fmt === null ? 'fmt' : 'data';
    throw unreadable(
        view.length >= objectSize
            ? `The WAV file has no ${missing} chunk`
            : `The WAV ${missing} chunk does not start within the first ${HEADER_WINDOW_BYTES / 1024} KiB`,
    );
}

function infoFrom(fmt: FmtChunk, dataOffset: number, sizeField: number, objectSize: number): PcmWavInfo {
    const available = Math.max(0, objectSize - dataOffset);
    // A writer streaming to a pipe cannot seek back to fill the size in, and leaves
    // it 0 or 0xFFFFFFFF; a size running past the object is just as wrong. In all
    // three the audio runs to the end of the object.
    const unset = sizeField === 0 || sizeField === 0xffffffff || sizeField > available;
    const dataSize = unset ? available : sizeField;
    return { ...fmt, dataOffset, dataSize, durationSeconds: dataSize / fmt.byteRate, objectSize };
}

/**
 * Read a PCM WAV's header from S3: a HEAD for the size, then a ranged GET of the
 * first 64 KiB. Never reads the audio.
 *
 * @throws {WavFormatError} `WAV_NOT_PCM` for a WAV in any other encoding, and
 *   `WAV_UNREADABLE` for anything that is not a well-formed WAV
 */
export async function readPcmWavInfo(s3Uri: string): Promise<PcmWavInfo> {
    const source = parseS3Uri(s3Uri);
    const s3 = client();
    const head = await s3.send(new HeadObjectCommand({ Bucket: source.bucket, Key: source.key }));
    const objectSize = head.ContentLength;
    if (typeof objectSize !== 'number' || !(objectSize > 0)) throw unreadable('The WAV object is empty');

    const windowBytes = Math.min(objectSize, HEADER_WINDOW_BYTES);
    const read = await s3.send(
        new GetObjectCommand({ Bucket: source.bucket, Key: source.key, Range: `bytes=0-${windowBytes - 1}` }),
    );
    return parseHeader(await readBytes(read.Body, windowBytes), objectSize);
}

// ─── Cropping ─────────────────────────────────────────────────────────

/** A canonical 44-byte PCM header for `dataLength` bytes of audio (plus `pad`). */
function canonicalHeader(info: PcmWavInfo, dataLength: number, pad: number): Buffer {
    const header = Buffer.alloc(CANONICAL_HEADER_BYTES);
    header.write('RIFF', 0, 'latin1');
    header.writeUInt32LE(CANONICAL_HEADER_BYTES - 8 + dataLength + pad, 4);
    header.write('WAVE', 8, 'latin1');
    header.write('fmt ', 12, 'latin1');
    header.writeUInt32LE(16, 16);
    header.writeUInt16LE(WAVE_FORMAT_PCM, 20);
    header.writeUInt16LE(info.channels, 22);
    header.writeUInt32LE(info.sampleRate, 24);
    header.writeUInt32LE(info.sampleRate * info.blockAlign, 28);
    header.writeUInt16LE(info.blockAlign, 32);
    header.writeUInt16LE(info.bitsPerSample, 34);
    header.write('data', 36, 'latin1');
    header.writeUInt32LE(dataLength, 40);
    return header;
}

/**
 * The new file: header, exactly `dataLength` bytes of the source, then the RIFF
 * pad byte when the length is odd.
 *
 * A source that ends early fails the stream before its end, so `uploadStreamToS3`
 * never writes a file whose header promises audio it does not contain.
 */
async function* framedWav(
    header: Buffer,
    data: AsyncIterable<Uint8Array>,
    dataLength: number,
    pad: number,
): AsyncGenerator<Uint8Array> {
    yield header;
    let remaining = dataLength;
    for await (const chunk of data) {
        if (chunk.byteLength >= remaining) {
            if (remaining > 0) yield chunk.subarray(0, remaining);
            remaining = 0;
            break;
        }
        remaining -= chunk.byteLength;
        yield chunk;
    }
    if (remaining > 0) {
        throw unreadable(`The WAV source ended ${remaining} bytes short of the region; it may have changed while being read`);
    }
    if (pad > 0) yield Buffer.alloc(pad);
}

/**
 * Cut `[startMs, endMs)` out of a PCM WAV into a new canonical PCM WAV object.
 *
 * The region is clamped to the audio, and both ends are aligned to whole frames
 * (the frame containing each instant), so the ranged GET starts and ends on a
 * sample boundary for every channel. Only that range is read. The new header is a
 * canonical 44-byte PCM one (format 1, same channels, rate and sample size) — an
 * EXTENSIBLE source's channel mask is not carried over, which only matters for
 * layouts beyond the default order.
 *
 * `startMs` / `endMs` in the result are the cut's actual boundaries, rounded to
 * the millisecond: exact frame times are fractional at 44.1 kHz, and the region
 * consumers (`separation-collect`) carry only integer offsets. The rounding never
 * moves a boundary by more than half a millisecond; `durationSeconds` is exact.
 *
 * @throws {WavFormatError} `WAV_UNREADABLE` when `endMs <= startMs`, when the region
 *   holds no audio after clamping, or when the source ends before the region does
 */
export async function cropPcmWavRegion(args: {
    sourceUri: string;
    info: PcmWavInfo;
    startMs: number;
    endMs: number;
    bucket: string;
    key: string;
}): Promise<StreamUploadResult & { durationSeconds: number; startMs: number; endMs: number }> {
    const { info, startMs, endMs } = args;
    if (!Number.isFinite(startMs) || !Number.isFinite(endMs)) {
        throw unreadable('A WAV region needs a finite startMs and endMs');
    }
    if (endMs <= startMs) {
        throw unreadable(`A WAV region must end after it starts (startMs ${startMs}, endMs ${endMs})`);
    }
    if (!(info.blockAlign > 0 && info.sampleRate > 0)) {
        throw unreadable('The WAV info has no frame size or sample rate to crop by');
    }

    const totalFrames = Math.floor(info.dataSize / info.blockAlign);
    const frameAt = (ms: number) =>
        Math.min(totalFrames, Math.max(0, Math.floor((ms * info.sampleRate) / 1000)));
    const startFrame = frameAt(startMs);
    const endFrame = frameAt(endMs);
    if (endFrame <= startFrame) {
        throw unreadable(
            `The WAV region ${startMs}-${endMs} ms holds no audio; the audio is ` +
                `${info.durationSeconds.toFixed(3)} s long`,
        );
    }

    const frames = endFrame - startFrame;
    const dataLength = frames * info.blockAlign;
    const pad = dataLength % 2;
    if (CANONICAL_HEADER_BYTES - 8 + dataLength + pad > MAX_RIFF_SIZE) {
        throw unreadable('The WAV region is too large for a RIFF file (over 4 GiB)');
    }
    // Built before the read, so nothing can fail between opening the source stream
    // and handing it to the upload that consumes (and closes) it.
    const header = canonicalHeader(info, dataLength, pad);
    const source = parseS3Uri(args.sourceUri);
    const first = info.dataOffset + startFrame * info.blockAlign;

    const read = await client().send(
        new GetObjectCommand({
            Bucket: source.bucket,
            Key: source.key,
            Range: `bytes=${first}-${first + dataLength - 1}`,
        }),
    );
    const uploaded = await uploadStreamToS3({
        bucket: args.bucket,
        key: args.key,
        body: framedWav(header, chunksOf(read.Body), dataLength, pad),
        contentType: 'audio/wav',
    });

    const msAt = (frame: number) => Math.round((frame * 1000) / info.sampleRate);
    const result = {
        ...uploaded,
        durationSeconds: frames / info.sampleRate,
        startMs: msAt(startFrame),
        endMs: msAt(endFrame),
    };
    logger.info('Cropped a PCM WAV region', {
        source: args.sourceUri,
        destination: uploaded.uri,
        startMs: result.startMs,
        endMs: result.endMs,
        dataBytes: dataLength,
    });
    return result;
}
