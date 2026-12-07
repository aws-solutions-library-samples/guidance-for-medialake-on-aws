/**
 * EventsV2 group and dedup rules for Models events (infra/event-groups.ts).
 *
 * Mirrors the Python shared_utilities.event_groups contract: aggregate groups,
 * a group of one for anything without an aggregate, bounded and SQS-safe ids,
 * and a dedup key that binds the detail type.
 */

import { describe, expect, it } from 'vitest';
import {
    MAX_GROUP_ID_LENGTH,
    deduplicationId,
    groupKey,
    resolveGroup,
    toV2Entry,
    v2BusArn,
} from '../infra/event-groups.js';

const ARN = 'arn:aws:events:us-east-1:123456789012:event-busv2/ml2-dev-events/abcdefghijklmnopqrstuvwxy';

describe('event groups', () => {
    it('groups an invocation by invocationId, ahead of modelId', () => {
        expect(resolveGroup({ tenant_id: 't-1', invocationId: 'inv-9', modelId: 'm' }, 'e')).toBe(
            't-1:invocation:inv-9',
        );
    });

    it('groups a model event by modelId', () => {
        expect(resolveGroup({ tenantId: 't-1', modelId: 'm-1' }, 'e')).toBe('t-1:model:m-1');
    });

    it('falls back to a group of one', () => {
        expect(resolveGroup({ tenant_id: 't-1' }, 'e-1')).toBe('t-1:event:e-1');
        expect(resolveGroup({ tenant_id: 't-1', modelId: { nested: true } }, 'e-2')).toBe(
            't-1:event:e-2',
        );
    });

    it('bounds and hashes long or unsafe keys', () => {
        for (const key of [groupKey('t-1', 'modelId', 'x'.repeat(500)), groupKey('t-1', 'modelId', 'naïve')]) {
            expect(key.length).toBeLessThanOrEqual(MAX_GROUP_ID_LENGTH);
            expect(key.startsWith('t-1:model:h:')).toBe(true);
        }
    });

    it('binds the detail type into the dedup key', () => {
        expect(deduplicationId('s', 'ModelInvoked', 'i')).not.toBe(
            deduplicationId('s', 'ModelInvocationFailed', 'i'),
        );
        expect(deduplicationId('s', 'd', 'e')).toHaveLength(64);
    });
});

describe('toV2Entry', () => {
    const base = { Source: 'media-lake.models', DetailType: 'ModelInvoked' };

    it('drops the bus name and adds system metadata', () => {
        const entry = toV2Entry({ ...base, Detail: JSON.stringify({ tenant_id: 't', invocationId: 'i' }) });
        expect(entry).not.toHaveProperty('EventBusName');
        expect(entry.SystemMetadata.EventGroupId).toBe('t:invocation:i');
    });

    it('dedupes a retried invocation publish but not two different events', () => {
        const detail = JSON.stringify({ tenant_id: 't', invocationId: 'i' });
        expect(toV2Entry({ ...base, Detail: detail }).SystemMetadata.DeduplicationId).toBe(
            toV2Entry({ ...base, Detail: detail }).SystemMetadata.DeduplicationId,
        );
        const noId = JSON.stringify({ tenant_id: 't' });
        expect(toV2Entry({ ...base, Detail: noId }).SystemMetadata.DeduplicationId).not.toBe(
            toV2Entry({ ...base, Detail: noId }).SystemMetadata.DeduplicationId,
        );
    });
});

describe('v2BusArn', () => {
    it('accepts only a V2 ARN', () => {
        expect(v2BusArn({ EVENT_BUS_ARN: ARN })).toBe(ARN);
        expect(v2BusArn({ EVENT_BUS_ARN: 'arn:aws:events:us-east-1:1:event-bus/x' })).toBe('');
        expect(v2BusArn({})).toBe('');
    });
});
