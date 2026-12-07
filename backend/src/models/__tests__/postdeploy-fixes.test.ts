/**
 * Fixes found by post-deployment validation against a live Meta account.
 *
 * Each case here corresponds to a defect that only a real provider call exposed —
 * the unit suites passed throughout, because each one is an omission at a seam
 * rather than wrong logic inside a function.
 */

import { describe, it, expect } from 'vitest';
import { APICallError, LoadAPIKeyError } from 'ai';
import { toErrorOutcome } from '../application/error-outcome.js';
import { SEEDED_PRICES } from '../domain/price-seed.js';

// ─── Provider errors are actionable, not generic 500s ─────────────────

/** Build the SDK's transport error for a given provider status. */
function providerError(statusCode: number, message: string) {
    return new APICallError({
        message,
        url: 'https://api.meta.ai/v1/chat/completions',
        requestBodyValues: {},
        statusCode,
    });
}

describe('provider call errors', () => {
    it('reports a billing refusal with the provider message, not INTERNAL_ERROR', () => {
        // Observed live: Meta answered 402 "Billing verification failed. Please check
        // your payment method." and the caller was told "Model invocation failed"
        // with a 500, so the actionable half reached CloudWatch only.
        const out = toErrorOutcome(
            providerError(402, 'Billing verification failed. Please check your payment method.'),
        );
        expect(out.recognised).toBe(true);
        expect(out.code).toBe('PROVIDER_BILLING_REQUIRED');
        expect(out.httpStatus).toBe(502);
        expect(out.message).toContain('Billing verification failed');
        expect(out.retryable).toBe(false);
    });

    it('classifies an auth refusal as the deployment\'s configuration problem', () => {
        const out = toErrorOutcome(providerError(401, 'Unauthorized'));
        expect(out.code).toBe('PROVIDER_AUTH_FAILED');
        // 502 rather than 401: the CALLER authenticated fine; our credential for the
        // provider did not. Answering 401 would tell them to re-authenticate.
        expect(out.httpStatus).toBe(502);
        expect(out.retryable).toBe(false);
    });

    it('marks throttling and provider outages retryable so a retry policy engages', () => {
        const throttled = toErrorOutcome(providerError(429, 'Too many requests'));
        expect(throttled.code).toBe('PROVIDER_RATE_LIMITED');
        expect(throttled.httpStatus).toBe(503);
        expect(throttled.retryable).toBe(true);

        const down = toErrorOutcome(providerError(503, 'upstream unavailable'));
        expect(down.code).toBe('PROVIDER_UNAVAILABLE');
        expect(down.retryable).toBe(true);
    });

    it('does not blame the caller for a request the provider rejected', () => {
        const out = toErrorOutcome(providerError(400, 'unsupported audio encoding'));
        // Not 400: the caller's request was valid at OUR contract, and the body sent
        // upstream was assembled here.
        expect(out.httpStatus).toBe(502);
        expect(out.code).toBe('PROVIDER_REJECTED_REQUEST');
    });

    it('redacts key-shaped text before returning a third-party message', () => {
        // No provider here echoes a credential, but this message crosses an API
        // boundary and "the upstream probably will not" is not a control.
        const out = toErrorOutcome(
            providerError(401, 'bad key LLM|607358788850350|nx9secretsecret rejected'),
        );
        expect(out.message).not.toContain('nx9secretsecret');
        expect(out.message).toContain('[REDACTED]');
    });

    it('separates a missing credential from a refused one', () => {
        const out = toErrorOutcome(new LoadAPIKeyError({ message: 'no API key' }));
        // Nothing was sent, so this is a gap the caller can close by attaching a
        // credential — not a provider-side decision.
        expect(out.code).toBe('PROVIDER_CREDENTIAL_MISSING');
        expect(out.httpStatus).toBe(422);
        expect(out.retryable).toBe(false);
    });
});

// ─── Seeded rates carry no float artifacts ───────────────────────────

describe('seeded Meta rates', () => {
    it('states the audio rate exactly, with no binary-float residue', () => {
        // `0.18 / 3600` evaluates to 0.000049999999999999996, which was stored and
        // then served by GET /models/pricing/rates as
        // `per_second: "0.000049999999999999996"`. A consumer pins what it is served
        // onto a cost fact, so the artifact propagated into other domains.
        const asr = SEEDED_PRICES.find(
            (p) => p.providerModelId === 'muse-voice-transcribe-1.0',
        );
        expect(asr?.perAudioSecond).toBe(0.00005);
        expect(String(asr?.perAudioSecond)).toBe('0.00005');
        // and it is still the published $0.18/hour
        expect((asr?.perAudioSecond as number) * 3600).toBeCloseTo(0.18, 10);
    });

    it('keeps every seeded Meta rate free of float residue', () => {
        for (const p of SEEDED_PRICES.filter((x) => x.providerModelId.startsWith('muse-'))) {
            for (const field of [
                'inputPer1kTokens',
                'outputPer1kTokens',
                'perImage',
                'perAudioSecond',
            ] as const) {
                const v = p[field];
                if (typeof v !== 'number') continue;
                // A rate a human published should render as a short decimal, not as
                // 17 significant digits.
                expect(String(v).replace(/^0\.0*/, '').length).toBeLessThanOrEqual(6);
            }
        }
    });
});
