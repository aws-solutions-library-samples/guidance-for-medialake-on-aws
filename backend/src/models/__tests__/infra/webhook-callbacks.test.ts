import { afterEach, describe, expect, it } from 'vitest';
import {
    _resetFetchFn,
    _setFetchFn,
    _setSigner,
    mintJobCallback,
} from '../../infra/webhook-callbacks.js';

const ARGS = {
    tenantId: 't-1',
    jobId: 'job-1',
    ttlSeconds: 3600,
    provider: 'fal' as const,
};

afterEach(() => {
    _resetFetchFn();
    delete process.env.PLATFORM_API_BASE_URL;
    delete process.env.MODELS_PROVIDER_CALLBACKS;
});

function setup(response: Response) {
    process.env.PLATFORM_API_BASE_URL = 'https://api.example.com/v1';
    const seen: { url: string; headers: Record<string, string>; body: string }[] = [];
    _setSigner(async (request) => ({
        headers: request.headers as Record<string, string>,
    }));
    _setFetchFn((async (url: string, init?: RequestInit) => {
        seen.push({
            url: String(url),
            headers: init?.headers as Record<string, string>,
            body: String(init?.body),
        });
        return response;
    }) as typeof fetch);
    return seen;
}

describe('mintJobCallback', () => {
    it('asks for a fal-verified callback for exactly this job and tenant', async () => {
        const seen = setup(
            new Response(
                JSON.stringify({
                    data: { url: 'https://hooks.example.com/hooks/whk_a' },
                }),
                {
                    status: 201,
                },
            ),
        );
        expect(await mintJobCallback(ARGS)).toBe('https://hooks.example.com/hooks/whk_a');
        expect(seen[0].url).toBe('https://api.example.com/v1/webhooks/callbacks');
        expect(seen[0].headers['X-Tenant-ID']).toBe('t-1');
        expect(seen[0].headers['X-Source-Service']).toBe('models-api');
        expect(JSON.parse(seen[0].body)).toMatchObject({
            eventSource: 'media-lake.models',
            jobId: 'job-1',
            providerVerifier: 'fal',
            expiresInSeconds: 3600,
        });
    });

    it('never throws: a refusal means polling only', async () => {
        setup(new Response('{}', { status: 403 }));
        expect(await mintJobCallback(ARGS)).toBeNull();
    });

    /** A webhooks-service answer minting `url`. */
    const minted = (url: string) =>
        new Response(JSON.stringify({ data: { url } }), { status: 201 });

    it('asks for a URL-only AudioShake callback that reads the task id', async () => {
        // AudioShake's webhooks are unsigned, so no verifier is asked for; naming the
        // sender is what makes the webhooks service read the Task's `id` as request_id.
        const seen = setup(minted('https://hooks.example.com/hooks/whk_b'));
        expect(await mintJobCallback({ ...ARGS, provider: 'audioshake' })).toBe(
            'https://hooks.example.com/hooks/whk_b',
        );
        const body = JSON.parse(seen[0].body);
        expect(body).toMatchObject({
            eventSource: 'media-lake.models',
            jobId: 'job-1',
            provider: 'audioshake',
            expiresInSeconds: 3600,
        });
        expect(body).not.toHaveProperty('providerVerifier');
        expect(body).not.toHaveProperty('expectedUserId');
    });

    it('leaves the fal and Higgsfield mint bodies without a sender field', async () => {
        // A webhooks service that predates the field refuses unknown keys, so adding it
        // to every mint would cost fal and Higgsfield their callbacks until it deployed.
        const fal = setup(minted('https://hooks.example.com/hooks/whk_c'));
        await mintJobCallback(ARGS);
        const higgsfield = setup(minted('https://hooks.example.com/hooks/whk_d'));
        await mintJobCallback({ ...ARGS, provider: 'higgsfield' });

        expect(JSON.parse(fal[0].body)).not.toHaveProperty('provider');
        expect(JSON.parse(higgsfield[0].body)).not.toHaveProperty('provider');
        expect(JSON.parse(higgsfield[0].body)).not.toHaveProperty('providerVerifier');
    });

    it('can be turned off', async () => {
        const seen = setup(new Response('{}', { status: 201 }));
        process.env.MODELS_PROVIDER_CALLBACKS = 'false';
        expect(await mintJobCallback(ARGS)).toBeNull();
        expect(seen).toEqual([]);
    });
});
