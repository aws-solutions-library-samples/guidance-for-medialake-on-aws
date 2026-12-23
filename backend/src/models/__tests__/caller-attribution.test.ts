/**
 * Tests for caller attribution on model invocations.
 *
 * The route always received `X-Source-Service` — the node middleware sends
 * `pipeline-node`, and integration-client.ts documents it as "the only signal
 * for which service is calling" — but threw it away. That omission is the whole
 * reason agent and pipeline-node spend could not be attributed, so these tests
 * pin that the caller is read, normalised, and safe to persist.
 *
 */

import { describe, it, expect } from 'vitest';
import { readCallerAttribution } from '../api/routes/invoke.js';

describe('readCallerAttribution', () => {
    describe('source service', () => {
        it('reads X-Source-Service', () => {
            const caller = readCallerAttribution({ 'X-Source-Service': 'agents-runtime' }, {});
            expect(caller.sourceService).toBe('agents-runtime');
        });

        it('is case-insensitive about the header name', () => {
            // API Gateway does not guarantee header casing.
            expect(
                readCallerAttribution({ 'x-source-service': 'pipeline-node' }, {}).sourceService,
            ).toBe('pipeline-node');
            expect(
                readCallerAttribution({ 'X-SOURCE-SERVICE': 'pipeline-node' }, {}).sourceService,
            ).toBe('pipeline-node');
        });

        it('is undefined when absent, so existing callers keep working', () => {
            expect(readCallerAttribution({}, {}).sourceService).toBeUndefined();
            expect(readCallerAttribution(undefined, {}).sourceService).toBeUndefined();
        });

        it('treats an empty header as absent rather than as an empty service', () => {
            expect(readCallerAttribution({ 'X-Source-Service': '' }, {}).sourceService).toBeUndefined();
        });

        it('caps the length, since it lands in a DynamoDB item', () => {
            const caller = readCallerAttribution({ 'X-Source-Service': 'a'.repeat(500) }, {});
            expect(caller.sourceService).toHaveLength(128);
        });
    });

    describe('caller context', () => {
        it('reads the entity ids a domain needs to attribute its own spend', () => {
            const caller = readCallerAttribution(
                { 'X-Source-Service': 'agents-runtime' },
                { callerContext: { agentId: 'a-1', sessionId: 's-1', turnId: '3' } },
            );
            expect(caller.callerContext).toEqual({
                agentId: 'a-1',
                sessionId: 's-1',
                turnId: '3',
            });
        });

        it('reads pipeline ids, so node spend is attributable by the same path', () => {
            const caller = readCallerAttribution(
                { 'X-Source-Service': 'pipeline-node' },
                {
                    callerContext: {
                        pipelineId: 'p-1',
                        nodeId: 'n-1',
                        executionId: 'e-1',
                        nodeRunId: 'r-1',
                    },
                },
            );
            expect(caller.callerContext).toEqual({
                pipelineId: 'p-1',
                nodeId: 'n-1',
                executionId: 'e-1',
                // The step-level id: lets a per-step cost view join a ledger row
                // to the node run that produced the output.
                nodeRunId: 'r-1',
            });
        });

        it('drops unknown keys rather than storing them', () => {
            // An unrecognised key cannot be projected by the conformed cost
            // views, so keeping it would imply attribution no query can honour.
            const caller = readCallerAttribution(
                {},
                { callerContext: { agentId: 'a-1', somethingElse: 'x', tenantId: 'sneaky' } },
            );
            expect(caller.callerContext).toEqual({ agentId: 'a-1' });
        });

        it('coerces numbers, because a turn counter is naturally numeric', () => {
            const caller = readCallerAttribution({}, { callerContext: { turnId: 3 } });
            expect(caller.callerContext).toEqual({ turnId: '3' });
        });

        it('caps value length', () => {
            const caller = readCallerAttribution(
                {},
                { callerContext: { sessionId: 's'.repeat(1000) } },
            );
            expect(caller.callerContext?.sessionId).toHaveLength(256);
        });

        it('ignores empty values', () => {
            const caller = readCallerAttribution(
                {},
                { callerContext: { agentId: '', sessionId: 's-1' } },
            );
            expect(caller.callerContext).toEqual({ sessionId: 's-1' });
        });

        it('is undefined when nothing usable was sent', () => {
            expect(readCallerAttribution({}, {}).callerContext).toBeUndefined();
            expect(readCallerAttribution({}, { callerContext: {} }).callerContext).toBeUndefined();
            expect(
                readCallerAttribution({}, { callerContext: { nope: 'x' } }).callerContext,
            ).toBeUndefined();
        });

        it('ignores a non-object callerContext instead of throwing', () => {
            // A malformed field must not fail the invocation — the model call is
            // the product; attribution is bookkeeping.
            for (const value of ['string', 42, null, [], true]) {
                expect(
                    readCallerAttribution({}, { callerContext: value }).callerContext,
                ).toBeUndefined();
            }
        });

        it('ignores nested objects, which cannot be projected as a column', () => {
            const caller = readCallerAttribution(
                {},
                { callerContext: { agentId: 'a-1', sessionId: { deep: 'no' } } },
            );
            expect(caller.callerContext).toEqual({ agentId: 'a-1' });
        });
    });

    describe('unattributed calls', () => {
        it('returns an empty attribution, which spreads to nothing', () => {
            // Spreading `{}` onto the record and event leaves both unchanged, so
            // a caller that sends neither field behaves exactly as before.
            const caller = readCallerAttribution({}, {});
            expect({ existing: 1, ...caller }).toEqual({
                existing: 1,
                sourceService: undefined,
                callerContext: undefined,
            });
        });
    });
});

describe('rootExecutionId', () => {
    it('is kept, so the per-run cap can count against the root run', () => {
        const caller = readCallerAttribution(
            {},
            { callerContext: { executionId: 'e-child', rootExecutionId: 'e-root' } },
        );
        expect(caller.callerContext).toEqual({ executionId: 'e-child', rootExecutionId: 'e-root' });
    });
});
