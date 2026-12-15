/**
 * Saving a generated artifact — destination and provenance.
 *
 * The save is a tagged copy into a connector-watched bucket, not a registration
 * call: the connector worker registers the asset and the default pipelines run.
 * Registering from here would emit AssetCreated, which the shipped templates do
 * not trigger on, producing an asset with no proxy, thumbnail or embeddings.
 *
 */

import { describe, it, expect } from 'vitest';
import {
    InvalidSaveRequestError,
    assertSaveRequestCoherent,
    sanitizeFileName,
    saveDestinationKey,
    saveIntentDeclaration,
    saveObjectTags,
    s3TagValue,
    type SaveRequest,
} from '../application/save-generated.js';

const base = { tenantId: 't-1', userId: 'u-1', jobId: 'job-1', fileName: 'image-0.png' };

describe('saveDestinationKey', () => {
    it('omits the user segment for a shared save', () => {
        // The tenant owns it; the saver is attribution. A key carrying {userId}
        // would assert personal ownership of shared library content.
        const key = saveDestinationKey({ ...base, owner: 'shared' });
        expect(key).toBe('shared/t-1/generated/job-1/0-image-0.png');
        expect(key).not.toContain('u-1');
    });

    it('is tenant-then-user for a personal save', () => {
        expect(saveDestinationKey({ ...base, owner: 'user' })).toBe(
            'user/t-1/u-1/generated/job-1/0-image-0.png',
        );
    });

    it('is deterministic, which is what makes the save idempotent', () => {
        // A double-click copies the same bytes to the same key and S3 overwrites
        // with an identical object. A uuid here would make every retry a duplicate.
        const a = saveDestinationKey({ ...base, owner: 'shared' });
        const b = saveDestinationKey({ ...base, owner: 'shared' });
        expect(a).toBe(b);
    });

    it('keeps a multi-output jobs artifacts distinct', () => {
        const first = saveDestinationKey({ ...base, owner: 'shared', index: 0 });
        const second = saveDestinationKey({ ...base, owner: 'shared', index: 1 });
        expect(first).not.toBe(second);
    });
});

describe('sanitizeFileName', () => {
    it('keeps the extension, which classification reads', () => {
        expect(sanitizeFileName('clip.mp4')).toBe('clip.mp4');
    });

    it('collapses anything awkward to address', () => {
        expect(sanitizeFileName('a b/c*d.png')).toBe('a-b-c-d.png');
    });

    it('never yields an empty leaf', () => {
        expect(sanitizeFileName('///')).toBe('generated');
        expect(sanitizeFileName('   ')).toBe('generated');
    });
});

