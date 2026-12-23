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

  it('renders the count chip, the latest title and the unread dot', () => {
    const { container } = render(<NotificationGroupItem group={group(['a', 'b', 'c'])} />);
    expect(screen.getByText('×3')).toBeTruthy();
    expect(screen.getByRole('heading', { level: 4 }).textContent).toBe('Export failed');
    expect(container.querySelector('[aria-hidden].bg-primary')).not.toBeNull();
  });

  it('shows no unread dot when nothing in the group is unread', () => {
    const g = { ...group(['a', 'b']), unreadCount: 0 };
    const { container } = render(<NotificationGroupItem group={g} />);
    expect(container.querySelector('[aria-hidden].bg-primary')).toBeNull();
  });

  it('expands to one row per occurrence and collapses again', () => {
    render(<NotificationGroupItem group={group(['a', 'b', 'c'])} />);
    expect(screen.queryAllByRole('listitem')).toHaveLength(0);
    const toggle = screen.getByLabelText('GROUP.EXPAND');
    expect(toggle.getAttribute('aria-expanded')).toBe('false');
    fireEvent.click(toggle);
    expect(screen.getAllByRole('listitem')).toHaveLength(3);
    const open = screen.getByLabelText('GROUP.COLLAPSE');
    expect(open.getAttribute('aria-expanded')).toBe('true');
    fireEvent.click(open);
    expect(screen.queryAllByRole('listitem')).toHaveLength(0);
  });

  it('dismisses only the clicked occurrence from the expanded list', () => {
    render(<NotificationGroupItem group={group(['a', 'b', 'c'])} />);
    fireEvent.click(screen.getByLabelText('GROUP.EXPAND'));
    fireEvent.click(screen.getAllByLabelText('ACTIONS.DISMISS')[1]);
    expect(dismissMutate).toHaveBeenCalledTimes(1);
    expect(dismissMutate).toHaveBeenCalledWith('b');
  });

  it('lists at most five occurrences', () => {
    render(<NotificationGroupItem group={group(['1', '2', '3', '4', '5', '6', '7'])} />);
    fireEvent.click(screen.getByLabelText('GROUP.EXPAND'));
    expect(screen.getAllByRole('listitem')).toHaveLength(5);
  });
});
