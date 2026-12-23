/**
 * Unit tests for the EventBridge event publisher.
 *
 * Uses @aws-sdk/client-mock to mock EventBridge.
 * Tests single event publishing, batch publishing, and error handling.
 *
 */

import { describe, it, expect, beforeEach, vi } from 'vitest';
import { mockClient } from 'aws-sdk-client-mock';
import { EventBridgeClient, PutEventsCommand } from '@aws-sdk/client-eventbridge';
import type {
    AliasDeletedEvent,
    ModelStatusChangedEvent,
    ModelJobCompletedEvent,
    ModelServiceEvent,
} from '../domain/events.js';

// ── Mock setup ────────────────────────────────────────────────────────

const ebMock = mockClient(EventBridgeClient);

process.env.EVENT_BUS_NAME = 'test-event-bus';

const { publishEvent, publishEvents } = await import('../infra/event-publisher.js');

// ── Fixtures ──────────────────────────────────────────────────────────

const sampleEvent: ModelStatusChangedEvent = {
    source: 'media-lake.models',
    detailType: 'ModelStatusChanged',
    schemaVersion: '1.0',
    tenantId: 'tenant-abc',
    timestamp: '2025-01-15T10:00:00Z',
    modelId: 'my-model',
    oldStatus: 'preview',
    newStatus: 'active',
    reason: 'promoted',
};

// ── Tests ─────────────────────────────────────────────────────────────

