/**
 * QueueSidebar — queues the caller works from, and saved filters.
 */

import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';

const perm = vi.hoisted(() => ({ manage: false, editAssets: false }));
vi.mock('@/authorization', () => ({
  usePermission: () => ({
    can: (a: string, s: string) =>
      (a === 'manage' && s === 'Review' && perm.manage) ||
      (a === 'update' && s === 'Asset' && perm.editAssets),
  }),
}));
vi.mock('@tanstack/react-router', () => ({
  Link: ({ to, children, ...rest }: { to: string; children: React.ReactNode }) => (
    <a href={to} {...rest}>
      {children}
    </a>
  ),
}));

import { QueueSidebar } from '../QueueSidebar';
import type { ReviewFilter, ReviewQueue } from '../../types/review';

function queue(overrides: Partial<ReviewQueue> = {}): ReviewQueue {
  return {
    queueId: 'identity',
    name: 'Identity',
    description: '',
    claimLeaseMinutes: 30,
    isSystem: true,
    version: 0,
    members: [{ kind: 'team', id: 'qc' }],
    isMember: true,
    counts: { open: 5, unassigned: 2, overdue: 1 },
    ...overrides,
  };
}

function filter(overrides: Partial<ReviewFilter> = {}): ReviewFilter {
  return {
    filterId: 'my-reviews',
    name: 'My Reviews',
    description: '',
    criteria: { reviewTypes: [], priorities: [], queueIds: [], statuses: [], assignee: 'me' },
    visibility: 'shared',
    ownerId: '',
    isSystem: true,
    version: 0,
    count: 3,
    ...overrides,
  };
}

const noop = vi.fn();

describe('QueueSidebar', () => {
  it('lists queues with open, waiting and overdue counts', () => {
    render(
      <QueueSidebar
        queues={[queue()]}
        filters={[]}
        selection={{ kind: 'filter', id: 'my-reviews' }}
        onSelect={noop}
      />
    );
    expect(screen.getByText('Identity')).toBeInTheDocument();
    expect(screen.getByText('5')).toBeInTheDocument();
    expect(screen.getByText('2 waiting · 1 overdue')).toBeInTheDocument();
  });

  it('says a queue has no members, and renders an em dash when counts are unavailable', () => {
    render(
      <QueueSidebar
        queues={[queue({ members: [], counts: null })]}
        filters={[]}
        selection={{ kind: 'filter', id: 'my-reviews' }}
        onSelect={noop}
      />
    );
    expect(screen.getByText('No members yet')).toBeInTheDocument();
    expect(screen.getByText('—')).toBeInTheDocument();
  });

  it('lists duplicate assets with the queues for someone who can edit assets', async () => {
    perm.editAssets = true;
    const onOpen = vi.fn();
    try {
      render(
        <QueueSidebar
          queues={[queue()]}
          filters={[]}
          selection={{ kind: 'filter', id: 'my-reviews' }}
          onSelect={noop}
          duplicates={{ count: 7, onOpen }}
        />
      );
      const entry = screen.getByRole('button', { name: /Duplicate assets/ });
      expect(entry).toHaveTextContent('7');
      await userEvent.click(entry);
      expect(onOpen).toHaveBeenCalledTimes(1);
    } finally {
      perm.editAssets = false;
    }
  });

  it('hides duplicate assets from someone who cannot open that page', () => {
    render(
      <QueueSidebar
        queues={[queue()]}
        filters={[]}
        selection={{ kind: 'filter', id: 'my-reviews' }}
        onSelect={noop}
        duplicates={{ count: 7, onOpen: noop }}
      />
    );
    expect(screen.queryByRole('button', { name: /Duplicate assets/ })).not.toBeInTheDocument();
  });

  it('shows a dash while the duplicate count is unknown', () => {
    perm.editAssets = true;
    try {
      render(
        <QueueSidebar
          queues={[]}
          filters={[]}
          selection={{ kind: 'filter', id: 'my-reviews' }}
          onSelect={noop}
          duplicates={{ count: null, onOpen: noop }}
        />
      );
      expect(screen.getByRole('button', { name: /Duplicate assets/ })).toHaveTextContent('—');
    } finally {
      perm.editAssets = false;
    }
  });

  it('tells someone in no queue that an admin adds them', () => {
    render(
      <QueueSidebar
        queues={[]}
        filters={[filter()]}
        selection={{ kind: 'filter', id: 'my-reviews' }}
        onSelect={noop}
      />
    );
    expect(screen.getByText(/not a member of any queue/)).toBeInTheDocument();
  });

  it('marks the selection and reports a queue, filter or my requests', async () => {
    const onSelect = vi.fn();
    render(
      <QueueSidebar
        queues={[queue()]}
        filters={[filter()]}
        selection={{ kind: 'filter', id: 'my-reviews' }}
        onSelect={onSelect}
      />
    );
    expect(screen.getByRole('button', { name: /My Reviews/ })).toHaveAttribute(
      'aria-current',
      'page'
    );
    await userEvent.click(screen.getByRole('button', { name: /Identity/ }));
    expect(onSelect).toHaveBeenCalledWith({ kind: 'queue', id: 'identity' });
    await userEvent.click(screen.getByRole('button', { name: /Requested by me/ }));
    expect(onSelect).toHaveBeenCalledWith({ kind: 'requested' });
  });

  it('renders skeletons while loading', () => {
    render(
      <QueueSidebar
        queues={[]}
        filters={[]}
        selection={{ kind: 'requested' }}
        onSelect={noop}
        isLoading
      />
    );
    expect(screen.queryByRole('list')).toBeNull();
  });

  it('shows the queue settings link to review admins only', () => {
    perm.manage = true;
    const { unmount } = render(
      <QueueSidebar queues={[]} filters={[]} selection={{ kind: 'requested' }} onSelect={noop} />
    );
    expect(screen.getByRole('link', { name: 'Manage queues' })).toHaveAttribute(
      'href',
      '/settings/review-queues'
    );
    unmount();
    perm.manage = false;
    render(
      <QueueSidebar queues={[]} filters={[]} selection={{ kind: 'requested' }} onSelect={noop} />
    );
    expect(screen.queryByRole('link', { name: 'Manage queues' })).not.toBeInTheDocument();
    // Everyone manages their own filters.
    expect(screen.getByRole('link', { name: 'Manage filters' })).toHaveAttribute(
      'href',
      '/settings/review-filters'
    );
  });
});
