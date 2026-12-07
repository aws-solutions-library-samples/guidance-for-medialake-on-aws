/**
 * Hugging Face router transport.
 *
 * Requests are built by `@huggingface/inference` 4.13.32 (pinned exactly) from the row's
 * stored mapping with `makeRequestOptionsFromResolvedModel`, so invocation never asks the
 * Hub to resolve a model. The library's own polling (`getResponse`) is not used: completion
 * is driven here, one step per job re-drive, so no Lambda waits beyond its budget and an
 * accepted request is never resubmitted.
 *
 * Every authorized request goes through `routerFetch`, which asserts the URL is https on
 * exactly `router.huggingface.co` before the request carries the token. Output artifacts
 * are never fetched here; the caller downloads them with no credentials.
 */

import { Metrics, MetricUnit } from '@aws-lambda-powertools/metrics';
import { MODELS_METRICS_NAMESPACE } from './metrics.js';
import { getProviderHelper, makeRequestOptionsFromResolvedModel } from '@huggingface/inference';
import { billingHeaders, HF_ROUTER_HOST, redactHuggingFaceTokens } from '../domain/huggingface.js';
import type { HuggingFaceRowSpec } from '../domain/models.js';
import { assertTokenHost } from './huggingface-hub.js';

export const ROUTER_ORIGIN = `https://${HF_ROUTER_HOST}`;
const SUBMIT_TIMEOUT_MS = 60_000;
const POLL_TIMEOUT_MS = 20_000;
/** A Replicate `Prefer: wait` short enough to stay inside one invocation step. */
export const REPLICATE_WAIT_SECONDS = 30;
/** Response bodies are read at most this large into memory. */
const MAX_JSON_BYTES = 8 * 1024 * 1024;

/** The router-side policies and the auto provider that is forbidden. */
const FORBIDDEN = /^(auto|fastest|cheapest|preferred)$|:(fastest|cheapest|preferred)$/;

export type RouterKind = 'fal-queue' | 'replicate' | 'wavespeed' | 'sync';

/** How a downstream's requests complete. */
export function routerKind(spec: Pick<HuggingFaceRowSpec, 'downstream' | 'task'>): RouterKind {
    if (spec.downstream === 'fal-ai') {
        // The library sends fal ASR and TTS to the synchronous path; the probe showed
        // the queue serves them too, so every fal call is queued and has a durable handle.
        return 'fal-queue';
    }
    if (spec.downstream === 'replicate') return 'replicate';
    if (spec.downstream === 'wavespeed') return 'wavespeed';
    return 'sync';
}

/** A durable handle under the router, persisted before the submit step returns. */
export interface RouterHandle {
    kind: Exclude<RouterKind, 'sync'>;
    requestId: string;
    /** Status URL under the router; null when the result URL is also the status. */
    statusUrl: string | null;
    resultUrl: string;
}

export type RouterResponse =
    | { kind: 'json'; status: number; body: unknown; requestId: string | null }
    | { kind: 'bytes'; status: number; bytes: Uint8Array; contentType: string; requestId: string | null };

export class HuggingFaceRouterError extends Error {
    constructor(
        message: string,
        readonly status: number | null,
        /** The provider's own reason, redacted and capped, safe to show. */
        readonly safeReason: string,
        /** Set when the request was accepted and must not be resubmitted. */
        readonly accepted = false,
    ) {
        super(message);
        this.name = 'HuggingFaceRouterError';
    }
}

export interface RouterCredentials {
    token: string;
    billingMode: 'personal' | 'organization';
    billTo?: string;
}

/** Refuse anything that could let the router, not the row, choose a downstream. */
export function assertPinned(spec: HuggingFaceRowSpec): void {
    if (FORBIDDEN.test(spec.downstream) || FORBIDDEN.test(spec.mappedId) || spec.repo.includes(':')) {
        throw new Error(`refusing an unpinned Hugging Face route: ${spec.repo} via ${spec.downstream}`);
    }
}

function safeReason(text: string): string {
    return redactHuggingFaceTokens(text).replace(/\s+/g, ' ').trim().slice(0, 400);
}

function reasonOf(body: unknown, fallback: string): string {
    if (body && typeof body === 'object') {
        const b = body as Record<string, unknown>;
        for (const key of ['error', 'detail', 'message']) {
            const v = b[key];
            if (typeof v === 'string' && v) return safeReason(v);
            if (v && typeof v === 'object') return safeReason(JSON.stringify(v));
        }
    }
    return safeReason(fallback);
}