describe('EventPublisher', () => {
    beforeEach(() => {
        ebMock.reset();
    });

    describe('publishEvent', () => {
        it('publishes a single event with correct source and detailType', async () => {
            ebMock.on(PutEventsCommand).resolves({});

            await publishEvent(sampleEvent);

            const calls = ebMock.commandCalls(PutEventsCommand);
            expect(calls).toHaveLength(1);

            const entries = calls[0].args[0].input.Entries;
            expect(entries).toHaveLength(1);
            expect(entries![0].Source).toBe('media-lake.models');
            expect(entries![0].DetailType).toBe('ModelStatusChanged');
            expect(entries![0].EventBusName).toBe('test-event-bus');
        });

        it('includes schemaVersion in the event detail', async () => {
            ebMock.on(PutEventsCommand).resolves({});

            await publishEvent(sampleEvent);

            const calls = ebMock.commandCalls(PutEventsCommand);
            const detail = JSON.parse(calls[0].args[0].input.Entries![0].Detail!);
            expect(detail.schemaVersion).toBe('1.0');
            expect(detail.tenantId).toBe('tenant-abc');
            expect(detail.modelId).toBe('my-model');
        });

        it('carries the snake_case tenant_id the platform event contract requires', async () => {
            // The audit worker partitions on detail.tenant_id and dead-letters an
            // event without it; camelCase tenantId alone is not the contract.
            ebMock.on(PutEventsCommand).resolves({});

            await publishEvent(sampleEvent);

            const detail = JSON.parse(
                ebMock.commandCalls(PutEventsCommand)[0].args[0].input.Entries![0].Detail!,
            );
            expect(detail.tenant_id).toBe('tenant-abc');
            expect(detail.tenantId).toBe('tenant-abc');
        });

        it('keeps an explicit tenant_id the event already sets', async () => {
            ebMock.on(PutEventsCommand).resolves({});

            const jobCompleted: ModelJobCompletedEvent = {
                source: 'media-lake.models',
                detailType: 'ModelJobCompleted',
                schemaVersion: '1.0',
                tenantId: 'tenant-abc',
                timestamp: '2025-01-15T10:00:00Z',
                job_id: 'job-1',
                // Distinct from tenantId only to prove the explicit value wins.
                tenant_id: 'tenant-explicit',
                status: 'completed',
                invocationType: 'embedding',
                logicalModelId: 'm',
                provider: 'bedrock',
                providerModelId: 'p',
                statusUrl: '/v1/models/jobs/job-1',
            };
            await publishEvent(jobCompleted);

            const detail = JSON.parse(
                ebMock.commandCalls(PutEventsCommand)[0].args[0].input.Entries![0].Detail!,
            );
            expect(detail.tenant_id).toBe('tenant-explicit');
            expect(detail.job_id).toBe('job-1');
        });

        it('does not include source in the detail (it is a top-level field)', async () => {
            ebMock.on(PutEventsCommand).resolves({});

            await publishEvent(sampleEvent);

            const calls = ebMock.commandCalls(PutEventsCommand);
            const detail = JSON.parse(calls[0].args[0].input.Entries![0].Detail!);
            expect(detail.source).toBeUndefined();
        });

        it('does not throw on EventBridge error (fire-and-forget)', async () => {
            ebMock.on(PutEventsCommand).rejects(new Error('EventBridge unavailable'));

            // Should not throw
            await expect(publishEvent(sampleEvent)).resolves.toBeUndefined();
        });

        it('logs an entry EventBridge rejected inside a 200 response', async () => {
            // PutEvents does not throw for a per-entry rejection; it answers
            // FailedEntryCount > 0. Unread, a dropped ModelInvoked vanished silently.
            ebMock.on(PutEventsCommand).resolves({
                FailedEntryCount: 1,
                Entries: [{ ErrorCode: 'ThrottlingException', ErrorMessage: 'slow down' }],
            });
            const { Logger } = await import('@aws-lambda-powertools/logger');
            const errorSpy = vi.spyOn(Logger.prototype, 'error').mockImplementation(() => {});

            await expect(publishEvent(sampleEvent)).resolves.toBeUndefined();

            expect(errorSpy).toHaveBeenCalledTimes(1);
            const [message, extra] = errorSpy.mock.calls[0] as [string, Record<string, unknown>];
            expect(message).toBe('EventBridge rejected event entries');
            expect(extra.failedEntryCount).toBe(1);
            expect(extra.rejected).toEqual([
                expect.objectContaining({
                    detailType: 'ModelStatusChanged',
                    errorCode: 'ThrottlingException',
                    errorMessage: 'slow down',
                    detailBytes: expect.any(Number),
                }),
            ]);
            errorSpy.mockRestore();
        });

        it('stays quiet when FailedEntryCount is 0', async () => {
            ebMock.on(PutEventsCommand).resolves({ FailedEntryCount: 0, Entries: [{ EventId: 'e' }] });
            const { Logger } = await import('@aws-lambda-powertools/logger');
            const errorSpy = vi.spyOn(Logger.prototype, 'error').mockImplementation(() => {});

            await publishEvent(sampleEvent);

            expect(errorSpy).not.toHaveBeenCalled();
            errorSpy.mockRestore();
        });
    });

    describe('publishEvents', () => {
        it('does nothing for empty array', async () => {
            await publishEvents([]);
            expect(ebMock.commandCalls(PutEventsCommand)).toHaveLength(0);
        });

        it('publishes multiple events in a single batch', async () => {
            ebMock.on(PutEventsCommand).resolves({});

            const events: ModelServiceEvent[] = [
                sampleEvent,
                {
                    source: 'media-lake.models',
                    detailType: 'AliasDeleted',
                    schemaVersion: '1.0',
                    tenantId: 'tenant-abc',
                    timestamp: '2025-01-15T10:01:00Z',
                    aliasId: 'old-alias',
                } satisfies AliasDeletedEvent,
            ];

            await publishEvents(events);

            const calls = ebMock.commandCalls(PutEventsCommand);
            expect(calls).toHaveLength(1);
            expect(calls[0].args[0].input.Entries).toHaveLength(2);
        });

        it('batches events into groups of 10', async () => {
            ebMock.on(PutEventsCommand).resolves({});

            // Create 15 events — should result in 2 PutEvents calls (10 + 5)
            const events: ModelServiceEvent[] = Array.from({ length: 15 }, (_, i) => ({
                ...sampleEvent,
                modelId: `model-${i}`,
                timestamp: `2025-01-15T10:${String(i).padStart(2, '0')}:00Z`,
            }));

            await publishEvents(events);

            const calls = ebMock.commandCalls(PutEventsCommand);
            expect(calls).toHaveLength(2);
            expect(calls[0].args[0].input.Entries).toHaveLength(10);
            expect(calls[1].args[0].input.Entries).toHaveLength(5);
        });

        it('names the rejected entries of a batch', async () => {
            ebMock.on(PutEventsCommand).resolves({
                FailedEntryCount: 1,
                Entries: [{ EventId: 'ok' }, { ErrorCode: 'InternalFailure', ErrorMessage: 'x' }],
            });
            const { Logger } = await import('@aws-lambda-powertools/logger');
            const errorSpy = vi.spyOn(Logger.prototype, 'error').mockImplementation(() => {});

            await publishEvents([
                sampleEvent,
                { ...sampleEvent, detailType: 'ModelDeleted' } as unknown as ModelServiceEvent,
            ]);

            expect(errorSpy).toHaveBeenCalledTimes(1);
            const extra = errorSpy.mock.calls[0][1] as Record<string, unknown>;
            expect(extra.rejected).toEqual([
                expect.objectContaining({ detailType: 'ModelDeleted', errorCode: 'InternalFailure' }),
            ]);
            errorSpy.mockRestore();
        });

        it('continues publishing remaining batches on partial failure', async () => {
            // First batch fails, second succeeds
            ebMock
                .on(PutEventsCommand)
                .rejectsOnce(new Error('Batch 1 failed'))
                .resolves({});

            const events: ModelServiceEvent[] = Array.from({ length: 15 }, (_, i) => ({
                ...sampleEvent,
                modelId: `model-${i}`,
                timestamp: `2025-01-15T10:${String(i).padStart(2, '0')}:00Z`,
            }));

            // Should not throw
            await expect(publishEvents(events)).resolves.toBeUndefined();

            // Both batches should have been attempted
            expect(ebMock.commandCalls(PutEventsCommand)).toHaveLength(2);
        });
    });
});
