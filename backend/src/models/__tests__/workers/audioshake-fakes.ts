/**
 * In-memory fakes for the AudioShake task module's seams, shared by the separation
 * suite (`audioshake-task.test.ts`) and the analysis suite (`audioshake-analysis.test.ts`):
 * the AudioShake API (`_setAudioShakeFetchFn`), its output CDN (`_setStreamCopyFetchFn`)
 * and one S3 behind the wav, upload and task seams. No network and no AWS.
 *
 * Not a test file (no `.test.` in the name), so vitest collects it only through the
 * suites that import it. Each suite keeps its own `vi.mock` calls: they are hoisted
 * per file and apply to everything that file imports, this module included.
 *
 */

import { createHash } from 'node:crypto';
import { Readable } from 'node:stream';
import { vi } from 'vitest';
import { GetObjectCommand, HeadObjectCommand, PutObjectCommand, type S3Client } from '@aws-sdk/client-s3';
import { _setAudioShakeFetchFn } from '../../infra/audioshake-client.js';
import { _setStreamCopyFetchFn } from '../../infra/s3-stream-copy.js';
import { _setStreamUploadS3Client } from '../../infra/s3-stream-upload.js';
import { _setWavS3Client } from '../../infra/wav-pcm.js';
import { _setAudioShakeTaskS3Client } from '../../workers/async-job-worker/audioshake-task.js';

// ── Bytes ─────────────────────────────────────────────────────────────

/** Deterministic bytes, so a misplaced slice cannot pass by accident. */
export function bytes(length: number, seed = 7): Buffer {
    const out = Buffer.alloc(length);
    for (let i = 0; i < length; i++) out[i] = (i * 31 + seed) % 251;
    return out;
}

export const sha256 = (data: Uint8Array) => createHash('sha256').update(data).digest('hex');

/**
 * A canonical PCM WAV: mono 16-bit at 1 kHz by default, so one frame is one
 * millisecond and two bytes — every crop offset in these tests is plain arithmetic.
 */
export function pcmWav(seconds: number, opts: { format?: number; dataSizeField?: number } = {}): Buffer {
    const sampleRate = 1000;
    const blockAlign = 2;
    const data = bytes(Math.round(seconds * sampleRate) * blockAlign, 9);
    const header = Buffer.alloc(44);
    header.write('RIFF', 0, 'latin1');
    header.writeUInt32LE(36 + data.length, 4);
    header.write('WAVE', 8, 'latin1');
    header.write('fmt ', 12, 'latin1');
    header.writeUInt32LE(16, 16);
    header.writeUInt16LE(opts.format ?? 1, 20);
    header.writeUInt16LE(1, 22);
    header.writeUInt32LE(sampleRate, 24);
    header.writeUInt32LE(sampleRate * blockAlign, 28);
    header.writeUInt16LE(blockAlign, 32);
    header.writeUInt16LE(16, 34);
    header.write('data', 36, 'latin1');
    header.writeUInt32LE(opts.dataSizeField ?? data.length, 40);
    return Buffer.concat([header, data]);
}

/** An input AudioShake accepts but that is not a WAV at all (an MP3's ID3 tag). */
export const NOT_A_WAV = Buffer.concat([Buffer.from('ID3\u0004\u0000', 'latin1'), bytes(4000)]);

// ── Fakes ─────────────────────────────────────────────────────────────

/** S3 in memory, behind all three seams. A missing key answers 403: there is no ListBucket. */
export class FakeS3 {
    readonly objects = new Map<string, { body: Buffer; contentType?: string }>();
    /** What HEAD reports instead of the stored length, to stand in for a huge object. */
    readonly sizeOverride = new Map<string, number>();
    readonly puts: string[] = [];

