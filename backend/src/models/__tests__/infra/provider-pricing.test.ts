/**
 * Tests for the fal and Fireworks rate gateways.
 *
 * Both fetch rates from the provider's own API, because a rate this repository ships
 * is wrong the moment the vendor moves it.
 *
 * The fal fixtures below are the VERIFIED response shape, probed against the live
 * API (`GET /v1/models/pricing?endpoint_id=…`), and the unit strings are the real
 * vocabulary it returns: `megapixels`, `processed megapixels`, `images`,
 * `generations`, `audios`, `seconds`, `minutes`, `compute seconds`, `1000 tokens`,
 * `1m tokens`, `1000 characters`, `steps`, `units`. Measured against 150 live
 * endpoints this parser prices 127; the 23 misses are all `units`, fal's generic
 * billing unit, whose meaning the API does not state.
 *
 * The Fireworks fixtures are NOT verified against a live API — no credential was
 * available — so that gateway reads its payload tolerantly and reports what it could
 * not interpret. These tests pin that behaviour, not a field path.
 */

import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';
import {
    FAL_PRICING_RETRY,
    fetchFalRates,
    parseRetryAfterMs,
    retryDelayMs,
    _setFetchFn as setFalFetch,
    _resetFetchFn as resetFalFetch,
    _setRetryClock as setFalRetryClock,
} from '../../infra/fal-pricing.js';
import { extractFireworksRates } from '../../infra/fireworks-pricing.js';

/** The live fal pricing response shape. */
function falPage(
    prices: { endpoint_id: string; unit_price: number; unit: string }[],
    nextCursor: string | null = null,
) {
    return {
        prices: prices.map((p) => ({ ...p, currency: 'USD' })),
        next_cursor: nextCursor,
        has_more: nextCursor !== null,
    };
}

function stubFetch(bodies: unknown[], failAfter?: number) {
    let call = 0;
    return vi.fn(async (_url?: string | URL | Request, _init?: RequestInit) => {
        const index = call;
        call += 1;
        if (failAfter !== undefined && index >= failAfter) throw new Error('connection reset');
        return {
            ok: true,
            status: 200,
            statusText: 'OK',
            json: async () => bodies[Math.min(index, bodies.length - 1)],
        } as unknown as Response;
    });
}

afterEach(() => {
    resetFalFetch();
    vi.restoreAllMocks();
});

describe('fetchFalRates — the verified unit vocabulary', () => {
    beforeEach(() => resetFalFetch());

    it.each([
        // [fal unit, price, expected rate field, expected value]
        ['megapixels', 0.025, 'perMegapixel', 0.025],
        ['processed megapixels', 0.03, 'perMegapixel', 0.03],
        ['images', 0.04, 'perImage', 0.04],
        ['generations', 0.018, 'perOutput', 0.018],
        ['audios', 0.2, 'perOutput', 0.2],
        ['compute seconds', 0.0008, 'perComputeSecond', 0.0008],
        ['1000 characters', 0.016, 'per1kCharacters', 0.016],
        ['steps', 0.02, 'perInferenceStep', 0.02],
    ])('files fal unit %s into %s', async (unit, price, field, expected) => {
        setFalFetch(stubFetch([falPage([{ endpoint_id: 'e', unit_price: price, unit }])]));

        const rates = await fetchFalRates('key-1', ['e']);

        expect(rates.e.rates[field as 'perImage']).toBeCloseTo(expected, 8);
        expect(rates.e.source).toBe('fal-api');
    });

    it('prices a blended token rate on BOTH sides', async () => {
        // fal publishes ONE token price with no input/output split (the Seedance video
        // models are billed this way). A blended rate applied to every token the
        // endpoint counts sums to exactly the blended charge; filing it on one side
        // would drop the other half.
        setFalFetch(
            stubFetch([
                falPage([
                    { endpoint_id: 'seedance', unit_price: 0.0214, unit: '1000 tokens' },
                ]),
            ]),
        );

        const rates = await fetchFalRates('key-1', ['seedance']);

        expect(rates.seedance.rates.inputPer1kTokens).toBeCloseTo(0.0214, 8);
        expect(rates.seedance.rates.outputPer1kTokens).toBeCloseTo(0.0214, 8);
    });

    it('converts a per-1M token price into the per-1k field', async () => {
        setFalFetch(
            stubFetch([falPage([{ endpoint_id: 'e', unit_price: 1.2, unit: '1m tokens' }])]),
        );

        const rates = await fetchFalRates('key-1', ['e']);

        expect(rates.e.rates.inputPer1kTokens).toBeCloseTo(0.0012, 8);
    });

    it('holds a bare duration unattributed rather than guessing audio or video', async () => {
        // fal says `seconds` without saying of what, and a transcription priced at a
        // video rate would be a confident wrong number. The model's own modalities
        // resolve it later (see attributeSeconds).
        setFalFetch(stubFetch([falPage([{ endpoint_id: 'e', unit_price: 0.05, unit: 'seconds' }])]));

        const rates = await fetchFalRates('key-1', ['e']);

        expect(rates.e.perSecondUnattributed).toBeCloseTo(0.05, 8);
        expect(rates.e.rates.perVideoSecond).toBeUndefined();
        expect(rates.e.rates.perAudioSecond).toBeUndefined();
    });

    it('converts a per-minute price to per second', async () => {
        setFalFetch(stubFetch([falPage([{ endpoint_id: 'e', unit_price: 0.006, unit: 'minutes' }])]));

        const rates = await fetchFalRates('key-1', ['e']);

        expect(rates.e.perSecondUnattributed).toBeCloseTo(0.0001, 8);
    });

    it('leaves fal generic `units` UNPRICED rather than guessing what one unit is', async () => {
        // Verified live: `openai/gpt-image-2` is "1 per unit" and
        // `bytedance/seedance-2.0/image-to-video` is "0.014 per unit". Those cannot
        // both be per image, so any mapping would price a real charge by a unit the
        // endpoint does not bill in.
        setFalFetch(
            stubFetch([
                falPage([
                    { endpoint_id: 'openai/gpt-image-2', unit_price: 1, unit: 'units' },
                    { endpoint_id: 'fal-ai/flux/dev', unit_price: 0.025, unit: 'megapixels' },
                ]),
            ]),
        );

        const rates = await fetchFalRates('key-1', ['openai/gpt-image-2', 'fal-ai/flux/dev']);

        expect(rates['openai/gpt-image-2']).toBeUndefined();
        expect(rates['fal-ai/flux/dev'].rates.perMegapixel).toBeCloseTo(0.025, 8);
    });
});

