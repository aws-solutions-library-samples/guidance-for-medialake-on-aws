/**
 * Tests for self-hosted image models in the catalog.
 *
 * What matters most is identity: the row's `providerModelId` is the Model's, which names
 * neither the commit nor the Deployment, so an upgrade or another Deployment changes the
 * row's `selfHosted` facts while tenant policies, aliases and pipeline references that name
 * the model keep resolving.
 */

import { describe, expect, it } from 'vitest';

import { deriveCapabilities } from '../../domain/catalog-resolver.js';
import {
    catalogRow,
    parseModelDescriptor,
    RuntimeDescriptorError,
} from '../../infra/runtime-descriptors.js';
import {
    imageEntryFromRuntime,
    syncInternalImageModels,
} from '../../workers/catalog-sync/sync-internal-image.js';
import { fixtureView, modelItem } from '../infra/runtime-fixture.js';

const REPO = 'black-forest-labs/FLUX.1-schnell';
const PMID = `huggingface/${REPO}#default`;
const OLD = '741f7c3ce8b383c54771c7003378a50191e9efe9';
const NEW = 'b'.repeat(40);

function hubRow(revision = OLD, edit: (catalog: Record<string, unknown>) => void = () => {}) {
    const view = fixtureView((fx) => {
        const model = modelItem(fx);
        model.provider_model_id = PMID;
        model.source_key = `hf:${REPO}#default`;
        model.desired_version = revision;
        const descriptor = model.descriptor as Record<string, unknown>;
        descriptor.provider_model_id = PMID;
        descriptor.source_key = `hf:${REPO}#default`;
        descriptor.desired_version = revision;
        descriptor.capability = 'image';
        const catalog = descriptor.catalog as Record<string, unknown>;
        catalog.display_name = 'FLUX.1 [schnell]';
        catalog.speech = null;
        catalog.trust = 'reviewed';
        catalog.trust_evidence = null;
        catalog.source = {
            type: 'huggingface',
            repo: REPO,
            revision,
            variant: 'default',
            profile: 'diffusers-async',
            admin_import: false,
            gated: true,
        };
        edit(catalog);
    });
    return catalogRow(view, 'home');
}

describe('imageEntryFromRuntime', () => {
    it('publishes an installed Hub image model with its provenance', () => {
        const entry = imageEntryFromRuntime(hubRow());
        expect(entry).toMatchObject({
            modelId: PMID,
            displayName: 'FLUX.1 [schnell]',
            version: OLD,
            selfHosted: {
                version: OLD,
                trust: 'reviewed',
                trustEvidence: null,
                locations: ['home'],
                profile: 'diffusers-async',
                huggingface: {
                    repo: REPO,
                    revision: OLD,
                    variant: 'default',
                    adminImport: false,
                    gated: true,
                },
            },
        });
    });

    it('keeps the same model ID across an upgrade; only the facts move', () => {
        const before = imageEntryFromRuntime(hubRow(OLD))!;
        const after = imageEntryFromRuntime(
            hubRow(NEW, (c) => {
                c.trust = 'tested';
                c.trust_evidence = { test_set: 'text-to-image@1' };
            }),
        )!;
        expect(after.modelId).toBe(before.modelId);
        expect(after.selfHosted).toMatchObject({
            version: NEW,
            trust: 'tested',
            trustEvidence: { test_set: 'text-to-image@1' },
            huggingface: { revision: NEW },
        });
    });

    it('skips a model that is not an image model', () => {
        expect(imageEntryFromRuntime(catalogRow(fixtureView(), 'home'))).toBeNull();
    });

    it('refuses a descriptor that names another commit than the Model serves', () => {
        const row = hubRow(OLD, (c) => {
            (c.source as Record<string, unknown>).revision = NEW;
        });
        expect(imageEntryFromRuntime(row)).toBeNull();
    });
});

describe('syncInternalImageModels', () => {
    it('writes one internal row that the resolver files under image', () => {
        const [row] = syncInternalImageModels('t-1', [imageEntryFromRuntime(hubRow())!]);
        expect(row).toMatchObject({
            providerId: 'internal',
            tenantId: 't-1',
            providerModelId: PMID,
            providerName: 'Hugging Face (self-hosted)',
            transport: 'internal-sagemaker',
            selfHosted: { version: OLD },
        });
        expect(deriveCapabilities(row!)).toContain('image');
    });

    it('writes nothing when nothing is installed', () => {
        expect(syncInternalImageModels('t-1', [])).toEqual([]);
    });
});

describe('the descriptor parser', () => {
    /** The fixture's stored descriptor with an admin-import Hub source block. */
    function base(): Record<string, unknown> {
        let raw: Record<string, unknown> = {};
        fixtureView((fx) => {
            raw = structuredClone(modelItem(fx).descriptor as Record<string, unknown>);
        });
        (raw.catalog as Record<string, unknown>).source = {
            type: 'huggingface',
            repo: REPO,
            revision: OLD,
            variant: 'default',
            profile: 'diffusers-async',
            admin_import: true,
            gated: false,
        };
        return raw;
    }

    it('reads the Hub source block', () => {
        const parsed = parseModelDescriptor(base());
        expect(parsed.catalog.source).toEqual({
            type: 'huggingface',
            repo: REPO,
            revision: OLD,
            variant: 'default',
            profile: 'diffusers-async',
            adminImport: true,
            gated: false,
        });
    });

    it('reads a package descriptor without a source', () => {
        const raw = base();
        delete (raw.catalog as Record<string, unknown>).source;
        expect(parseModelDescriptor(raw).catalog.source).toBeNull();
    });

    it('refuses a source that does not pin a full commit', () => {
        const raw = base();
        ((raw.catalog as Record<string, unknown>).source as Record<string, unknown>).revision =
            'main';
        expect(() => parseModelDescriptor(raw)).toThrow(RuntimeDescriptorError);
    });
});
