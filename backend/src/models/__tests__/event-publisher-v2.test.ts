/**
 * The Models publisher on EventsV2: EVENT_BUS_ARN selects the eventbridgev2 client,
 * entries carry group and dedup keys, DEDUPLICATED is a success and an ErrorCode is
 * logged as a rejection — never thrown.
 */

import { beforeEach, describe, expect, it } from 'vitest';
import { mockClient } from 'aws-sdk-client-mock';
import { EventBridgeClient, PutEventsCommand } from '@aws-sdk/client-eventbridge';
import {
    EventBridgeV2Client,
    PutEventsCommand as PutEventsV2Command,
} from '@aws-sdk/client-eventbridgev2';
import type { ModelStatusChangedEvent } from '../domain/events.js';

const ARN = 'arn:aws:events:us-east-1:123456789012:event-busv2/test-event-bus/abcdefghijklmnopqrstuvwxy';
process.env.EVENT_BUS_NAME = 'test-event-bus';
process.env.EVENT_BUS_ARN = ARN;

const classic = mockClient(EventBridgeClient);
const v2 = mockClient(EventBridgeV2Client);
const { publishEvent, publishEvents } = await import('../infra/event-publisher.js');

const event: ModelStatusChangedEvent = {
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

describe('EventPublisher on EventsV2', () => {
    beforeEach(() => {
        classic.reset();
        v2.reset();
    });

    it('publishes to the V2 bus with group and dedup keys', async () => {
        v2.on(PutEventsV2Command).resolves({ Entries: [{ SuccessCode: 'PUBLISHED' }] });
        await publishEvent(event);
        expect(classic.commandCalls(PutEventsCommand)).toHaveLength(0);
        const [call] = v2.commandCalls(PutEventsV2Command);
        expect(call.args[0].input.EventBusArn).toBe(ARN);
        const [entry] = call.args[0].input.Entries!;
        expect(entry.SystemMetadata?.EventGroupId).toBe('tenant-abc:model:my-model');
        expect(entry.SystemMetadata?.DeduplicationId).toHaveLength(64);
    });

    it('treats DEDUPLICATED as success and an ErrorCode as a logged rejection', async () => {
        v2.on(PutEventsV2Command).resolves({
            Entries: [{ SuccessCode: 'DEDUPLICATED' }, { ErrorCode: 'ThrottlingException' }],
        });
        await expect(publishEvents([event, event])).resolves.toBeUndefined();
    });

    it('batches up to 100 entries per V2 call', async () => {
        v2.on(PutEventsV2Command).resolves({ Entries: [] });
        await publishEvents(Array.from({ length: 150 }, () => event));
        const calls = v2.commandCalls(PutEventsV2Command);
        expect(calls.map((c) => c.args[0].input.Entries!.length)).toEqual([100, 50]);
    });

    it('never throws when the V2 call fails', async () => {
        v2.on(PutEventsV2Command).rejects(new Error('endpoint down'));
        await expect(publishEvent(event)).resolves.toBeUndefined();
    });
});
