import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { describe, expect, it } from 'vitest';
import {
    attestationPayload,
    canonicalAttestationBytes,
    generationSnapshot,
} from '../../domain/provenance.js';

const FIXTURES = join(__dirname, '..', '..', '..', '..', '..', 'contracts', 'provenance', 'fixtures');

describe('generationSnapshot', () => {
    it('snapshots the model coordinate and the prompt id/version/slug/name', () => {
        const snap = generationSnapshot({
            invocationId: 'inv-1',
            invokedAt: '2026-10-02T21:20:10.000Z',
            model: {
                modelId: 'mdl_1',
                providerId: 'bedrock',
                providerModelId: 'anthropic.claude-sonnet-4-5',
                displayName: 'Claude Sonnet 4.5',
            },
            prompt: { promptId: '01M3PP', version: '3.0.0', name: 'Lower Third Extraction', slug: 'lower-third' },
            enforcementMode: 'json_schema',
        });
        expect(snap).toEqual({
            invocationId: 'inv-1',
            invokedAt: '2026-10-02T21:20:10.000Z',
            model: {
                kind: 'model',
                id: 'mdl_1',
                coordinate: 'bedrock/anthropic.claude-sonnet-4-5',
                nameAtWrite: 'Claude Sonnet 4.5',
            },
            prompt: {
                kind: 'prompt',
                id: '01M3PP',
                version: '3.0.0',
                coordinate: 'lower-third',
                nameAtWrite: 'Lower Third Extraction',
            },
            enforcementMode: 'json_schema',
        });
    });

    it('omits the prompt for prompt-less calls and never invents a name', () => {
        const snap = generationSnapshot({
            invocationId: 'inv-2',
            model: { modelId: 'm', providerId: 'twelvelabs', providerModelId: 'marengo-3.5' },
        });
        expect(snap.prompt).toBeUndefined();
        expect(snap.model.nameAtWrite).toBe('');
        expect(snap.model.coordinate).toBe('twelvelabs/marengo-3.5');
        expect(typeof snap.invokedAt).toBe('string');
    });
});

describe('attestation canonical bytes (frozen contract)', () => {
    it('matches the golden byte-for-byte', () => {
        const payload = JSON.parse(readFileSync(join(FIXTURES, 'attestation-payload.json'), 'utf8'));
        const golden = readFileSync(join(FIXTURES, 'attestation-payload.canonical.txt'));
        expect(Buffer.from(canonicalAttestationBytes(payload))).toEqual(golden);
    });

    it('the builder omits optional members instead of writing null', () => {
        const payload = attestationPayload({
            tenantId: 't',
            invocationId: 'i',
            providerId: 'p',
            providerModelId: 'm',
            invokedAt: 'x',
            promptId: null,
            promptVersion: null,
        });
        expect(Object.keys(payload).sort()).toEqual(
            ['invocationId', 'invokedAt', 'providerId', 'providerModelId', 'tenantId'].sort(),
        );
        expect(Buffer.from(canonicalAttestationBytes({ ...payload })).toString()).toBe(
            '{"invocationId":"i","invokedAt":"x","providerId":"p","providerModelId":"m","tenantId":"t"}',
        );
    });

    it('refuses unknown members, nulls, floats and missing required members', () => {
        const base = attestationPayload({
            tenantId: 't',
            invocationId: 'i',
            providerId: 'p',
            providerModelId: 'm',
            invokedAt: 'x',
        });
        expect(() => canonicalAttestationBytes({ ...base, cost: 1 })).toThrow(/unsigned/);
        expect(() => canonicalAttestationBytes({ ...base, promptId: null })).toThrow(/null/);
        expect(() => canonicalAttestationBytes({ ...base, promptVersion: 1.5 })).toThrow(TypeError);
        expect(() => canonicalAttestationBytes({ tenantId: 't' })).toThrow(/missing/);
    });
});