/**
 * Send one authorized request to the router.
 *
 * The host is asserted before the token is placed on the request; redirects are refused
 * so the token cannot follow one off the router; non-2xx answers become
 * `HuggingFaceRouterError` with a redacted reason.
 */
export async function routerFetch(
    url: string,
    init: RequestInit,
    creds: RouterCredentials,
    timeoutMs: number,
    fetchImpl: typeof fetch = fetch,
): Promise<RouterResponse> {
    assertTokenHost(url, HF_ROUTER_HOST);
    const headers = new Headers(init.headers);
    headers.set('Authorization', `Bearer ${creds.token}`);
    for (const [k, v] of Object.entries(billingHeaders(creds))) headers.set(k, v);
    let response: Response;
    try {
        response = await fetchImpl(url, {
            ...init,
            headers,
            redirect: 'error',
            signal: AbortSignal.timeout(timeoutMs),
        });
    } catch (error) {
        const reason = safeReason(error instanceof Error ? error.message : String(error));
        throw new HuggingFaceRouterError(`router request failed: ${reason}`, null, reason);
    }
    const requestId = response.headers.get('x-request-id');
    const contentType = response.headers.get('content-type') ?? '';
    const length = Number(response.headers.get('content-length') ?? 0);
    if (!response.ok) {
        const text = await response.text().catch(() => '');
        let body: unknown = text;
        try {
            body = JSON.parse(text);
        } catch {
            /* not JSON */
        }
        const reason = reasonOf(body, `${response.status} ${response.statusText}`);
        throw new HuggingFaceRouterError(`router returned ${response.status}: ${reason}`, response.status, reason);
    }
    if (contentType.includes('json')) {
        if (length > MAX_JSON_BYTES) {
            throw new HuggingFaceRouterError('router response too large', response.status, 'response too large');
        }
        return { kind: 'json', status: response.status, body: await response.json(), requestId };
    }
    return {
        kind: 'bytes',
        status: response.status,
        bytes: new Uint8Array(await response.arrayBuffer()),
        contentType: contentType.split(';')[0].trim(),
        requestId,
    };
}

/** What a caller passes to the library as task arguments (prompt, inputs, parameters). */
export type TaskArgs = Record<string, unknown>;

/**
 * Build the submit request with the library from the stored mapping.
 *
 * The token is not given to the library: `routerFetch` attaches it after asserting the host.
 * A placeholder token makes the library choose the router (`hf-token`) route.
 */
export function buildSubmit(
    spec: HuggingFaceRowSpec,
    args: TaskArgs,
    /**
     * A body in the downstream's own shape, replacing the library's. Used for fal, whose
     * bodies come from `buildFalMediaBody`: the library's synchronous fal helpers
     * drop the prompt for image-input tasks. The library still builds the URL and headers.
     */
    bodyOverride?: Record<string, unknown>,
): { url: string; init: RequestInit } {
    assertPinned(spec);
    const helper = getProviderHelper(spec.downstream as never, spec.task as never);
    const { url, info } = makeRequestOptionsFromResolvedModel(
        spec.mappedId,
        helper,
        { ...args, accessToken: 'hf_routing_placeholder', model: spec.repo } as never,
        { provider: spec.downstream, hfModelId: spec.repo, providerId: spec.mappedId, status: 'live', task: spec.task } as never,
        { task: spec.task as never },
    );
    const headers = new Headers(info.headers);
    headers.delete('Authorization');
    let target = url;
    if (routerKind(spec) === 'fal-queue' && !new URL(url).searchParams.has('_subdomain')) {
        const u = new URL(url);
        u.searchParams.set('_subdomain', 'queue');
        target = u.toString();
    }
    if (routerKind(spec) === 'replicate') headers.set('Prefer', `wait=${REPLICATE_WAIT_SECONDS}`);
    const body = bodyOverride ? JSON.stringify(bodyOverride) : info.body;
    if (bodyOverride) headers.set('Content-Type', 'application/json');
    return { url: target, init: { method: 'POST', headers, body } };
}

function asRecord(v: unknown): Record<string, unknown> {
    return v && typeof v === 'object' && !Array.isArray(v) ? (v as Record<string, unknown>) : {};
}