describe('saveDestinationKey — the claim is part of the destination', () => {
    const base = {
        owner: 'shared' as const,
        tenantId: 't-1',
        userId: 'u-1',
        jobId: 'job-1',
        fileName: 'image.png',
    };

    it('leaves a net-new save at the original key shape', () => {
        // Keys already written must stay addressable: changing them would make the
        // next save of an already-saved job land somewhere new and register a
        // duplicate.
        expect(saveDestinationKey({ ...base, intent: 'new_asset' })).toBe(
            'shared/t-1/generated/job-1/0-image.png',
        );
    });

    it('is unchanged when no intent is supplied at all', () => {
        expect(saveDestinationKey(base)).toBe('shared/t-1/generated/job-1/0-image.png');
    });

    it('gives each intent its own destination', () => {
        // Without this, every intent for one job resolved to ONE key, so a second
        // save with a different intent landed on a uri the core already knew and
        // resolved to no_op — while the card reported success for the FIRST save.
        const keys = new Set(
            (['new_asset', 'derivative_of', 'representation_of', 'version_of'] as const).map(
                (intent) =>
                    saveDestinationKey({
                        ...base,
                        intent,
                        sourceAssetIds: ['a-1'],
                        representationId: 'rep-9',
                    }),
            ),
        );
        expect(keys.size).toBe(4);
    });

    it('names the derivation and the target it points at', () => {
        expect(
            saveDestinationKey({ ...base, intent: 'derivative_of', sourceAssetIds: ['a-1'] }),
        ).toBe('shared/t-1/generated/job-1/derivative-a-1/0-image.png');
    });

    it('separates versions of different representations of one asset', () => {
        const first = saveDestinationKey({
            ...base,
            intent: 'version_of',
            sourceAssetIds: ['a-1'],
            representationId: 'rep-1',
        });
        const second = saveDestinationKey({
            ...base,
            intent: 'version_of',
            sourceAssetIds: ['a-1'],
            representationId: 'rep-2',
        });
        expect(first).not.toBe(second);
    });

    it('does not put the representation in a non-version key', () => {
        // Only version_of is per-representation; carrying it elsewhere would make
        // two identical representation_of saves land on different keys.
        expect(
            saveDestinationKey({
                ...base,
                intent: 'representation_of',
                sourceAssetIds: ['a-1'],
                representationId: 'rep-9',
            }),
        ).toBe('shared/t-1/generated/job-1/representation-a-1/0-image.png');
    });

    it('stays idempotent for one claim', () => {
        // The whole reason the key carries no random component: a double-click must
        // overwrite rather than mint a second asset.
        const args = { ...base, intent: 'version_of' as const, sourceAssetIds: ['a-1'], representationId: 'rep-9' };
        expect(saveDestinationKey(args)).toBe(saveDestinationKey(args));
    });

    it('ignores a target on a net-new save', () => {
        // assertSaveRequestCoherent refuses that combination; the key must not
        // quietly encode it either.
        expect(saveDestinationKey({ ...base, intent: 'new_asset', sourceAssetIds: ['a-1'] })).toBe(
            'shared/t-1/generated/job-1/0-image.png',
        );
    });
});

