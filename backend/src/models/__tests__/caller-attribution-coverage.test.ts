/**
 * Tests for caller attribution across every path that records an invocation.
 *
 * The by-caller spend view groups on `sourceService` alone, so a route that writes a
 * ledger row without one reports that spend as "Unattributed" NO MATTER what the
 * client sent. Four of the five writers did exactly that — embed, rerank, test and
 * the async job worker — which is why every embedding, rerank and generation showed
 * as anonymous while `/invoke` attributed correctly.
 *
 * These assert the wiring exists at each site rather than re-testing the header
 * parser, which `caller-attribution.test.ts` already covers.
 */

import { describe, it, expect } from 'vitest';
import { readFileSync } from 'node:fs';
import { TEST_CALLER } from '../api/routes/test-model.js';

function source(path: string): string {
    return readFileSync(new URL(`../${path}`, import.meta.url), 'utf8');
}

describe('every invocation writer captures a caller', () => {
    it.each([
        ['api/routes/embed.ts', 'embedding'],
        ['api/routes/rerank.ts', 'rerank'],
        ['api/routes/test-model.ts', 'model test'],
    ])('%s reads the caller from the request', (file) => {
        const s = source(file);
        expect(s).toContain('readCallerAttribution');
        // Spread into the record, so it reaches the ledger row rather than being read
        // and dropped.
        expect(s).toContain('...caller,');
    });

    it.each([
        'api/routes/generate-image.ts',
        'api/routes/generate-audio.ts',
        'api/routes/generate-video.ts',
        'api/routes/batch.ts',
    ])('%s hands the caller to the enqueue path', (file) => {
        const s = source(file);
        expect(s).toContain('readCallerAttribution');
        expect(s).toContain('...caller,');
    });

    it('carries the caller onto the job so the worker can attribute it', () => {
        // The submitting request's header is gone by the time the job runs, so it has
        // to be persisted rather than re-read.
        expect(source('infra/sqs-client.ts')).toContain('sourceService?: string');
        const enqueue = source('application/enqueue-job.ts');
        expect(enqueue).toContain('args.sourceService');
        expect(enqueue).toContain('args.callerContext');
    });

    it('attributes the async ledger row from the job, not the request', () => {
        const worker = source('workers/async-job-worker/run-job.ts');
        expect(worker).toContain('payload.sourceService');
        expect(worker).toContain('payload.callerContext');
    });
});

describe('the test route names itself', () => {
    it('uses a caller id that identifies the screen it serves', () => {
        // `/models/test` exists for one action, so it can say who called it — unlike
        // `/models/invoke`, which anything may call and which must stay anonymous when
        // the client says nothing.
        expect(TEST_CALLER).toBe('models-service-test');
    });

    it('lets an explicit header win over the default', () => {
        // So another client using this route is reported as itself.
        const s = source('api/routes/test-model.ts');
        expect(s).toContain('read.sourceService ?? TEST_CALLER');
    });

    it('does not give the generic invoke route a default caller', () => {
        // Defaulting there would claim a caller nobody declared, and "Unattributed" is
        // the honest word for a call that named none.
        const s = source('api/routes/invoke.ts');
        expect(s).not.toContain('?? TEST_CALLER');
        expect(s).not.toMatch(/sourceService\s*\?\?\s*'/);
    });
});