    readonly send = vi.fn(async (command: unknown) => {
        const input = (command as { input: Record<string, any> }).input;
        const id = `${input.Bucket}/${input.Key}`;
        if (command instanceof PutObjectCommand) {
            this.objects.set(id, { body: Buffer.from(input.Body as Uint8Array), contentType: input.ContentType });
            this.puts.push(id);
            return { ETag: '"etag"' };
        }
        const object = this.objects.get(id);
        if (command instanceof HeadObjectCommand) {
            if (!object) throw forbidden();
            return { ContentLength: this.sizeOverride.get(id) ?? object.body.length };
        }
        if (command instanceof GetObjectCommand) {
            if (!object) throw forbidden();
            const range = /^bytes=(\d+)-(\d+)$/.exec(String(input.Range ?? ''));
            const body = range ? object.body.subarray(Number(range[1]), Number(range[2]) + 1) : object.body;
            return { Body: Readable.from([body]) };
        }
        throw new Error(`unexpected S3 command ${(command as object).constructor.name}`);
    });

    install(): void {
        const client = this as unknown as S3Client;
        _setWavS3Client(client);
        _setStreamUploadS3Client(client);
        _setAudioShakeTaskS3Client(client);
    }

    text(id: string): string {
        const object = this.objects.get(id);
        if (!object) throw new Error(`no object ${id}`);
        return object.body.toString('utf8');
    }
}

export function forbidden(): Error {
    return Object.assign(new Error('Forbidden'), {
        name: 'AccessDenied',
        $fault: 'client',
        $metadata: { httpStatusCode: 403 },
    });
}

/** AudioShake's CDN: answers each output path with its bytes, whatever the query. */
export class FakeCdn {
    readonly files = new Map<string, Buffer>();
    readonly fetched: URL[] = [];
    answer: ((url: URL) => Response | undefined) | undefined;
    onFetch: ((url: URL) => void) | undefined;

    install(): void {
        const fn = vi.fn(async (input: unknown) => {
            const url = new URL(String(input));
            this.fetched.push(url);
            this.onFetch?.(url);
            const override = this.answer?.(url);
            if (override) return override;
            const body = this.files.get(url.pathname);
            if (!body) return new Response(null, { status: 404 });
            return new Response(new Uint8Array(body), {
                status: 200,
                headers: { 'content-length': String(body.length), 'content-type': 'audio/x-wav' },
            });
        });
        _setStreamCopyFetchFn(fn as unknown as typeof globalThis.fetch);
    }

    /** The output names fetched, in order, with the read (`v`) that minted each link. */
    names(): string[] {
        return this.fetched.map((url) => `${decodeURIComponent(url.pathname.split('/').pop() ?? '')}@v${url.searchParams.get('v')}`);
    }
}

export interface FakeOutput {
    name: string;
    format?: string;
    bytes?: Buffer;
}

export interface FakeTarget {
    model: string;
    status: 'processing' | 'completed' | 'error';
    outputs?: FakeOutput[];
    cost?: number;
    duration?: number;
    error?: { code: number; message: string };
}

export const json = (status: number, body: unknown, headers: Record<string, string> = {}) =>
    new Response(JSON.stringify(body), { status, headers: { 'content-type': 'application/json', ...headers } });

/**
 * The AudioShake API. Every `GET /tasks/{id}` mints FRESH links (`v` counts the
 * reads), the way AudioShake does, so a re-read is observable in the links fetched.
 */
export class FakeAudioShake {
    readonly tasks = new Map<string, { id: string; metadata?: string; cost?: number; targets: FakeTarget[] }>();
    readonly calls: { method: string; path: string; search: string; body?: any }[] = [];
    readonly reads = new Map<string, number>();
    listShape: 'array' | 'object' = 'array';
    onGet: ((taskId: string, read: number) => Response | undefined) | undefined;
    private created = 0;

    constructor(private readonly cdn: FakeCdn) {}

    install(): void {
        const fn = vi.fn(async (input: unknown, init?: RequestInit) => this.route(String(input), init ?? {}));
        _setAudioShakeFetchFn(fn as unknown as typeof globalThis.fetch);
    }

