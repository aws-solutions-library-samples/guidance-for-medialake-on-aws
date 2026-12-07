import { QueryClient } from '@tanstack/react-query';
import { describe, expect, it } from 'vitest';
import {
  activityFromResponse,
  pendingActivityKey,
  recordPendingActivity,
} from '../pendingActivity';
import type { ActivityItem } from '../lifecycle';

const rows = (client: QueryClient) =>
  client.getQueryData<ActivityItem[]>(pendingActivityKey('e1')) ?? [];

describe('recordPendingActivity', () => {
  it('synthesizes a pending row for the caller', () => {
    const client = new QueryClient();
    const row = recordPendingActivity(client, 'e1', {
      kind: 'entity.updated',
      actorId: 'u-me',
      changedFields: ['name'],
      fromVersion: 1,
      toVersion: 2,
    });
    expect(row).toMatchObject({
      kind: 'entity.updated',
      pending: true,
      actor: { type: 'user', id: 'u-me' },
      entityId: 'e1',
      changedFields: ['name'],
    });
    expect(row?.activityId.startsWith('pending:')).toBe(true);
    expect(rows(client)).toHaveLength(1);
  });

  it('records nothing without an actor (nobody to attribute it to)', () => {
    const client = new QueryClient();
    expect(
      recordPendingActivity(client, 'e1', { kind: 'entity.updated', actorId: undefined })
    ).toBeNull();
    expect(rows(client)).toEqual([]);
  });

  it('records the authoritative row as-is, not pending, and replaces a repeat by id', () => {
    const client = new QueryClient();
    const auth = {
      activityId: 'real#e1',
      kind: 'relationship.added',
      actor: { type: 'user', id: 'x' },
    } as ActivityItem;
    recordPendingActivity(client, 'e1', {
      kind: 'relationship.added',
      actorId: undefined,
      authoritative: auth,
    });
    recordPendingActivity(client, 'e1', {
      kind: 'relationship.added',
      actorId: 'u',
      authoritative: auth,
    });
    expect(rows(client)).toHaveLength(1);
    expect(rows(client)[0].pending).toBe(false);
  });

  it('gives each synthesized row a distinct id and keeps newest first, bounded to 50', () => {
    const client = new QueryClient();
    for (let i = 0; i < 55; i += 1) {
      recordPendingActivity(
        client,
        'e1',
        { kind: 'entity.updated', actorId: 'u' },
        new Date(1000 + i)
      );
    }
    const list = rows(client);
    expect(list).toHaveLength(50);
    expect(new Set(list.map((r) => r.activityId)).size).toBe(50);
    expect(list[0].occurredAt > list[49].occurredAt).toBe(true);
  });

  it('keeps entities apart', () => {
    const client = new QueryClient();
    recordPendingActivity(client, 'e2', { kind: 'entity.updated', actorId: 'u' });
    expect(rows(client)).toEqual([]);
  });
});

describe('activityFromResponse', () => {
  it('reads a response-carried activity and ignores anything else', () => {
    expect(activityFromResponse({ activity: { activityId: 'a#e1' } })?.activityId).toBe('a#e1');
    expect(activityFromResponse({ activity: {} })).toBeNull();
    expect(activityFromResponse(null)).toBeNull();
    expect(activityFromResponse({})).toBeNull();
  });
});
