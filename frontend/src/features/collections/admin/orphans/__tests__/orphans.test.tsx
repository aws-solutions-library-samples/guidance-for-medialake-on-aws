import type { ReactNode } from 'react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

const m = vi.hoisted(() => ({
  query: {} as Record<string, unknown>,
  reassign: vi.fn(),
}));

vi.mock('../../../api', () => ({
  useOrphanedCollections: () => m.query,
  useReassignCollection: () => ({ mutate: m.reassign, isPending: false }),
}));
vi.mock('../../../components/PrincipalPicker', () => ({
  PrincipalPicker: ({
    principalType,
    onChange,
  }: {
    principalType: string;
    onChange: (s: { id: string; type: string; label: string }) => void;
  }) => (
    <button
      type="button"
      data-testid="pick"
      onClick={() => onChange({ id: `${principalType}-7`, type: principalType, label: 'Pat' })}
    >
      pick {principalType}
    </button>
  ),
}));
vi.mock('@tanstack/react-router', () => ({
  Link: ({ children }: { children: ReactNode }) => <a href="/x">{children}</a>,
}));
vi.mock('@/shared/components/ui/primitives', async (importOriginal) => ({
  ...(await importOriginal<object>()),
  toast: { success: vi.fn(), error: vi.fn() },
}));

import { makeCollection } from '../../../__tests__/fixtures';
import { OrphanedCollectionsList } from '../OrphanedCollectionsList';

const page = (items: ReturnType<typeof makeCollection>[]) => ({
  data: { items, pagination: { hasMore: false } },
});

beforeEach(() => {
  vi.clearAllMocks();
  m.query = {
    isLoading: false,
    isError: false,
    hasNextPage: false,
    isFetchingNextPage: false,
    fetchNextPage: vi.fn(),
    refetch: vi.fn(),
    data: {
      pages: [
        page([
          makeCollection({ id: 'o-1', name: 'Left behind' }),
          makeCollection({ id: 'o-2', name: 'Also left' }),
        ]),
      ],
    },
  };
});

describe('OrphanedCollectionsList', () => {
  it('lists each orphaned collection with a reassign button', () => {
    render(<OrphanedCollectionsList />);
    expect(screen.getByText('Left behind')).toBeInTheDocument();
    expect(screen.getByTestId('reassign-o-2')).toBeInTheDocument();
  });

  it('shows an empty state', () => {
    m.query = { ...m.query, data: { pages: [page([])] } };
    render(<OrphanedCollectionsList />);
    expect(screen.getByTestId('orphans-empty')).toBeInTheDocument();
  });

  it('offers the next page when there is one', async () => {
    m.query = { ...m.query, hasNextPage: true };
    render(<OrphanedCollectionsList />);
    await userEvent.click(screen.getByTestId('orphans-load-more'));
    expect(m.query.fetchNextPage).toHaveBeenCalled();
  });

  it('reassigns to the picked user', async () => {
    m.reassign.mockImplementation((_vars, options) => options.onSuccess());
    render(<OrphanedCollectionsList />);
    await userEvent.click(screen.getByTestId('reassign-o-1'));
    expect(screen.getByTestId('reassign-confirm')).toBeDisabled();
    await userEvent.click(screen.getByTestId('pick'));
    await userEvent.click(screen.getByTestId('reassign-confirm'));
    expect(m.reassign).toHaveBeenCalledWith(
      { collectionId: 'o-1', data: { owner: { kind: 'user', id: 'user-7' } } },
      expect.any(Object)
    );
    await waitFor(() => expect(screen.queryByTestId('reassign-confirm')).toBeNull());
  });

  it('reassigns to a team when the team type is chosen', async () => {
    render(<OrphanedCollectionsList />);
    await userEvent.click(screen.getByTestId('reassign-o-1'));
    await userEvent.click(screen.getByRole('radio', { name: /team|équipe/i }));
    await userEvent.click(screen.getByTestId('pick'));
    await userEvent.click(screen.getByTestId('reassign-confirm'));
    expect(m.reassign).toHaveBeenCalledWith(
      { collectionId: 'o-1', data: { owner: { kind: 'team', id: 'team-7' } } },
      expect.any(Object)
    );
  });
});
