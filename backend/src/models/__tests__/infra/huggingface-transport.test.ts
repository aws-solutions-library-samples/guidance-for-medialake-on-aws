/**
 * Hugging Face router transport.
 *
 * Each downstream is replayed from the scrubbed probe recordings in
 * `fixtures/huggingface/`. A fake fetch records every request so the tests can assert that
 * no request carries the token anywhere but the router.
 */
import { readFileSync } from 'node:fs';
import { describe, expect, it, afterEach } from 'vitest';
import type { HuggingFaceRowSpec } from '../../domain/models.js';
import {
    assertPinned,
    buildSubmit,
    HuggingFaceRouterError,
    outputUrls,
    poll,
    REPLICATE_WAIT_SECONDS,
    routerFetch,
    submit,
    type RouterCredentials, _setRouterErrorSink, routerErrorCode } from '../../infra/huggingface-transport.js';

const TOKEN = 'hf_' + 'Zx98Yw76Vu'.repeat(3) + 'abc';
const personal: RouterCredentials = { token: TOKEN, billingMode: 'personal' };
const org: RouterCredentials = { token: TOKEN, billingMode: 'organization', billTo: 'acme' };

interface Step {
    method: string;
    url: string;
    status: number;
    response_body: unknown;
}
function fixture(name: string): Step[] {
    return JSON.parse(readFileSync(new URL(`../fixtures/huggingface/${name}.json`, import.meta.url), 'utf8')).steps;
}

interface Sent {
    url: string;
    method: string;
    headers: Record<string, string>;
    body: string | null;
    redirect?: RequestRedirect;
}

/** Answers each request with the next queued response; records what was sent. */
function fakeFetch(responses: Array<{ status: number; body: unknown; contentType?: string }>) {
    const sent: Sent[] = [];
    const queue = [...responses];
    const impl = (async (input: string | URL | Request, init?: RequestInit) => {
        const headers = Object.fromEntries(new Headers(init?.headers).entries());
        sent.push({
            url: String(input),
            method: init?.method ?? 'GET',
            headers,
            body: typeof init?.body === 'string' ? init.body : null,
            redirect: init?.redirect,
        });
        const next = queue.shift();
        if (!next) throw new Error(`unexpected request ${String(input)}`);
        const isBytes = typeof next.body === 'string' && next.body.startsWith('<');
        return new Response(isBytes ? new Uint8Array([1, 2, 3]) : JSON.stringify(next.body), {
            status: next.status,
            headers: { 'content-type': next.contentType ?? (isBytes ? 'image/jpeg' : 'application/json') },
        });
    }) as typeof fetch;
    return { impl, sent };
}

function fromSteps(steps: Step[]) {
    return steps.map((s) => ({ status: s.status, body: s.response_body }));
}

function spec(over: Partial<HuggingFaceRowSpec>): HuggingFaceRowSpec {
    return {
        repo: 'black-forest-labs/FLUX.1-schnell',
        downstream: 'fal-ai',
        mappedId: 'fal-ai/flux/schnell',
        task: 'text-to-image',
        trust: 'reviewed',
        license: 'Apache-2.0',
        ...over,
    };
}

/** Every request that carried the token went to https://router.huggingface.co. */
function assertTokenOnlyOnRouter(sent: Sent[]) {
    for (const s of sent) {
        const auth = s.headers['authorization'];
        if (auth) {
            expect(new URL(s.url).origin).toBe('https://router.huggingface.co');
            expect(auth).toBe(`Bearer ${TOKEN}`);
        }
        expect(s.redirect).toBe('error');
    }
}

