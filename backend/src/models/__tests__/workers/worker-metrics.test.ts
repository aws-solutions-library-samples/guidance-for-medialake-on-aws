/**
 * Models worker metrics reach CloudWatch, under the Models namespace.
 *
 * Runs a real worker handler with the real Powertools `Metrics` and the real shared
 * `backgroundMiddleware`, and reads the EMF line from stdout. Before the middleware
 * flushed, `addMetric` only buffered and this line was never written.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const mockQueryDue = vi.fn();

vi.mock('../../infra/invocation-repository.js', () => ({
    queryDueJobs: (...a: unknown[]) => mockQueryDue(...a),
    markFailed: vi.fn(),
    JobTransitionError: class extends Error {},
}));
vi.mock('../../infra/event-publisher.js', () => ({ publishEvent: vi.fn() }));

const { handler: middyHandler } = await import('../../workers/async-job-sweeper/index.js');
// The middy-wrapped handler takes `{ signal }` as its third argument, not a callback.
const handler = (
    event: Parameters<typeof middyHandler>[0],
    context: Parameters<typeof middyHandler>[1],
    _callback?: unknown,
) => middyHandler(event, context, { signal: new AbortController().signal });
const { MODELS_METRICS_NAMESPACE } = await import('../../infra/metrics.js');

let written: string[];
beforeEach(() => {
    written = [];
    vi.spyOn(process.stdout, 'write').mockImplementation(((chunk: unknown) => {
        written.push(String(chunk));
        return true;
    }) as never);
    mockQueryDue.mockResolvedValue({ jobs: [], leasedSkipped: 0 });
});
afterEach(() => vi.restoreAllMocks());

function emfRecords(): Record<string, unknown>[] {
    return written
        .flatMap((chunk) => chunk.split('\n'))
        .filter((line) => line.includes('"_aws"'))
        .map((line) => JSON.parse(line) as Record<string, unknown>);
}

describe('Models worker metrics', () => {
    it('uses the MediaLake/Models namespace', () => {
        expect(MODELS_METRICS_NAMESPACE).toBe('MediaLake/Models');
    });

    it('emits one EMF record per invocation with the recorded metric', async () => {
        await handler({} as never, {} as never, () => undefined);

        const records = emfRecords();
        expect(records).toHaveLength(1);
        const aws = records[0]._aws as {
            CloudWatchMetrics: { Namespace: string; Metrics: { Name: string }[] }[];
        };
        expect(aws.CloudWatchMetrics[0].Namespace).toBe('MediaLake/Models');
        expect(aws.CloudWatchMetrics[0].Metrics.map((m) => m.Name)).toContain('StaleJobsFound');
        expect(records[0].StaleJobsFound).toBe(0);
        expect(records[0].service).toBe('models-async-job-sweeper');
    });

    it('surfaces the handler error unchanged through the real middleware', async () => {
        mockQueryDue.mockRejectedValue(new Error('query failed'));

        await expect(handler({} as never, {} as never, () => undefined)).rejects.toThrow(
            'query failed',
        );
        // The sweeper fails before recording anything, so the flush has nothing to
        // write; what matters is that the caller sees the handler's own error.
        expect(emfRecords()).toHaveLength(0);
    });
});
