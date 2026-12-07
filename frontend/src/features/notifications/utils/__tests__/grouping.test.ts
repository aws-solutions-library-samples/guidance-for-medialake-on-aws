/**
 * groupNotifications — collapse behavior tests.
 */
import { describe, it, expect } from 'vitest';
import { groupNotifications } from '../grouping';
import type { Notification } from '../../types';

function n(over: Partial<Notification>): Notification {
  return {
    notificationId: Math.random().toString(36).slice(2),
    userId: 'u',
    type: 'job_failed',
    title: 'Export failed',
    body: 'timeout',
    read: false,
    priority: 'high',
    createdAt: '2026-01-01T00:00:00Z',
    ...over,
  } as Notification;
}

describe('groupNotifications', () => {
  it('collapses same type+title into one ×N group', () => {
    const groups = groupNotifications([
      n({ createdAt: '2026-01-01T00:03:00Z' }),
      n({ createdAt: '2026-01-01T00:01:00Z' }),
      n({ createdAt: '2026-01-01T00:02:00Z' }),
    ]);
    expect(groups).toHaveLength(1);
    expect(groups[0].count).toBe(3);
    // latest = newest occurrence
    expect(groups[0].lastAt).toBe('2026-01-01T00:03:00Z');
    expect(groups[0].firstAt).toBe('2026-01-01T00:01:00Z');
  });

  it('keeps distinct titles/types as separate groups', () => {
    const groups = groupNotifications([
      n({ title: 'Export failed' }),
      n({ title: 'Import failed' }),
      n({ type: 'comment_added', title: 'New comment' }),
    ]);
    expect(groups).toHaveLength(3);
    expect(groups.every((g) => g.count === 1)).toBe(true);
  });

  it('groups by explicit groupKey even when titles differ', () => {
    const groups = groupNotifications([
      n({ groupKey: 'batch-1', title: 'attempt 1' }),
      n({ groupKey: 'batch-1', title: 'attempt 2' }),
    ]);
    expect(groups).toHaveLength(1);
    expect(groups[0].count).toBe(2);
  });

  it('counts unread within a group', () => {
    const groups = groupNotifications([n({ read: false }), n({ read: true }), n({ read: false })]);
    expect(groups[0].unreadCount).toBe(2);
  });

  it('orders groups newest-first by most-recent occurrence', () => {
    const groups = groupNotifications([
      n({ title: 'A', createdAt: '2026-01-01T00:01:00Z' }),
      n({ title: 'B', createdAt: '2026-01-01T00:05:00Z' }),
    ]);
    expect(groups[0].latest.title).toBe('B');
  });
});