describe('saveObjectTags', () => {
    const ctx = { userId: 'u-1', provider: 'bedrock', modelId: 'amazon.nova-canvas-v1:0' };

    it('records the model for a net-new generation and no source', () => {
        const tags = saveObjectTags({
            request: { jobId: 'job-1', intent: 'new_asset', owner: 'shared' },
            ...ctx,
        });
        expect(tags['medialake-model-job']).toBe('job-1');
        expect(tags['medialake-model-provider']).toBe('bedrock');
        expect(tags['medialake-source-asset']).toBeUndefined();
        expect(tags['medialake-derivation']).toBeUndefined();
    });

    it('keeps every tag value inside what S3 accepts (a self-hosted #variant id)', () => {
        const tags = saveObjectTags({
            request: { jobId: 'job-3', intent: 'new_asset', owner: 'shared' },
            userId: 'u-1',
            provider: 'internal',
            modelId: 'huggingface/Comfy-Org/SeedVR2#3b',
        });
        expect(tags['medialake-model-id']).toBe('huggingface/Comfy-Org/SeedVR2_3b');
        for (const value of Object.values(tags)) {
            expect(value).toMatch(/^[\p{L}\p{N}\s+\-=._:/@]{0,256}$/u);
        }
    });

    it('leaves legal values as they are and bounds the length', () => {
        expect(s3TagValue('amazon.nova-canvas-v1:0')).toBe('amazon.nova-canvas-v1:0');
        expect(s3TagValue('a b+c=d_e/f@g')).toBe('a b+c=d_e/f@g');
        expect(s3TagValue('x'.repeat(300))).toHaveLength(256);
    });

    it('records source and derivation together for a transformation', () => {
        const tags = saveObjectTags({
            request: {
                jobId: 'job-2',
                intent: 'derivative_of',
                owner: 'shared',
                sourceAssetIds: ['a-1'],
            },
            ...ctx,
        });
        expect(tags['medialake-source-asset']).toBe('a-1');
        expect(tags['medialake-derivation']).toBe('derivative');
    });

    it('names the root in the context so the two are not conflated', () => {
        const shared = saveObjectTags({
            request: { jobId: 'j', intent: 'new_asset', owner: 'shared' },
            ...ctx,
        });
        const personal = saveObjectTags({
            request: { jobId: 'j', intent: 'new_asset', owner: 'user' },
            ...ctx,
        });
        expect(shared['medialake-context']).toBe('shared_media');
        expect(personal['medialake-context']).toBe('user_media');
    });

    it('drops empty values, which S3 rejects', () => {
        const tags = saveObjectTags({
            request: { jobId: 'j', intent: 'new_asset', owner: 'shared' },
            userId: 'u-1',
            provider: '',
            modelId: '',
        });
        expect('medialake-model-provider' in tags).toBe(false);
        expect(Object.values(tags).every((v) => v.length > 0)).toBe(true);
    });

    it('tells the core to attach a representation rather than mint an asset', () => {
        // `representation_of` claims the object IS the existing asset in another
        // container. `medialake-asset-id` is what the registration decision rule
        // reads to resolve RECONCILE-additive; the branch existed and nothing set
        // the tag, so the intent minted a second asset instead.
        const tags = saveObjectTags({
            request: {
                jobId: 'j',
                intent: 'representation_of',
                owner: 'shared',
                sourceAssetIds: ['a-1'],
            },
            ...ctx,
        });
        expect(tags['medialake-asset-id']).toBe('a-1');
    });

    it('states the attached purpose rather than relying on a core default', () => {
        // A bare type does not parse — the core's attach branches hardcoded
        // 'source' and 'derived' and 400'd on both. Stating it here also means this
        // save's classification does not move when a default does.
        const tags = saveObjectTags({
            request: {
                jobId: 'j',
                intent: 'representation_of',
                owner: 'shared',
                sourceAssetIds: ['a-1'],
            },
            ...ctx,
        });
        expect(tags['medialake-representation-purpose']).toBe('master/mezzanine');
    });

    it('does not claim a purpose for the other intents', () => {
        // new_asset and derivative_of mint their own asset, where source/original is
        // correct and is what the mint path already defaults to.
        for (const intent of ['new_asset', 'derivative_of'] as const) {
            const tags = saveObjectTags({
                request: {
                    jobId: 'j',
                    intent,
                    owner: 'shared',
                    ...(intent === 'new_asset' ? {} : { sourceAssetIds: ['a-1'] }),
                },
                ...ctx,
            });
            expect('medialake-representation-purpose' in tags).toBe(false);
        }
    });

    it('does NOT tell the core to attach for a derivative', () => {
        // A derivative wants a new asset with a DERIVED_FROM link. This tag would
        // fold it into the source as one more representation, quietly losing the
        // fact that the content was altered.
        const tags = saveObjectTags({
            request: {
                jobId: 'j',
                intent: 'derivative_of',
                owner: 'shared',
                sourceAssetIds: ['a-1'],
            },
            ...ctx,
        });
        expect('medialake-asset-id' in tags).toBe(false);
    });

    it('declares a version as the write\'s intent, naming both halves', () => {
        // Versions are per-representation, and object tags no longer link versions
        //: the save declares the intent instead.
        expect(
            saveIntentDeclaration({
                intent: 'version_of',
                sourceAssetIds: ['a-1'],
                representationId: 'rep-9',
            }),
        ).toEqual({ intent: 'version_of', assetId: 'a-1', representationId: 'rep-9' });
        const tags = saveObjectTags({
            request: {
                jobId: 'j',
                intent: 'version_of',
                owner: 'shared',
                sourceAssetIds: ['a-1'],
                representationId: 'rep-9',
            },
            ...ctx,
        });
        expect('medialake-version-of' in tags).toBe(false);
    });

    it('declares no version without a representation or for the other intents', () => {
        expect(
            saveIntentDeclaration({ intent: 'version_of', sourceAssetIds: ['a-1'] }),
        ).toBeUndefined();
        for (const intent of ['new_asset', 'derivative_of', 'representation_of'] as const) {
            expect(
                saveIntentDeclaration({ intent, sourceAssetIds: ['a-1'], representationId: 'rep-9' }),
            ).toBeUndefined();
        }
    });

    it('stays within the S3 ten-tag limit', () => {
        // version_of is still the widest set: the five common tags plus source,
        // derivation and the version claim.
        const tags = saveObjectTags({
            request: {
                jobId: 'j',
                intent: 'version_of',
                owner: 'shared',
                sourceAssetIds: ['a-1'],
                representationId: 'rep-9',
            },
            ...ctx,
        });
        expect(Object.keys(tags).length).toBeLessThanOrEqual(10);
    });
});

