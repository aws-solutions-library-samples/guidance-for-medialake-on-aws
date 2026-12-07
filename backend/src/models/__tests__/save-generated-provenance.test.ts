/**
 * The provenance a save declares for a generated object.
 *
 * The connector registers the saved copy (that is what starts the default
 * pipelines); the save declares the stamp first so the registration records the
 * model by name, the prompt as sent, the parameters and the sources — none of
 * which fit in S3 object tags.
 */
import { createHash } from 'node:crypto';
import { describe, expect, it } from 'vitest';

import { INLINE_PROMPT_MAX_CHARS, inlinePrompt, sanitizeParameters } from '../domain/provenance.js';
import { buildSaveProducedBy, generationParameters } from '../application/save-generated.js';

const sha = (text: string) => `sha256:${createHash('sha256').update(text, 'utf8').digest('hex')}`;

describe('inlinePrompt', () => {
    it('identifies a prompt by the hash of its full text', () => {
        const p = inlinePrompt('a lighthouse at dusk')!;
        expect(p).toEqual({
            id: sha('a lighthouse at dusk'),
            text: 'a lighthouse at dusk',
            length: 20,
        });
    });

    it('caps the stored text but hashes all of it', () => {
        const long = 'é'.repeat(INLINE_PROMPT_MAX_CHARS + 10);
        const p = inlinePrompt(long)!;
        expect(Array.from(p.text)).toHaveLength(INLINE_PROMPT_MAX_CHARS);
        expect(p.length).toBe(INLINE_PROMPT_MAX_CHARS + 10);
        expect(p.truncated).toBe(true);
        expect(p.id).toBe(sha(long));
    });

    it('records nothing for an absent or blank prompt', () => {
        expect(inlinePrompt(undefined)).toBeUndefined();
        expect(inlinePrompt('   ')).toBeUndefined();
    });
});

describe('sanitizeParameters', () => {
    it('keeps scalars and scalar arrays, drops what grants access or is media', () => {
        const out = sanitizeParameters({
            aspectRatio: '3:4',
            seed: 42,
            styles: ['cinematic', 'warm'],
            apiKey: 'sk-live-123',
            authToken: 'abc',
            imageUrl: 'https://bucket.s3.amazonaws.com/x.png?X-Amz-Signature=deadbeef',
            reference: 'data:image/png;base64,AAAA',
            image: { s3Bucket: 'b', s3Key: 'k' },
            prompt: 'already recorded as the inline prompt',
        });
        expect(out).toEqual({
            aspectRatio: '3:4',
            seed: 42,
            styles: ['cinematic', 'warm'],
        });
    });

    it('stays within 4 KiB serialized, deterministically', () => {
        const raw: Record<string, string> = {};
        for (let i = 0; i < 100; i += 1) raw[`k${String(i).padStart(3, '0')}`] = 'x'.repeat(100);
        const out = sanitizeParameters(raw)!;
        expect(Buffer.byteLength(JSON.stringify(out))).toBeLessThanOrEqual(4096);
        expect(Object.keys(out)[0]).toBe('k000');
        expect(sanitizeParameters(raw)).toEqual(out);
    });
});

describe('generationParameters', () => {
    it('flattens config, duration and provider options, never the prompt or inputs', () => {
        expect(
            generationParameters({
                prompt: 'p',
                image: { s3Bucket: 'b', s3Key: 'k' },
                sourceAssetIds: ['a1'],
                config: { size: '1024x1024', quality: 'standard' },
                durationSeconds: 5,
                options: { aspect_ratio: '3:4', webhook_secret: 'x' },
            }),
        ).toEqual({
            aspect_ratio: '3:4',
            durationSeconds: 5,
            quality: 'standard',
            size: '1024x1024',
        });
    });
});

describe('buildSaveProducedBy', () => {
    const job = {
        jobId: 'job-1',
        provider: 'higgsfield',
        providerModelId: 'higgsfield-ai/soul/v2/standard',
        logicalModelId: 'higgsfield-soul-v2',
        requestPayload: {
            prompt: 'A cinematic portrait of a lighthouse keeper',
            sourceAssetIds: ['src-input'],
            config: { size: '768x1024' },
        },
        timing: {
            startedAt: '2026-10-03T20:29:00Z',
            completedAt: '2026-10-03T20:30:00Z',
        },
    };

    it('names the model as the catalog does, with the prompt, parameters and time', () => {
        const out = buildSaveProducedBy({
            request: { jobId: 'job-1', intent: 'new_asset', owner: 'shared' },
            job,
            userId: 'u-1',
            modelName: 'Higgsfield SOUL V2',
        });
        expect(out.savedBy).toBe('u-1');
        const [c] = out.contributions;
        expect(c).toMatchObject({
            role: 'generation',
            invocationId: 'job-1',
            assurance: 'asserted',
            hops: 0,
            invokedAt: '2026-10-03T20:30:00Z',
            model: {
                kind: 'model',
                id: 'higgsfield-soul-v2',
                coordinate: 'higgsfield/higgsfield-ai/soul/v2/standard',
                nameAtWrite: 'Higgsfield SOUL V2',
            },
            parameters: { size: '768x1024' },
        });
        expect(c.inlinePrompt?.text).toBe('A cinematic portrait of a lighthouse keeper');
        // The job's input sources are what it was made from, even for a new asset.
        expect(out.derivedFrom).toEqual([{ kind: 'asset', id: 'src-input' }]);
    });

    it('records the derivation as the role and every source once', () => {
        const out = buildSaveProducedBy({
            request: {
                jobId: 'job-1',
                intent: 'derivative_of',
                owner: 'user',
                sourceAssetIds: ['target', 'src-input'],
            },
            job,
            userId: 'u-1',
        });
        expect(out.contributions[0].role).toBe('derivative');
        expect(out.contributions[0].model.nameAtWrite).toBe('');
        expect(out.derivedFrom.map((d) => d.id)).toEqual(['target', 'src-input']);
    });

    it('records no prompt when the job carried none (an image-only video)', () => {
        const out = buildSaveProducedBy({
            request: { jobId: 'job-1', intent: 'new_asset', owner: 'shared' },
            job: { ...job, requestPayload: { imageUrl: 'https://x/y.png' } },
            userId: 'u-1',
        });
        expect(out.contributions[0].inlinePrompt).toBeUndefined();
    });
});
