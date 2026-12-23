/**
 * Tests for GET /models/health.
 *
 * This endpoint is what lets the models domain appear on the platform health page at
 * all. The composer runs a SigV4 self-test against `GET /{domain}/health`, so a domain
 * that cannot answer scores as failing forever — which is why the domain could not
 * simply be added to `OBSERVABILITY_DOMAINS` without this existing first.
 *
 */

import { describe, it, expect, vi, beforeEach } from 'vitest';

const mockGetModelPolicy = vi.fn();
const mockGetJob = vi.fn();

vi.mock('../../infra/catalog-repository.js', () => ({
    getModelPolicy: (...a: unknown[]) => mockGetModelPolicy(...a),
}));

vi.mock('../../infra/invocation-repository.js', () => ({
    getJob: (...a: unknown[]) => mockGetJob(...a),
}));

const { health } = await import('../../api/routes/health.js');

const ctx = { tenantId: 't-1', userId: 'u-1', correlationId: 'c-1' } as never;

function body(result: { body: string }) {
    return JSON.parse(result.body).data as {
        domain: string;
        band: string;
        checks: { id: string; band: string; detail?: string }[];
    };
}

beforeEach(() => {
    vi.clearAllMocks();
    mockGetModelPolicy.mockResolvedValue(null);
    mockGetJob.mockResolvedValue(null);
});

describe('GET /models/health', () => {
    it('reports healthy when its dependencies answer', async () => {
        const result = await health({} as never, ctx, {});
        const d = body(result);

        expect(result.statusCode).toBe(200);
        expect(d.domain).toBe('models');
        expect(d.band).toBe('healthy');
        expect(d.checks.map((c) => c.id)).toEqual([
            'models-catalog-table',
            'models-invocations-table',
        ]);
    });

    it('treats a miss as healthy, because the read completed', async () => {
        // The probe asserts reachability and permission, not content. Requiring a hit
        // would make an empty deployment look broken.
        mockGetJob.mockResolvedValue(null);
        expect(body(await health({} as never, ctx, {})).band).toBe('healthy');
    });

    it('reports error when the catalog cannot be read', async () => {
        // Without the catalog no model reference resolves, so nothing here can be
        // invoked — that is not a degradation, it is an outage for this domain.
        mockGetModelPolicy.mockRejectedValue(new Error('AccessDeniedException'));

        const d = body(await health({} as never, ctx, {}));
        expect(d.band).toBe('error');
        expect(d.checks.find((c) => c.id === 'models-catalog-table')?.band).toBe('error');
    });

    it('reports error when the invocations table cannot be read', async () => {
        // Holds usage records AND async job state, so losing it strands every queued
        // job as well as losing cost attribution.
        mockGetJob.mockRejectedValue(new Error('ResourceNotFoundException'));
        expect(body(await health({} as never, ctx, {})).band).toBe('error');
    });

    it('rolls up to the WORST check, not an average', async () => {
        // One failing dependency means the domain cannot serve; averaging would hide it.
        mockGetJob.mockRejectedValue(new Error('down'));

        const d = body(await health({} as never, ctx, {}));
        expect(d.checks.find((c) => c.id === 'models-catalog-table')?.band).toBe('healthy');
        expect(d.band).toBe('error');
    });

    it('carries the failure message but not a stack', async () => {
        // Rendered in an operator console, where a stack is noise.
        mockGetJob.mockRejectedValue(new Error('ProvisionedThroughputExceeded'));

        const detail = body(await health({} as never, ctx, {})).checks.find(
            (c) => c.id === 'models-invocations-table',
        )?.detail;
        expect(detail).toBe('ProvisionedThroughputExceeded');
        expect(detail).not.toMatch(/at .*\.ts:/);
    });

    it('does not fail the probe when a dependency is slow but answers', async () => {
        mockGetModelPolicy.mockImplementation(
            () => new Promise((resolve) => setTimeout(() => resolve(null), 60)),
        );

        const d = body(await health({} as never, ctx, {}));
        expect(d.band).toBe('healthy');
        expect(
            d.checks.find((c) => c.id === 'models-catalog-table') as unknown as {
                latencyMs: number;
            },
        ).toHaveProperty('latencyMs');
    });
});
