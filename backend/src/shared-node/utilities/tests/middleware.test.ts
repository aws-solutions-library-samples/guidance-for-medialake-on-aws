/**
 * Tests for the metrics flush in the shared Middy middleware.
 *
 * Powertools `Metrics.addMetric` only buffers. Neither middleware flushed, so every
 * metric a handler recorded was dropped. The flush must run on success and on error,
 * and must never replace the handler's own error.
 */

import { describe, it, expect, vi } from 'vitest';
import middy from '@middy/core';
import { apiMiddleware, backgroundMiddleware, flushMetrics } from '../src/middleware.js';

function fakeMetrics(stored = true) {
    return {
        addMetric: vi.fn(),
        publishStoredMetrics: vi.fn(),
        hasStoredMetrics: vi.fn(() => stored),
    };
}

const context = {} as never;

describe('backgroundMiddleware metrics flush', () => {
    it('publishes stored metrics after a successful invocation', async () => {
        const metrics = fakeMetrics();
        const handler = middy(async () => 'ok').use(backgroundMiddleware({ metrics }));

        await expect(handler({}, context)).resolves.toBe('ok');
        expect(metrics.publishStoredMetrics).toHaveBeenCalledTimes(1);
    });

    it('publishes stored metrics when the handler throws, and rethrows the handler error', async () => {
        const metrics = fakeMetrics();
        const handler = middy(async () => {
            throw new Error('handler failed');
        }).use(backgroundMiddleware({ metrics }));

        await expect(handler({}, context)).rejects.toThrow('handler failed');
        expect(metrics.publishStoredMetrics).toHaveBeenCalledTimes(1);
    });

    it('does not mask the handler error when the flush itself throws', async () => {
        const metrics = fakeMetrics();
        metrics.publishStoredMetrics.mockImplementation(() => {
            throw new Error('dimension collision');
        });
        const logger = { appendKeys: vi.fn(), warn: vi.fn() };
        const handler = middy(async () => {
            throw new Error('handler failed');
        }).use(backgroundMiddleware({ metrics, logger }));

        await expect(handler({}, context)).rejects.toThrow('handler failed');
        expect(logger.warn).toHaveBeenCalledWith(
            'Failed to publish stored metrics',
            expect.objectContaining({ error: 'dimension collision' }),
        );
    });

    it('does not fail a successful invocation when the flush throws', async () => {
        const metrics = fakeMetrics();
        metrics.publishStoredMetrics.mockImplementation(() => {
            throw new Error('boom');
        });
        const handler = middy(async () => ({ batchItemFailures: [] })).use(
            backgroundMiddleware({ metrics }),
        );

        await expect(handler({}, context)).resolves.toEqual({ batchItemFailures: [] });
    });

    it('skips the flush when nothing is buffered', async () => {
        const metrics = fakeMetrics(false);
        const handler = middy(async () => 'ok').use(backgroundMiddleware({ metrics }));

        await handler({}, context);

        expect(metrics.publishStoredMetrics).not.toHaveBeenCalled();
    });
});

describe('apiMiddleware metrics flush', () => {
    const event = { headers: {}, requestContext: {} };

    it('publishes after a response and on error', async () => {
        const ok = fakeMetrics();
        await middy(async () => ({ statusCode: 200, body: '', headers: {} }))
            .use(apiMiddleware({ metrics: ok }))(event as never, context);
        expect(ok.publishStoredMetrics).toHaveBeenCalledTimes(1);

        const failing = fakeMetrics();
        await expect(
            middy(async () => {
                throw new Error('route failed');
            }).use(apiMiddleware({ metrics: failing }))(event as never, context),
        ).rejects.toThrow('route failed');
        expect(failing.publishStoredMetrics).toHaveBeenCalledTimes(1);
    });
});

describe('flushMetrics', () => {
    it('tolerates a metrics object without publishStoredMetrics', () => {
        expect(() => flushMetrics({ addMetric: vi.fn() })).not.toThrow();
        expect(() => flushMetrics(undefined)).not.toThrow();
    });

    it('flushes when the object cannot report whether metrics are stored', () => {
        const metrics = { addMetric: vi.fn(), publishStoredMetrics: vi.fn() };
        flushMetrics(metrics);
        expect(metrics.publishStoredMetrics).toHaveBeenCalledTimes(1);
    });
});