describe('assertSaveRequestCoherent', () => {
    const ok = (r: SaveRequest) => expect(() => assertSaveRequestCoherent(r)).not.toThrow();

    it('accepts a net-new save', () => {
        ok({ jobId: 'j', intent: 'new_asset', owner: 'shared' });
    });

    it('rejects a source on a net-new save', () => {
        // Silently ignoring it would lose the link the caller clearly intended.
        expect(() =>
            assertSaveRequestCoherent({
                jobId: 'j',
                intent: 'new_asset',
                owner: 'shared',
                sourceAssetIds: ['a-1'],
            }),
        ).toThrow(InvalidSaveRequestError);
    });

    it('requires a source for every linking intent', () => {
        for (const intent of ['derivative_of', 'representation_of', 'version_of'] as const) {
            expect(() =>
                assertSaveRequestCoherent({ jobId: 'j', intent, owner: 'shared' }),
            ).toThrow(/requires sourceAssetIds/);
        }
    });

    it('requires a representation for a version save', () => {
        // Versions are per-representation, so "a new version of the asset" is not a
        // well-formed instruction.
        expect(() =>
            assertSaveRequestCoherent({
                jobId: 'j',
                intent: 'version_of',
                owner: 'shared',
                sourceAssetIds: ['a-1'],
            }),
        ).toThrow(/versions are per-representation/);
    });

    it('checks before anything is copied', () => {
        // A save that landed bytes and then failed to link them would leave an
        // unattached asset that looks deliberate — harder to notice than a refusal.
        ok({
            jobId: 'j',
            intent: 'version_of',
            owner: 'user',
            sourceAssetIds: ['a-1'],
            representationId: 'rep-1',
        });
    });
});

/**
 * Several sources for one save.
 *
 * A derivative legitimately has more than one — a composite of two images, or a
 * prompt built by describing three — and each earns its own DERIVED_FROM edge.
 * The single-target intents do not: both claim the object IS, or extends, one
 * specific asset.
 */