describe('fetchFalRates — request shape and failure handling', () => {
    beforeEach(() => resetFalFetch());

    it('batches at 50 ids, the measured API ceiling', async () => {
        // Verified: 50 ids answer 200, 51 answer 400 validation_error.
        const ids = Array.from({ length: 120 }, (_, i) => `e${i}`);
        const fetchMock = stubFetch([falPage([])]);
        setFalFetch(fetchMock);

        await fetchFalRates('key-1', ids);

        expect(fetchMock).toHaveBeenCalledTimes(3);
        const firstUrl = (fetchMock.mock.calls[0] as [string])[0];
        expect(firstUrl.match(/endpoint_id=/g)?.length).toBe(50);
    });

    it('asks only for the ids it was given, since the API has no list-everything form', async () => {
        const fetchMock = stubFetch([falPage([])]);
        setFalFetch(fetchMock);

        await fetchFalRates('key-1', ['fal-ai/flux/dev']);

        const [url, init] = fetchMock.mock.calls[0] as [string, RequestInit];
        expect(url).toContain('endpoint_id=fal-ai%2Fflux%2Fdev');
        expect((init.headers as Record<string, string>).Authorization).toBe('Key key-1');
    });

    it('keeps the rates from earlier batches when a later batch fails', async () => {
        // Partial pricing prices the endpoints it covers. Throwing would leave a whole
        // catalog sync unpriced over one bad batch.
        const ids = Array.from({ length: 60 }, (_, i) => `e${i}`);
        setFalFetch(
            stubFetch([falPage([{ endpoint_id: 'e0', unit_price: 0.04, unit: 'images' }])], 1),
        );

        const rates = await fetchFalRates('key-1', ids);

        expect(Object.keys(rates)).toEqual(['e0']);
    });

    it('returns an empty map rather than throwing when the key is rejected', async () => {
        setFalFetch(
            vi.fn(async () => ({ ok: false, status: 401, statusText: 'Unauthorized' }) as Response),
        );

        await expect(fetchFalRates('bad-key', ['e'])).resolves.toEqual({});
    });

    it('refuses a non-numeric or negative price rather than reading it as free', async () => {
        setFalFetch(
            stubFetch([
                falPage([
                    { endpoint_id: 'a', unit_price: -1, unit: 'images' },
                    { endpoint_id: 'b', unit_price: Number.NaN, unit: 'images' },
                ]),
            ]),
        );

        const rates = await fetchFalRates('key-1', ['a', 'b']);

        expect(rates).toEqual({});
    });
});