describe('fal queue through the router', () => {
    it('rebuilds the status and result paths from response_url, not the mapped id', async () => {
        const steps = fixture('fal_text_to_image');
        const { impl, sent } = fakeFetch(fromSteps(steps.slice(0, 3)));
        const submitted = await submit(spec({}), { inputs: 'a lighthouse' }, personal, impl);
        expect(submitted.state).toBe('queued');
        if (submitted.state !== 'queued') throw new Error('unreachable');
        // Submitted to fal-ai/flux/schnell; fal answers on /fal-ai/flux/requests/<id>.
        expect(sent[0].url).toBe('https://router.huggingface.co/fal-ai/fal-ai/flux/schnell?_subdomain=queue');
        expect(submitted.handle.resultUrl).toBe(
            'https://router.huggingface.co/fal-ai/fal-ai/flux/requests/00000000-0000-0000-0000-000000000000?_subdomain=queue',
        );
        expect(submitted.handle.statusUrl).toBe(
            'https://router.huggingface.co/fal-ai/fal-ai/flux/requests/00000000-0000-0000-0000-000000000000/status?_subdomain=queue',
        );
        const done = await poll(submitted.handle, personal, impl);
        expect(done.state).toBe('done');
        if (done.state !== 'done' || done.response.kind !== 'json') throw new Error('unreachable');
        expect(outputUrls('fal-queue', done.response.body)).toEqual(['https://v3b.fal.media/files/generated/output']);
        assertTokenOnlyOnRouter(sent);
    });

    it('reports a queued status as pending without fetching the result', async () => {
        const steps = fixture('fal_text_to_speech');
        // Steps: submit, then status polls answering 202 IN_QUEUE / IN_PROGRESS.
        const { impl, sent } = fakeFetch(fromSteps(steps.slice(0, 2)));
        const s = await submit(spec({ repo: 'hexgrad/Kokoro-82M', mappedId: 'fal-ai/kokoro/american-english', task: 'text-to-speech' }), { inputs: 'hi' }, personal, impl);
        if (s.state !== 'queued') throw new Error('expected queued');
        const p = await poll(s.handle, personal, impl);
        expect(p.state).toBe('pending');
        expect(sent).toHaveLength(2);
        expect(JSON.parse(sent[0].body!)).toEqual({ text: 'hi' });
    });

    it('queues speech-to-text too, so a 10-minute clip has a durable handle', () => {
        const { url } = buildSubmit(
            spec({ repo: 'openai/whisper-large-v3', mappedId: 'fal-ai/whisper', task: 'automatic-speech-recognition' }),
            { audio_url: 'https://example.invalid/a.wav' },
        );
        expect(url).toBe('https://router.huggingface.co/fal-ai/fal-ai/whisper?_subdomain=queue');
    });

    it('refuses a response_url on an unexpected host as an accepted, unresumable request', async () => {
        const { impl } = fakeFetch([
            { status: 200, body: { request_id: 'r1', response_url: 'https://evil.example/fal-ai/flux/requests/r1' } },
        ]);
        await expect(submit(spec({}), { inputs: 'x' }, personal, impl)).rejects.toMatchObject({ accepted: true });
    });
});

