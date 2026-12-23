/**
 * Provider resources for reference libraries.
 *
 * Two providers hold a library-shaped resource today:
 *
 * - **Higgsfield** `custom-references`: a character or style built from reference
 *   images, referenced by id as `custom_reference_id` / `style_id`.
 * - **ElevenLabs** voices: a voice built from audio samples (`POST /v1/voices/add`),
 *   referenced by `voice_id`.
 *
 * Both are created from the collection's SAMPLES (resolved asset URLs, fetched here
 * with the worker's role and uploaded as multipart bytes) and deleted by id with the
 * same key. The deleters mirror the Python sweeper's
 * (`shared_utilities.resource_sweeper`), which is what deletes them at teardown.
 */

import type { ProviderCredentials } from '../domain/models.js';
import { safeDownload } from './safe-fetch.js';

export type LibraryProvider = 'higgsfield' | 'elevenlabs';

/** Which providers can hold a resource of each library kind. */
export const LIBRARY_PROVIDERS: Record<'voice' | 'character' | 'style', LibraryProvider[]> = {
    voice: ['elevenlabs'],
    character: ['higgsfield'],
    style: ['higgsfield'],
};

const HIGGSFIELD_BASE = 'https://platform.higgsfield.ai';
const ELEVENLABS_BASE = 'https://api.elevenlabs.io';
const TIMEOUT_MS = 60_000;
/** Samples per resource: Higgsfield takes up to 8 reference images, ElevenLabs 25 clips. */
const MAX_SAMPLES: Record<LibraryProvider, number> = { higgsfield: 8, elevenlabs: 25 };

export class LibraryResourceError extends Error {
    public readonly code = 'LIBRARY_RESOURCE_ERROR';
    public readonly statusCode: number;
    constructor(message: string, statusCode = 502) {
        super(message);
        this.name = 'LibraryResourceError';
        this.statusCode = statusCode;
    }
}

export interface LibrarySample {
    assetId: string;
    url: string;
}

export interface CreateLibraryResourceArgs {
    provider: LibraryProvider;
    kind: 'voice' | 'character' | 'style';
    name: string;
    samples: LibrarySample[];
    credentials: ProviderCredentials;
}

/** `fetch` is injectable for tests. */
let fetchFn: typeof globalThis.fetch = (...args) => globalThis.fetch(...args);
export function _setLibraryFetch(fn: typeof globalThis.fetch): void {
    fetchFn = fn;
}
export function _resetLibraryFetch(): void {
    fetchFn = (...args) => globalThis.fetch(...args);
}

function requireKey(credentials: ProviderCredentials, provider: string): string {
    if (!credentials.apiKey) {
        throw new LibraryResourceError(`${provider} provider has no API key in its Integration`, 422);
    }
    return credentials.apiKey;
}

/** Samples are our own signed asset URLs, but bounded all the same. */
const MAX_SAMPLE_BYTES = 50 * 1024 * 1024;

async function downloadSamples(
    samples: LibrarySample[],
    limit: number,
): Promise<{ sample: LibrarySample; bytes: Uint8Array; contentType: string }[]> {
    const out: { sample: LibrarySample; bytes: Uint8Array; contentType: string }[] = [];
    for (const sample of samples.slice(0, limit)) {
        const downloaded = await safeDownload(sample.url, { maxBytes: MAX_SAMPLE_BYTES });
        out.push({
            sample,
            bytes: new Uint8Array(downloaded.bytes),
            contentType: downloaded.contentType ?? 'application/octet-stream',
        });
    }
    return out;
}

async function readBody(response: Response): Promise<Record<string, unknown>> {
    const text = await response.text();
    try {
        return JSON.parse(text) as Record<string, unknown>;
    } catch {
        return { raw: text };
    }
}

/** Create the provider resource; returns the provider's id for it. */
export async function createLibraryResource(args: CreateLibraryResourceArgs): Promise<string> {
    if (args.samples.length === 0) {
        throw new LibraryResourceError('The collection has no items to prepare from', 422);
    }
    const apiKey = requireKey(args.credentials, args.provider);
    const samples = await downloadSamples(args.samples, MAX_SAMPLES[args.provider]);

    if (args.provider === 'higgsfield') {
        const base = (args.credentials.endpoint || HIGGSFIELD_BASE).replace(/\/+$/, '');
        const form = new FormData();
        form.set('name', args.name);
        form.set('kind', args.kind);
        for (const { sample, bytes, contentType } of samples) {
            form.append('images', new Blob([bytes as BlobPart], { type: contentType }), `${sample.assetId}`);
        }
        const response = await fetchFn(`${base}/v1/custom-references`, {
            method: 'POST',
            headers: { Authorization: `Key ${apiKey}` },
            body: form,
            signal: AbortSignal.timeout(TIMEOUT_MS),
        });
        const body = await readBody(response);
        if (!response.ok) {
            throw new LibraryResourceError(`Higgsfield custom reference failed: HTTP ${response.status} ${JSON.stringify(body)}`);
        }
        const id = (body.id ?? body.custom_reference_id) as string | undefined;
        if (!id) throw new LibraryResourceError('Higgsfield answered without a custom reference id');
        return String(id);
    }

    const base = (args.credentials.endpoint || ELEVENLABS_BASE).replace(/\/+$/, '');
    const form = new FormData();
    form.set('name', args.name);
    for (const { sample, bytes, contentType } of samples) {
        form.append('files', new Blob([bytes as BlobPart], { type: contentType }), `${sample.assetId}`);
    }
    const response = await fetchFn(`${base}/v1/voices/add`, {
        method: 'POST',
        headers: { 'xi-api-key': apiKey },
        body: form,
        signal: AbortSignal.timeout(TIMEOUT_MS),
    });
    const body = await readBody(response);
    if (!response.ok) {
        throw new LibraryResourceError(`ElevenLabs voice creation failed: HTTP ${response.status} ${JSON.stringify(body)}`);
    }
    const id = body.voice_id as string | undefined;
    if (!id) throw new LibraryResourceError('ElevenLabs answered without a voice_id');
    return String(id);
}

/** Delete the provider resource; `false` when the provider says it is already gone. */
export async function deleteLibraryResource(
    provider: LibraryProvider,
    resourceId: string,
    credentials: ProviderCredentials,
): Promise<boolean> {
    const apiKey = requireKey(credentials, provider);
    const url =
        provider === 'higgsfield'
            ? `${(credentials.endpoint || HIGGSFIELD_BASE).replace(/\/+$/, '')}/v1/custom-references/${encodeURIComponent(resourceId)}`
            : `${(credentials.endpoint || ELEVENLABS_BASE).replace(/\/+$/, '')}/v1/voices/${encodeURIComponent(resourceId)}`;
    const headers: Record<string, string> =
        provider === 'higgsfield' ? { Authorization: `Key ${apiKey}` } : { 'xi-api-key': apiKey };
    const response = await fetchFn(url, { method: 'DELETE', headers, signal: AbortSignal.timeout(TIMEOUT_MS) });
    if (response.status === 404) return false;
    if (!response.ok) {
        throw new LibraryResourceError(`${provider} refused to delete '${resourceId}': HTTP ${response.status}`);
    }
    return true;
}
