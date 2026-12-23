/**
 * A catalog change re-checks the aliases it touched and names what became cannot_run.
 */
import { describe, expect, it, vi } from 'vitest';
import type { Alias } from '../../domain/models.js';
import {
    recheckAliasesAfterSync,
    type AliasFitChangedEvent,
} from '../../workers/catalog-sync/alias-recheck.js';

vi.mock('@aws-lambda-powertools/logger', () => ({ Logger: class { info() {} warn() {} error() {} } }));

const alias = {
    aliasId: 'default-vision',
    displayName: 'Default vision model',
    createdBy: 'u-admin',
    routes: [{ target: { providerId: 'bedrock', providerModelId: 'gone' }, enabled: true }],
} as unknown as Alias;

describe('recheckAliasesAfterSync', () => {
    it('publishes AliasFitChanged with the failing followers and their owners', async () => {
        const publish = vi.fn(async (_event: AliasFitChangedEvent) => undefined);
        const published = await recheckAliasesAfterSync('t-1', new Set(['gone']), {
            touched: async () => [alias],
            check: async () => ({
                checkedAt: '2026-01-01T00:00:00Z',
                followers: 2,
                checked: 2,
                unchecked: 0,
                cannotRun: 1,
                verdicts: [
                    { kind: 'prompt', promptId: 'p-1', promptVersion: '1.0.0', routes: [{ providerId: 'bedrock', providerModelId: 'gone', verdict: 'cannot_run', reason: 'removed', adaptations: [] }] },
                    { kind: 'binding', promptId: 'p-2', pipelineId: 'pipe', nodeId: 'n', routes: [{ providerId: 'bedrock', providerModelId: 'gone', verdict: 'works', adaptations: [] }] },
                ],
            }),
            followers: async () => ({ prompts: [{ promptId: 'p-1', owner: 'u-prompt' }, { promptId: 'p-2', owner: 'u-other' }], bindings: [] }),
            publish,
        });
        expect(published).toBe(1);
        const event = publish.mock.calls[0]![0];
        expect(event).toMatchObject({
            detailType: 'AliasFitChanged',
            tenantId: 't-1',
            aliasId: 'default-vision',
            changedModels: ['gone'],
            cannotRun: [{ kind: 'prompt', promptId: 'p-1', reason: 'bedrock/gone: removed' }],
        });
        expect([...event.ownerUserIds].sort()).toEqual(['u-admin', 'u-prompt']);
    });

    it('publishes nothing when every follower still runs or nothing changed', async () => {
        const publish = vi.fn(async () => undefined);
        expect(await recheckAliasesAfterSync('t-1', new Set(), { publish })).toBe(0);
        const n = await recheckAliasesAfterSync('t-1', new Set(['m']), {
            touched: async () => [alias],
            check: async () => ({ checkedAt: 'x', followers: 1, checked: 1, unchecked: 0, cannotRun: 0, verdicts: [] }),
            followers: async () => ({ prompts: [], bindings: [] }),
            publish,
        });
        expect(n).toBe(0);
        expect(publish).not.toHaveBeenCalled();
    });
});