describe('fetchFalRates — throttling', () => {
    const throttled = (retryAfter?: string) =>
        ({
            ok: false,
            status: 429,
            statusText: 'Too Many Requests',
            headers: new Headers(retryAfter === undefined ? {} : { 'retry-after': retryAfter }),
        }) as unknown as Response;
    const ok = (body: unknown) =>
        ({ ok: true, status: 200, statusText: 'OK', json: async () => body }) as unknown as Response;

    let sleeps: number[];
    beforeEach(() => {
        sleeps = [];
        setFalRetryClock(async (ms) => {
            sleeps.push(ms);
        }, () => 0.5);
    });

    it('retries a 429 and keeps the batch rates', async () => {
        const fetchMock = vi
            .fn()
            .mockResolvedValueOnce(throttled('2'))
            .mockResolvedValueOnce(ok(falPage([{ endpoint_id: 'e', unit_price: 0.04, unit: 'images' }])));
        setFalFetch(fetchMock);

        const rates = await fetchFalRates('key-1', ['e']);

        expect(Object.keys(rates)).toEqual(['e']);
        expect(fetchMock).toHaveBeenCalledTimes(2);
        // Retry-After in seconds is honoured.
        expect(sleeps).toEqual([2000]);
    });

    it('backs off exponentially with jitter when no Retry-After is given', async () => {
        const fetchMock = vi
            .fn()
            .mockResolvedValueOnce(throttled())
            .mockResolvedValueOnce(throttled())
            .mockResolvedValueOnce(ok(falPage([])));
        setFalFetch(fetchMock);

        await fetchFalRates('key-1', ['e']);

        // random() = 0.5 → half of 500ms, then half of 1000ms.
        expect(sleeps).toEqual([250, 500]);
    });

    it('gives up after the bounded number of attempts and moves on', async () => {
        const fetchMock = vi.fn().mockResolvedValue(throttled('1'));
        setFalFetch(fetchMock);

        await expect(fetchFalRates('key-1', ['e'])).resolves.toEqual({});
        expect(fetchMock).toHaveBeenCalledTimes(FAL_PRICING_RETRY.maxAttempts);
        expect(sleeps).toHaveLength(FAL_PRICING_RETRY.maxAttempts - 1);
    });

    it('caps a long Retry-After at the maximum single wait', async () => {
        const fetchMock = vi
            .fn()
            .mockResolvedValueOnce(throttled('3600'))
            .mockResolvedValueOnce(ok(falPage([])));
        setFalFetch(fetchMock);

        await fetchFalRates('key-1', ['e']);

        expect(sleeps).toEqual([FAL_PRICING_RETRY.maxDelayMs]);
    });

    it('does not retry other failures', async () => {
        const fetchMock = vi.fn().mockResolvedValue({
            ok: false,
            status: 500,
            statusText: 'Server Error',
            headers: new Headers(),
        } as unknown as Response);
        setFalFetch(fetchMock);

        await fetchFalRates('key-1', ['e']);

        expect(fetchMock).toHaveBeenCalledTimes(1);
        expect(sleeps).toEqual([]);
    });

    it('parses Retry-After as seconds or an HTTP date', () => {
        const now = Date.parse('2026-11-04T00:00:00Z');
        expect(parseRetryAfterMs('5', now)).toBe(5000);
        expect(parseRetryAfterMs('Wed, 04 Nov 2026 00:00:03 GMT', now)).toBe(3000);
        expect(parseRetryAfterMs('Tue, 03 Nov 2026 23:00:00 GMT', now)).toBe(0);
        expect(parseRetryAfterMs('soon', now)).toBeNull();
        expect(parseRetryAfterMs(null, now)).toBeNull();
    });

    it('never waits longer than the cap however many attempts have run', () => {
        setFalRetryClock(async () => undefined, () => 0.999);
        expect(retryDelayMs(30, null)).toBeLessThan(FAL_PRICING_RETRY.maxDelayMs);
    });

    it('releases a throttled response body before waiting', async () => {
        const order: string[] = [];
        const cancel = vi.fn(async () => {
            order.push('cancel');
        });
        const fetchMock = vi
            .fn()
            .mockResolvedValueOnce({ ...throttled('1'), headers: new Headers({ 'retry-after': '1' }), body: { cancel } })
            .mockResolvedValueOnce(ok(falPage([])));
        setFalFetch(fetchMock);
        setFalRetryClock(async () => {
            order.push('sleep');
        });

        await fetchFalRates('key-1', ['e']);

        expect(cancel).toHaveBeenCalledTimes(1);
        expect(order).toEqual(['cancel', 'sleep']);
    });

    describe('with a total budget', () => {
        /** A clock the fake sleep advances, so waits consume the budget. */
        let now: number;
        beforeEach(() => {
            now = Date.parse('2026-11-04T00:00:00Z');
            sleeps = [];
            setFalRetryClock(
                async (ms) => {
                    sleeps.push(ms);
                    now += ms;
                },
                () => 0.5,
                () => now,
            );
        });

        /** 51 × n ids → n+1 batches of at most 50. */
        const ids = (n: number) => Array.from({ length: n }, (_, i) => `e${i}`);

        it('stops gracefully under a sustained 429 across batches', async () => {
            // Without a budget every batch spends maxAttempts - 1 waits; four batches
            // at a 1 s Retry-After would be 12 s. A 10 s budget ends the call early.
            const fetchMock = vi.fn().mockResolvedValue(throttled('1'));
            setFalFetch(fetchMock);

            await expect(
                fetchFalRates('key-1', ids(200), { budgetMs: 10_000 }),
            ).resolves.toEqual({});

            const waited = sleeps.reduce((a, b) => a + b, 0);
            expect(waited).toBeLessThanOrEqual(10_000);
            // Three batches exhaust their attempts (3 waits each, 4 requests each);
            // the fourth makes one request and cannot afford the wait.
            expect(sleeps).toHaveLength(9);
            expect(fetchMock).toHaveBeenCalledTimes(13);
        });

        it('keeps the rates of batches that finished before the budget ran out', async () => {
            const priced = ok(falPage([{ endpoint_id: 'e0', unit_price: 0.04, unit: 'images' }]));
            const fetchMock = vi
                .fn()
                .mockResolvedValueOnce(priced)
                .mockResolvedValue(throttled('4'));
            setFalFetch(fetchMock);

            const rates = await fetchFalRates('key-1', ids(150), { budgetMs: 5_000 });

            expect(Object.keys(rates)).toEqual(['e0']);
            // Batch 2 waits 4 s once, then cannot afford a second 4 s wait; batch 3
            // is never requested.
            expect(sleeps).toEqual([4000]);
            expect(fetchMock).toHaveBeenCalledTimes(3);
        });

        it('makes no request once the budget is already spent', async () => {
            const fetchMock = vi.fn().mockResolvedValue(ok(falPage([])));
            setFalFetch(fetchMock);

            await expect(fetchFalRates('key-1', ids(10), { budgetMs: 0 })).resolves.toEqual({});
            expect(fetchMock).not.toHaveBeenCalled();
        });

        it('applies the default budget when none is given', async () => {
            const fetchMock = vi.fn().mockResolvedValue(throttled('10'));
            setFalFetch(fetchMock);

            // 30 batches × 3 waits × 10 s would be 900 s; the default stops it.
            await fetchFalRates('key-1', ids(1500));

            const waited = sleeps.reduce((a, b) => a + b, 0);
            expect(waited).toBeLessThanOrEqual(FAL_PRICING_RETRY.totalBudgetMs);
            expect(fetchMock.mock.calls.length).toBeLessThan(30 * FAL_PRICING_RETRY.maxAttempts);
        });
    });
});