/** Rebuild a downstream URL's path under the router; refuse anything not on the expected host. */
export function underRouter(downstreamUrl: string, prefix: string, expectedHosts: readonly string[], query = ''): string {
    const u = new URL(downstreamUrl);
    if (u.protocol !== 'https:' || !expectedHosts.includes(u.hostname)) {
        throw new HuggingFaceRouterError(
            `unexpected handle host ${u.hostname}`,
            null,
            'the provider returned a handle on an unexpected host',
            true,
        );
    }
    return `${ROUTER_ORIGIN}/${prefix}${u.pathname}${query}`;
}

export type SubmitOutcome =
    | { state: 'queued'; handle: RouterHandle }
    | { state: 'done'; response: RouterResponse };

/**
 * Submit once. A queued answer becomes a durable handle under the router; an answer with
 * output is returned; an accepted answer with neither is `PROVIDER_INCOMPLETE_RESPONSE`
 * and is never resubmitted.
 */
export async function submit(
    spec: HuggingFaceRowSpec,
    args: TaskArgs,
    creds: RouterCredentials,
    fetchImpl: typeof fetch = fetch,
    bodyOverride?: Record<string, unknown>,
): Promise<SubmitOutcome> {
    try {
        return await submitOnce(spec, args, creds, fetchImpl, bodyOverride);
    } catch (error) {
        recordRouterError(spec.downstream, error);
        throw error;
    }
}

// ─── RemoteHfErrors ────────────────────────────────────────────────

/** `RemoteHfErrors{downstream,code}`: a router answer or transport failure, never a token. */
export type RouterErrorSink = (downstream: string, code: string) => void;

const routerMetrics = new Metrics({ namespace: MODELS_METRICS_NAMESPACE, serviceName: 'huggingface-router' });

const defaultSink: RouterErrorSink = (downstream, code) => {
    // A single metric is published at once, so no caller's flush is needed.
    const single = routerMetrics.singleMetric();
    single.addDimension('downstream', downstream);
    single.addDimension('code', code);
    single.addMetric('RemoteHfErrors', MetricUnit.Count, 1);
};
let routerErrorSink: RouterErrorSink = defaultSink;

/** Test seam. */
export function _setRouterErrorSink(sink: RouterErrorSink | null): void {
    routerErrorSink = sink ?? defaultSink;
}

/** The HTTP status, or `NETWORK` when the router never answered. */
export function routerErrorCode(error: unknown): string | null {
    if (!(error instanceof HuggingFaceRouterError)) return null;
    return error.status === null ? 'NETWORK' : String(error.status);
}

function recordRouterError(downstream: string, error: unknown): void {
    const code = routerErrorCode(error);
    if (code === null) return; // a contract error of ours, not the router's
    try {
        routerErrorSink(downstream, code);
    } catch {
        /* a metric never changes the outcome */
    }
}

const DOWNSTREAM_OF: Record<RouterHandle['kind'], string> = {
    'fal-queue': 'fal-ai',
    replicate: 'replicate',
    wavespeed: 'wavespeed',
};

async function submitOnce(
    spec: HuggingFaceRowSpec,
    args: TaskArgs,
    creds: RouterCredentials,
    fetchImpl: typeof fetch,
    bodyOverride?: Record<string, unknown>,
): Promise<SubmitOutcome> {
    const { url, init } = buildSubmit(spec, args, bodyOverride);
    const response = await routerFetch(url, init, creds, SUBMIT_TIMEOUT_MS, fetchImpl);
    const kind = routerKind(spec);
    if (kind === 'sync') return { state: 'done', response };
    const body = response.kind === 'json' ? asRecord(response.body) : {};
    if (kind === 'fal-queue') {
        const requestId = body.request_id;
        const responseUrl = body.response_url;
        if (typeof requestId !== 'string' || typeof responseUrl !== 'string') {
            throw incomplete('fal accepted the request but returned no request id or response URL');
        }
        // The response path can differ from the mapped id (`fal-ai/flux/schnell` answers on
        // `/fal-ai/flux/requests/<id>`), so it is taken from the response, never derived.
        const resultUrl = underRouter(responseUrl, 'fal-ai', ['queue.fal.run'], '?_subdomain=queue');
        const statusUrl = resultUrl.replace('?_subdomain=queue', '/status?_subdomain=queue');
        return { state: 'queued', handle: { kind, requestId, statusUrl, resultUrl } };
    }
    if (kind === 'replicate') {
        if (body.status === 'succeeded' && body.output) return { state: 'done', response };
        if (body.status === 'failed' || body.status === 'canceled') throw failed(body);
        const get = asRecord(body.urls).get;
        if (typeof body.id !== 'string' || typeof get !== 'string') {
            throw incomplete('Replicate accepted the request but returned neither output nor a prediction URL');
        }
        const resultUrl = underRouter(get, 'replicate', ['api.replicate.com']);
        return { state: 'queued', handle: { kind, requestId: body.id, statusUrl: null, resultUrl } };
    }
    // wavespeed
    const data = asRecord(body.data);
    const get = asRecord(data.urls).get;
    if (typeof data.id !== 'string' || typeof get !== 'string') {
        throw incomplete('WaveSpeed accepted the request but returned no result URL');
    }
    const resultUrl = underRouter(get, 'wavespeed', ['api.wavespeed.ai']);
    return { state: 'queued', handle: { kind: 'wavespeed', requestId: data.id, statusUrl: null, resultUrl } };
}

