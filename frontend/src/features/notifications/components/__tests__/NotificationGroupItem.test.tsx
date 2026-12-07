/**
 * NotificationGroupItem — group-level dismiss-all (parent aggregate X).
 * Clicking the group's X must dismiss every occurrence under it.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent } from '@testing-library/react';

const { dismissMutate, markReadMutate } = vi.hoisted(() => ({
  dismissMutate: vi.fn(),
  markReadMutate: vi.fn(),
}));
vi.mock('../../api/mutations', () => ({
  useDismissNotification: () => ({ mutate: dismissMutate }),
  useMarkAsRead: () => ({ mutate: markReadMutate }),
  useRetryNotification: () => ({ mutate: vi.fn(), isPending: false }),
}));
vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (k: string, o?: Record<string, unknown>) => (o ? `${k} ${JSON.stringify(o)}` : k),
  }),
}));

import { NotificationGroupItem } from '../NotificationGroupItem';
import type { NotificationGroup } from '../../utils/grouping';
import type { Notification } from '../../types';

function n(id: string): Notification {
  return {
    notificationId: id,
    userId: 'u',
    type: 'job_failed',
    title: 'Export failed',
    body: 'timeout',
    read: false,
    priority: 'high',
    severity: 'critical',
    createdAt: '2026-01-01T00:00:00Z',
  } as Notification;
}

function group(ids: string[]): NotificationGroup {
  const items = ids.map(n);
  return {
    key: 'g1',
    latest: items[0],
    items,
    count: items.length,
    lastAt: items[0].createdAt,
    firstAt: items[items.length - 1].createdAt,
    unreadCount: items.length,
  };
}

describe('NotificationGroupItem — dismiss all in group', () => {
  beforeEach(() => vi.clearAllMocks());

  it('renders a group X and dismisses every occurrence when clicked', () => {
    render(<NotificationGroupItem group={group(['a', 'b', 'c'])} />);
    // The group aggregate X carries the DISMISS_ALL label.
    const btn = screen.getByLabelText(/GROUP\.DISMISS_ALL/);
    fireEvent.click(btn);
    expect(dismissMutate).toHaveBeenCalledTimes(3);
    expect(dismissMutate).toHaveBeenCalledWith('a');
    expect(dismissMutate).toHaveBeenCalledWith('b');
    expect(dismissMutate).toHaveBeenCalledWith('c');
  });
});
