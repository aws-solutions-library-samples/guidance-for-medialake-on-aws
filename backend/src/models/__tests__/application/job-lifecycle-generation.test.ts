/**
 * The ModelInvoked a generation job announces names its model as the catalog does.
 */
import { beforeEach, describe, expect, it, vi } from 'vitest';

const published: Record<string, unknown>[] = [];
const getProviderModel = vi.fn();

vi.mock('../../infra/event-publisher.js', () => ({
    publishEvent: vi.fn(async (event: Record<string, unknown>) => {
        published.push(event);
    }),
}));
vi.mock('../../infra/catalog-repository.js', () => ({
    getProviderModel: (...args: unknown[]) => getProviderModel(...args),
}));
vi.mock('@aws-lambda-powertools/logger', () => ({
    Logger: class {
        warn = vi.fn();
        error = vi.fn();
        info = vi.fn();
        debug = vi.fn();
    },
}));

const { announceJobSuccess } = await import('../../application/job-lifecycle.js');

const job = {
    tenantId: 't-1',
    jobId: 'job-1',
    invocationType: 'image_generation' as const,
    logicalModelId: 'fal/fal-ai/flux-1/schnell',
    provider: 'fal',
    providerModelId: 'fal-ai/flux-1/schnell',
    region: 'us-east-1',
    aliasId: null,
    routeIndex: null,
};

function invoked(): Record<string, any> {
    const event = published.find((e) => e.detailType === 'ModelInvoked') as Record<string, any>;
    return event;
}

beforeEach(() => {
    published.length = 0;
    getProviderModel.mockReset();
});

describe('announceJobSuccess — the generation snapshot', () => {
    it('labels the model with its catalog name', async () => {
        getProviderModel.mockResolvedValue({ modelName: 'FLUX.1 [schnell]' });
        await announceJobSuccess(job, { publishInvoked: true });
        expect(getProviderModel).toHaveBeenCalledWith('t-1', 'fal', 'fal-ai/flux-1/schnell');
        expect(invoked().generation.model).toMatchObject({
            coordinate: 'fal/fal-ai/flux-1/schnell',
            nameAtWrite: 'FLUX.1 [schnell]',
        });
    });

    it('still announces when the catalog cannot be read', async () => {
        getProviderModel.mockRejectedValue(new Error('throttled'));
        await announceJobSuccess(job, { publishInvoked: true });
        expect(invoked().generation.model.nameAtWrite).toBe('');
    });
});