describe('several source assets', () => {
    const shared = { ...base, owner: 'shared' as const };

    it('keeps the single-source key byte-identical', () => {
        // The shipped key shape. Changing it would make the next save of an
        // already-saved job land on a new key and register a duplicate.
        expect(
            saveDestinationKey({ ...shared, intent: 'derivative_of', sourceAssetIds: ['a-1'] }),
        ).toBe('shared/t-1/generated/job-1/derivative-a-1/0-image-0.png');
    });

    it('gives a two-source derivative its own key', () => {
        const one = saveDestinationKey({
            ...shared,
            intent: 'derivative_of',
            sourceAssetIds: ['a-1'],
        });
        const two = saveDestinationKey({
            ...shared,
            intent: 'derivative_of',
            sourceAssetIds: ['a-1', 'a-2'],
        });
        expect(two).not.toBe(one);
        // The primary source still names the segment, so the key stays readable.
        expect(two).toContain('derivative-a-1');
        expect(two).toContain('and1-');
    });

    it('keys a source set independently of the order it was listed in', () => {
        // The caller's order chooses the primary source, not the identity of the
        // set — so a differently-ordered repeat must not mint a second asset.
        const forward = saveDestinationKey({
            ...shared,
            intent: 'derivative_of',
            sourceAssetIds: ['a-1', 'a-2', 'a-3'],
        });
        const shuffled = saveDestinationKey({
            ...shared,
            intent: 'derivative_of',
            sourceAssetIds: ['a-1', 'a-3', 'a-2'],
        });
        expect(shuffled).toBe(forward);
    });

    it('separates two different source sets that share a primary', () => {
        // The failure this guards: spelling every id out overruns the 120-char
        // filename ceiling at four sources and truncates, so two different sets
        // would collide on one key.
        const a = saveDestinationKey({
            ...shared,
            intent: 'derivative_of',
            sourceAssetIds: ['a-1', 'a-2'],
        });
        const b = saveDestinationKey({
            ...shared,
            intent: 'derivative_of',
            sourceAssetIds: ['a-1', 'a-3'],
        });
        expect(a).not.toBe(b);
    });

    it('records every source in the one tag, space-separated', () => {
        const tags = saveObjectTags({
            request: {
                jobId: 'job-1',
                intent: 'derivative_of',
                owner: 'shared',
                sourceAssetIds: ['a-1', 'a-2', 'a-3'],
            },
            userId: 'u-1',
            provider: 'bedrock',
            modelId: 'm-1',
        });
        expect(tags['medialake-source-asset']).toBe('a-1 a-2 a-3');
        expect(tags['medialake-derivation']).toBe('derivative');
    });

    it('uses a tag value S3 will accept', () => {
        // An S3 tag value admits only letters, numbers, spaces and + - = . _ : / @
        // and caps at 256 characters. The graph layer's `|` multivalue framing is
        // NOT legal here, and a copy carrying it is rejected outright.
        const eight = Array.from({ length: 8 }, (_, i) => `01a060b3225f_c474cec1265${i}`);
        const tags = saveObjectTags({
            request: {
                jobId: 'job-1',
                intent: 'derivative_of',
                owner: 'shared',
                sourceAssetIds: eight,
            },
            userId: 'u-1',
            provider: 'bedrock',
            modelId: 'm-1',
        });
        const value = tags['medialake-source-asset'];
        expect(value).not.toContain('|');
        expect(value.length).toBeLessThanOrEqual(256);
        expect(value).toMatch(/^[a-zA-Z0-9 +=._:/@-]+$/);
    });

    it('names the primary source in a single-target claim', () => {
        // representation_of folds the object into ONE asset, so the tag the core
        // reads must name exactly that asset.
        const tags = saveObjectTags({
            request: {
                jobId: 'job-1',
                intent: 'representation_of',
                owner: 'shared',
                sourceAssetIds: ['a-1'],
            },
            userId: 'u-1',
            provider: 'bedrock',
            modelId: 'm-1',
        });
        expect(tags['medialake-asset-id']).toBe('a-1');
    });

    it('accepts several sources for a derivative', () => {
        expect(() =>
            assertSaveRequestCoherent({
                jobId: 'j',
                intent: 'derivative_of',
                owner: 'shared',
                sourceAssetIds: ['a-1', 'a-2'],
            }),
        ).not.toThrow();
    });

    it.each(['representation_of', 'version_of'] as const)(
        'refuses several sources for %s',
        (intent) => {
            // Picking the first silently would attach the artifact to an asset the
            // caller did not choose.
            expect(() =>
                assertSaveRequestCoherent({
                    jobId: 'j',
                    intent,
                    owner: 'shared',
                    sourceAssetIds: ['a-1', 'a-2'],
                    representationId: 'rep-9',
                }),
            ).toThrow(InvalidSaveRequestError);
        },
    );

    it('refuses a repeated source', () => {
        // The same asset twice is one source, and would otherwise earn a second
        // identical DERIVED_FROM edge.
        expect(() =>
            assertSaveRequestCoherent({
                jobId: 'j',
                intent: 'derivative_of',
                owner: 'shared',
                sourceAssetIds: ['a-1', 'a-1'],
            }),
        ).toThrow(/must not repeat/);
    });

    it('still refuses a source on a net-new save', () => {
        expect(() =>
            assertSaveRequestCoherent({
                jobId: 'j',
                intent: 'new_asset',
                owner: 'shared',
                sourceAssetIds: ['a-1'],
            } as SaveRequest),
        ).toThrow(InvalidSaveRequestError);
    });
});