describe('extractFireworksRates', () => {
    /**
     * Fireworks publishes NO rate API. Every surface reachable with an account key was
     * probed: the control-plane model list and detail, the inference model list,
     * /v1/pricing, /v1/models/pricing, per-model /pricing, and account
     * usage/billing/invoices — none carries a price (the first three answer 200 with
     * purely operational fields, the rest 404). Live run: 298 models, 0 priced.
     *
     * So this reads the entries discovery ALREADY fetched rather than making a second
     * call known to return nothing, and Fireworks models stay unpriced until an
     * operator override supplies a rate.
     */
    it('prices nothing from a real Fireworks catalog entry', () => {
        const rates = extractFireworksRates([
            {
                name: 'accounts/fireworks/models/llama-v3p1-8b-instruct',
                contextLength: 131072,
                supportsTools: true,
                baseModelDetails: { modelType: 'llama', parameterCount: '8835567616' },
            },
        ]);

        expect(rates).toEqual({});
    });

    it('starts pricing with no deploy if Fireworks adds a price field', () => {
        // The reason the extraction is kept rather than hardcoding "no rates": the day
        // the payload gains a price, rates resolve without a release and without a new
        // API call.
        const rates = extractFireworksRates([
            {
                name: 'accounts/fireworks/models/sdxl',
                price_per_step: '0.00013',
            },
        ]);

        expect(rates['accounts/fireworks/models/sdxl'].rates.perInferenceStep).toBeCloseTo(
            0.00013,
            8,
        );
        expect(rates['accounts/fireworks/models/sdxl'].source).toBe('fireworks-api');
    });

    it('keys by the exact resource name the catalog stores', () => {
        const rates = extractFireworksRates([
            {
                name: 'accounts/acme/models/x',
                // The side is stated. A token price WITHOUT one is refused, because
                // charging an output rate as input is a wrong number.
                pricing: { input: { price: '0.20', unit: 'per 1M tokens' } },
            },
        ]);

        expect(Object.keys(rates)).toEqual(['accounts/acme/models/x']);
        expect(rates['accounts/acme/models/x'].rates.inputPer1kTokens).toBeCloseTo(0.0002, 8);
    });

    it('ignores an entry with no resource name', () => {
        expect(extractFireworksRates([{ price_per_image: '0.04' }])).toEqual({});
    });
});