describe('Replicate through the router', () => {
    const rep = spec({
        repo: 'stabilityai/stable-diffusion-3.5-large-turbo',
        downstream: 'replicate',
        mappedId: 'stability-ai/stable-diffusion-3.5-large-turbo',
    });

    it('returns output from a Prefer: wait response', async () => {
        const steps = fixture('replicate_text_to_image_wait');
        const { impl, sent } = fakeFetch(fromSteps(steps.slice(0, 1)));
        const out = await submit(rep, { inputs: 'a red bicycle' }, personal, impl);
        expect(out.state).toBe('done');
        expect(sent[0].headers['prefer']).toBe(`wait=${REPLICATE_WAIT_SECONDS}`);
        if (out.state !== 'done') throw new Error('unreachable');
        expect(outputUrls('replicate', (out.response as { body: unknown }).body)).toEqual([
            'https://replicate.delivery/generated/output',
        ]);
    });

    it('persists the prediction as a durable handle when output is not ready, then polls it', async () => {
        const steps = fixture('replicate_wait_short');
        const { impl, sent } = fakeFetch(fromSteps([steps[0], steps[steps.length - 2]]));
        const out = await submit(rep, { inputs: 'a blue kite' }, personal, impl);
        if (out.state !== 'queued') throw new Error('expected queued');
        expect(out.handle.resultUrl).toMatch(/^https:\/\/router\.huggingface\.co\/replicate\/v1\/predictions\//);
        const done = await poll(out.handle, personal, impl);
        expect(done.state).toBe('done');
        assertTokenOnlyOnRouter(sent);
    });

    it('an accepted prediction with neither output nor a handle is incomplete and not retried', async () => {
        const { impl } = fakeFetch([{ status: 201, body: { id: 'p1', status: 'processing', urls: {} } }]);
        await expect(submit(rep, { inputs: 'x' }, personal, impl)).rejects.toMatchObject({
            accepted: true,
            message: expect.stringMatching(/neither output nor a prediction URL/),
        });
    });
});

describe('WaveSpeed through the router', () => {
    const ws = spec({ downstream: 'wavespeed', mappedId: 'wavespeed-ai/flux-schnell' });

    it('polls data.urls.get rebuilt under /wavespeed', async () => {
        const steps = fixture('wavespeed_text_to_image');
        const completed = {
            code: 200,
            data: { id: 'x', status: 'completed', outputs: ['https://d2h7xmz5gqybh9.cloudfront.net/generated/output'] },
        };
        const { impl, sent } = fakeFetch([...fromSteps(steps.slice(0, 2)), { status: 200, body: completed }]);
        const out = await submit(ws, { inputs: 'a paper boat' }, personal, impl);
        if (out.state !== 'queued') throw new Error('expected queued');
        expect(out.handle.resultUrl).toMatch(
            /^https:\/\/router\.huggingface\.co\/wavespeed\/api\/v3\/predictions\/[^/]+\/result$/,
        );
        expect((await poll(out.handle, personal, impl)).state).toBe('pending');
        const done = await poll(out.handle, personal, impl);
        if (done.state !== 'done') throw new Error('expected done');
        expect(outputUrls('wavespeed', (done.response as { body: unknown }).body)).toEqual([
            'https://d2h7xmz5gqybh9.cloudfront.net/generated/output',
        ]);
        assertTokenOnlyOnRouter(sent);
    });
});

describe('a synchronous downstream', () => {
    it('returns the bytes from the response', async () => {
        const steps = fixture('hf_inference_sync_text_to_image');
        const { impl, sent } = fakeFetch(fromSteps(steps));
        const out = await submit(
            spec({ downstream: 'hf-inference', mappedId: 'stabilityai/stable-diffusion-3-medium-diffusers' }),
            { inputs: 'a teapot' },
            personal,
            impl,
        );
        expect(out.state).toBe('done');
        if (out.state !== 'done') throw new Error('unreachable');
        expect(out.response).toMatchObject({ kind: 'bytes', contentType: 'image/jpeg' });
        expect(sent[0].url).toBe(
            'https://router.huggingface.co/hf-inference/models/stabilityai/stable-diffusion-3-medium-diffusers',
        );
    });
});

describe('token and billing safety', () => {
    it('never sends the token to a host other than the router', async () => {
        const { impl, sent } = fakeFetch([{ status: 200, body: {} }]);
        await expect(
            routerFetch('https://queue.fal.run/fal-ai/flux/requests/x', { method: 'GET' }, personal, 1000, impl),
        ).rejects.toThrow(/refusing to send a Hugging Face token/);
        await expect(
            routerFetch('http://router.huggingface.co/x', { method: 'GET' }, personal, 1000, impl),
        ).rejects.toThrow();
        expect(sent).toHaveLength(0);
    });

    it('re-checks a stored handle before polling it', async () => {
        const { impl, sent } = fakeFetch([]);
        await expect(
            poll(
                { kind: 'replicate', requestId: 'p', statusUrl: null, resultUrl: 'https://api.replicate.com/v1/predictions/p' },
                personal,
                impl,
            ),
        ).rejects.toThrow(/refusing/);
        expect(sent).toHaveLength(0);
    });

    it('sends X-HF-Bill-To on router requests only in organization mode', async () => {
        const a = fakeFetch([{ status: 200, body: {} }]);
        await routerFetch('https://router.huggingface.co/x', { method: 'GET' }, personal, 1000, a.impl);
        expect(a.sent[0].headers).not.toHaveProperty('x-hf-bill-to');
        const b = fakeFetch([{ status: 200, body: {} }]);
        await routerFetch('https://router.huggingface.co/x', { method: 'GET' }, org, 1000, b.impl);
        expect(b.sent[0].headers['x-hf-bill-to']).toBe('acme');
    });

    it('builds no Authorization header itself: the token is attached only by routerFetch', () => {
        const { init } = buildSubmit(spec({}), { inputs: 'x' });
        expect(new Headers(init.headers).has('authorization')).toBe(false);
    });

    it('keeps the token out of error messages', async () => {
        const { impl } = fakeFetch([{ status: 401, body: { error: `token ${TOKEN} is invalid` } }]);
        const error = (await routerFetch(
            'https://router.huggingface.co/x',
            { method: 'GET' },
            personal,
            1000,
            impl,
        ).catch((e: unknown) => e as HuggingFaceRouterError)) as HuggingFaceRouterError;
        expect(error).toBeInstanceOf(HuggingFaceRouterError);
        expect(error.status).toBe(401);
        expect(`${error.message} ${error.safeReason}`).not.toContain(TOKEN);
        expect(error.safeReason).toContain('hf_[REDACTED]');
    });

    it.each([
        ['auto', 'fal-ai/flux/schnell'],
        ['fal-ai', 'fal-ai/flux/schnell:fastest'],
        ['cheapest', 'x'],
        ['preferred', 'x'],
    ])('refuses an unpinned route (%s, %s)', (downstream, mappedId) => {
        expect(() => assertPinned(spec({ downstream, mappedId }))).toThrow(/unpinned/);
    });

    it('refuses a repo carrying a policy suffix', () => {
        expect(() => assertPinned(spec({ repo: 'black-forest-labs/FLUX.1-schnell:cheapest' }))).toThrow();
    });
});

describe('RemoteHfErrors', () => {
    afterEach(() => _setRouterErrorSink(null));

    it('records the downstream and status of a refused submit, and rethrows', async () => {
        const seen: Array<[string, string]> = [];
        _setRouterErrorSink((d, c) => seen.push([d, c]));
        const { impl } = fakeFetch([{ status: 429, body: { error: 'rate limited' } }]);
        await expect(submit(spec({}), { inputs: 'x' }, personal, impl)).rejects.toBeInstanceOf(
            HuggingFaceRouterError,
        );
        expect(seen).toEqual([['fal-ai', '429']]);
    });

    it('records NETWORK for a poll that never reached the router', async () => {
        const seen: Array<[string, string]> = [];
        _setRouterErrorSink((d, c) => seen.push([d, c]));
        const impl = (async () => {
            throw new Error('socket hang up');
        }) as unknown as typeof fetch;
        const handle = {
            kind: 'replicate' as const,
            requestId: 'p1',
            statusUrl: null,
            resultUrl: 'https://router.huggingface.co/replicate/v1/predictions/p1',
        };
        await expect(poll(handle, personal, impl)).rejects.toBeInstanceOf(HuggingFaceRouterError);
        expect(seen).toEqual([['replicate', 'NETWORK']]);
    });

    it('does not count our own refusals as router errors', () => {
        expect(routerErrorCode(new Error('refusing an unpinned route'))).toBeNull();
    });
});
