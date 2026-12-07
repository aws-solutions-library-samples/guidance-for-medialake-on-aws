/**
 * publishEvent transport selection (classic vs EventsV2) and V2 entry shape.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const ARN = 'arn:aws:events:us-east-1:123456789012:event-busv2/bus/abcdefghijklmnopqrstuvwxy';

const v2Send = vi.fn();
const classicSend = vi.fn();

class Command {
    constructor(public input: unknown) {}
}
vi.mock('@aws-sdk/client-eventbridgev2', () => ({
    EventBridgeV2Client: class {
        send = v2Send;
    },
    PutEventsCommand: Command,
}));
vi.mock('@aws-sdk/client-eventbridge', () => ({
    EventBridgeClient: class {
        send = classicSend;
    },
    PutEventsCommand: Command,
}));

const { publishEvent } = await import('../src/events.js');

const event = { source: 'media-lake.models', detailType: 'ModelCreated', modelId: 'm-1', tenantId: 't-1' };

describe('publishEvent', () => {
    beforeEach(() => {
        process.env.EVENT_BUS_NAME = 'bus';
        v2Send.mockReset().mockResolvedValue({ Entries: [{ SuccessCode: 'PUBLISHED' }] });
        classicSend.mockReset().mockResolvedValue({});
    });
    afterEach(() => {
        delete process.env.EVENT_BUS_ARN;
    });

    it('stays classic without EVENT_BUS_ARN', async () => {
        expect(await publishEvent(event)).toBeTruthy();
        expect(v2Send).not.toHaveBeenCalled();
        expect(classicSend.mock.calls[0][0].input.Entries[0].EventBusName).toBe('bus');
    });

    it('publishes to EventsV2 with group and dedup keys', async () => {
        process.env.EVENT_BUS_ARN = ARN;
        const id = await publishEvent(event, { groupBy: 'modelId' });
        expect(id).toBeTruthy();
        const input = v2Send.mock.calls[0][0].input;
        expect(input.EventBusArn).toBe(ARN);
        expect(input.Entries[0].SystemMetadata.EventGroupId).toBe('t-1:model:m-1');
        expect(input.Entries[0].SystemMetadata.DeduplicationId).toHaveLength(64);
        expect(classicSend).not.toHaveBeenCalled();
    });

    it('defaults to a group of one', async () => {
        process.env.EVENT_BUS_ARN = ARN;
        const id = await publishEvent(event);
        expect(v2Send.mock.calls[0][0].input.Entries[0].SystemMetadata.EventGroupId).toBe(`t-1:event:${id}`);
    });

    it('returns null on a V2 rejection and never throws', async () => {
        process.env.EVENT_BUS_ARN = ARN;
        v2Send.mockResolvedValueOnce({ Entries: [{ ErrorCode: 'AccessDenied' }] });
        expect(await publishEvent(event)).toBeNull();
        v2Send.mockRejectedValueOnce(new Error('down'));
        expect(await publishEvent(event)).toBeNull();
    });

    it('keeps a different named bus classic', async () => {
        process.env.EVENT_BUS_ARN = ARN;
        await publishEvent(event, { eventBusName: 'other-bus' });
        expect(v2Send).not.toHaveBeenCalled();
        expect(classicSend).toHaveBeenCalled();
    });
});