    get posts(): any[] {
        return this.calls.filter((call) => call.method === 'POST').map((call) => call.body);
    }

    get lists(): number {
        return this.calls.filter((call) => call.method === 'GET' && call.path === '/tasks').length;
    }

    /** Finish (or fail) a task's targets and publish their outputs on the CDN. */
    finish(id: string, targets: FakeTarget[], options: { taskCost?: number } = {}): void {
        const task = this.tasks.get(id);
        if (!task) throw new Error(`no task ${id}`);
        task.targets = targets;
        if (options.taskCost !== undefined) task.cost = options.taskCost;
        for (const target of targets) {
            for (const output of target.outputs ?? []) {
                this.cdn.files.set(`/${id}/${encodeURIComponent(output.name)}`, output.bytes ?? bytes(48, output.name.length));
            }
        }
    }

    private async route(raw: string, init: RequestInit): Promise<Response> {
        const url = new URL(raw);
        const method = init.method ?? 'GET';
        const body = typeof init.body === 'string' ? JSON.parse(init.body) : undefined;
        this.calls.push({ method, path: url.pathname, search: url.search, body });
        if (method === 'POST' && url.pathname === '/tasks') {
            const id = `task-${++this.created}`;
            this.tasks.set(id, {
                id,
                metadata: body.metadata,
                targets: body.targets.map((target: { model: string }) => ({ model: target.model, status: 'processing' })),
            });
            return json(200, this.render(id, 0));
        }
        if (method === 'GET' && url.pathname === '/tasks') {
            const page = [...this.tasks.keys()].map((id) => this.render(id, 0));
            return json(200, this.listShape === 'array' ? page : { tasks: page });
        }
        const one = /^\/tasks\/([^/]+)$/.exec(url.pathname);
        if (method === 'GET' && one) {
            const id = decodeURIComponent(one[1]);
            const read = (this.reads.get(id) ?? 0) + 1;
            this.reads.set(id, read);
            const override = this.onGet?.(id, read);
            if (override) return override;
            return this.tasks.has(id) ? json(200, this.render(id, read)) : json(404, { message: 'Task not found' });
        }
        return json(404, { message: 'no such route' });
    }

    private render(id: string, read: number) {
        const task = this.tasks.get(id)!;
        return {
            id,
            createdAt: '2026-10-14T00:00:00.000Z',
            completedAt: null,
            ...(task.metadata ? { metadata: task.metadata } : {}),
            ...(task.cost !== undefined ? { cost: task.cost } : {}),
            targets: task.targets.map((target, index) => ({
                id: `${id}-t${index}`,
                model: target.model,
                status: target.status,
                formats: ['wav'],
                output: (target.outputs ?? []).map((output) => ({
                    name: output.name,
                    format: output.format ?? 'wav',
                    link: `https://cdn.audioshake.ai/${id}/${encodeURIComponent(output.name)}?v=${read}&X-Amz-Signature=SIGSECRET${read}`,
                })),
                ...(target.cost !== undefined ? { cost: target.cost } : {}),
                ...(target.duration !== undefined ? { duration: target.duration } : {}),
                ...(target.error ? { error: target.error } : {}),
            })),
        };
    }
}

/** The presign seam's stand-in: a link that carries a signature the leak checks look for. */
export async function fakePresign(uri: string): Promise<string> {
    const [, bucket, key] = /^s3:\/\/([^/]+)\/(.+)$/.exec(uri)!;
    return `https://${bucket}.s3.amazonaws.com/${key}?X-Amz-Signature=PRESIGNSECRET`;
}

/** The error a promise rejects with. */
export async function rejection(promise: Promise<unknown>): Promise<Error> {
    const error = await promise.then(
        () => undefined,
        (e: unknown) => e,
    );
    if (!(error instanceof Error)) throw new Error('expected a rejection');
    return error;
}
