/**
 * ReviewQueuesList tests.
 *
 * System queues can be edited and staffed but never deleted; custom queues can be
 * deleted. A queue with no members is flagged, and each row shows lease, grace and
 * members.
 */
import { describe, it, expect, vi, afterEach } from 'vitest';
import { render, screen, cleanup, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, params?: Record<string, unknown>) =>
      params ? `${key} ${JSON.stringify(params)}` : key,
  }),
}));

const queuesMock = vi.fn();
vi.mock('../../../api', () => ({
  useReviewQueues: () => queuesMock(),
}));
vi.mock('../../../hooks/useUserLabels', () => ({
  useUserLabels: () => ({
    resolveUser: (id: string) => `user:${id}`,
    resolveTeam: (id: string) => `team:${id}`,
  }),
}));

import { ReviewQueuesList } from '../ReviewQueuesList';
import type { ReviewQueue } from '../../../types/review';

function makeQueue(overrides: Partial<ReviewQueue> = {}): ReviewQueue {
  return {
    queueId: 'q-1',
    name: 'Queue',
    description: '',
    claimLeaseMinutes: 30,
    overdueGraceHours: null,
    isSystem: false,
    version: 0,
    members: [],
    ...overrides,
  };
}

function list(
  queue: ReviewQueue,
  handlers: Partial<Record<'onEdit' | 'onMembers' | 'onDelete', () => void>> = {}
) {
  queuesMock.mockReturnValue({ data: [queue], isLoading: false, error: null });
  render(
    <ReviewQueuesList
      onEdit={handlers.onEdit ?? vi.fn()}
      onMembers={handlers.onMembers ?? vi.fn()}
      onDelete={handlers.onDelete ?? vi.fn()}
    />
  );
  return within(screen.getByTestId('review-queues-list'));
}

afterEach(() => cleanup());

describe('ReviewQueuesList', () => {
  it('lets a system queue be edited and staffed but not deleted', () => {
    const scope = list(makeQueue({ queueId: 'identity', name: 'Identity', isSystem: true }));
    expect(scope.getByRole('button', { name: 'common:ACTIONS.EDIT' })).toBeInTheDocument();
    expect(scope.getByRole('button', { name: 'ADMIN.QUEUES.MEMBERS.ACTION' })).toBeInTheDocument();
    expect(scope.queryByRole('button', { name: 'common:ACTIONS.DELETE' })).toBeNull();
  });

  it('lets a custom queue be deleted', async () => {
    const onDelete = vi.fn();
    const scope = list(makeQueue({ name: 'Legal' }), { onDelete });
    await userEvent.click(scope.getByRole('button', { name: 'common:ACTIONS.DELETE' }));
    expect(onDelete).toHaveBeenCalled();
  });

  it('flags an unstaffed queue and names the members of a staffed one', () => {
    list(makeQueue({ members: [] }));
    expect(screen.getByText('ADMIN.QUEUES.UNSTAFFED_BADGE')).toBeInTheDocument();
    cleanup();
    list(
      makeQueue({
        claimLeaseMinutes: 45,
        overdueGraceHours: 8,
        members: [
          { kind: 'user', id: 'u1' },
          { kind: 'team', id: 'qc' },
        ],
      })
    );
    expect(screen.queryByText('ADMIN.QUEUES.UNSTAFFED_BADGE')).toBeNull();
    const summary = screen.getByText(/ADMIN.QUEUES.SUMMARY/).textContent ?? '';
    expect(summary).toContain('"lease":45');
    expect(summary).toContain('user:u1, team:qc');
  });
});