export type PollOutcome = { state: 'pending'; status: string } | { state: 'done'; response: RouterResponse };

/** One status read for a durable handle (no inline waiting; the job re-drive spaces them). */
export async function poll(
    handle: RouterHandle,
    creds: RouterCredentials,
    fetchImpl: typeof fetch = fetch,
): Promise<PollOutcome> {
    try {
        return await pollOnce(handle, creds, fetchImpl);
    } catch (error) {
        recordRouterError(DOWNSTREAM_OF[handle.kind] ?? handle.kind, error);
        throw error;
    }
}

async function pollOnce(
    handle: RouterHandle,
    creds: RouterCredentials,
    fetchImpl: typeof fetch,
): Promise<PollOutcome> {
    // Handles come back from storage: re-check them before the token goes anywhere.
    assertTokenHost(handle.resultUrl, HF_ROUTER_HOST);
    if (handle.statusUrl) assertTokenHost(handle.statusUrl, HF_ROUTER_HOST);
    if (handle.kind === 'fal-queue') {
        const status = await routerFetch(handle.statusUrl as string, { method: 'GET' }, creds, POLL_TIMEOUT_MS, fetchImpl);
        const state = asRecord(status.kind === 'json' ? status.body : {}).status;
        if (state !== 'COMPLETED') return { state: 'pending', status: String(state ?? 'UNKNOWN') };
        const result = await routerFetch(handle.resultUrl, { method: 'GET' }, creds, POLL_TIMEOUT_MS, fetchImpl);
        return { state: 'done', response: result };
    }
    const read = await routerFetch(handle.resultUrl, { method: 'GET' }, creds, POLL_TIMEOUT_MS, fetchImpl);
    const body = asRecord(read.kind === 'json' ? read.body : {});
    if (handle.kind === 'replicate') {
        if (body.status === 'succeeded') return { state: 'done', response: read };
        if (body.status === 'failed' || body.status === 'canceled') throw failed(body);
        return { state: 'pending', status: String(body.status ?? 'unknown') };
    }
    const data = asRecord(body.data);
    if (data.status === 'completed') return { state: 'done', response: read };
    if (data.status === 'failed') throw failed(data);
    return { state: 'pending', status: String(data.status ?? 'unknown') };
}

function incomplete(message: string): HuggingFaceRouterError {
    return new HuggingFaceRouterError(message, null, message, true);
}

function failed(body: Record<string, unknown>): HuggingFaceRouterError {
    const reason = reasonOf(body, 'the provider reported the prediction failed');
    return new HuggingFaceRouterError(`prediction failed: ${reason}`, 422, reason, true);
}

/** Output URLs in a completed result, wherever the downstream put them. */
export function outputUrls(kind: RouterKind, body: unknown): string[] {
    const b = asRecord(body);
    const urls: string[] = [];
    const take = (v: unknown) => {
        if (typeof v === 'string' && v.startsWith('https://')) urls.push(v);
        else if (Array.isArray(v)) v.forEach(take);
        else if (v && typeof v === 'object' && typeof (v as Record<string, unknown>).url === 'string') {
            take((v as Record<string, unknown>).url);
        }
    };
    if (kind === 'replicate') take(b.output);
    else if (kind === 'wavespeed') take(asRecord(b.data).outputs);
    else for (const key of ['images', 'image', 'video', 'videos', 'audio', 'audio_url', 'audios', 'files']) take(b[key]);
    return [...new Set(urls)];
}
