/**
 * CollectionTree: a drop opens the access confirmation first, and only Move there calls the
 * move. A refused drop and a cancelled confirmation never reach the API.
 */

import { describe, expect, it, vi, beforeEach } from 'vitest';
import { act, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import type { NavigationTreeHandlers } from '@/features/navigation-tree/NavigationTree';

const h = vi.hoisted(() => ({
  get: vi.fn(),
  post: vi.fn(),
  handlers: { current: undefined as NavigationTreeHandlers | undefined },
}));

vi.mock('@/shared/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/shared/api')>();
  return { ...actual, api: { ...actual.api, get: h.get, post: h.post } };
});

vi.mock('@/features/navigation-tree/NavigationTree', () => {
  return {
    NavigationTree: ({ handlers }: { handlers?: NavigationTreeHandlers }) => {
      h.handlers.current = handlers;
      return <div data-testid="stub-tree" />;
    },
  };
});

import { useTreeStore, type TreeNodeEntity } from '@/features/navigation-tree/tree-store';
import { makeCollection } from '../../__tests__/fixtures';
import { CollectionTree } from '../CollectionTree';

const entity = (id: string, over: Partial<TreeNodeEntity> = {}): TreeNodeEntity => ({
  id,
  name: id,
  kind: 'collection',
  parentId: null,
  childIds: [],
  hasMoreChildren: false,
  childrenLoaded: true,
  childCursor: null,
  childrenLoading: false,
  permissions: { canRead: true, canRename: true, canMove: true, canCreateChildren: true },
  version: 4,
  assetCount: 0,
  canDelete: true,
  ...over,
});

const PREVIEW = {
  data: {
    gained: {
      count: 1,
      items: [{ kind: 'user', id: 'u1', name: 'Person 1', before: null, after: 'viewer' }],
    },
    lost: { count: 0, items: [] },
    tenantWide: null,
  },
};

function renderTree() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <CollectionTree />
    </QueryClientProvider>
  );
}

beforeEach(() => {
  h.get.mockReset();
  h.post.mockReset();
  h.get.mockImplementation(async (path: string) =>
    path.includes('move-preview')
      ? PREVIEW
      : { data: { items: [], pagination: { hasMore: false } } }
  );
  useTreeStore.getState().reset();
  useTreeStore.getState().setRoots([entity('a'), entity('b')]);
});

describe('CollectionTree move confirmation', () => {
  it('opens the preview on a drop and moves only after Move', async () => {
    h.post.mockResolvedValue({
      data: makeCollection({ id: 'a', parentId: 'b', version: 5 }),
    });
    renderTree();
    act(() => {
      h.handlers.current?.onMoveRequest({
        sourceIds: ['a'],
        destinationParentId: 'b',
        insertIndex: 0,
        mode: 'move',
      });
    });

    const gained = await screen.findByTestId('move-preview-gained');
    expect(gained).toHaveTextContent('Person 1');
    expect(h.get).toHaveBeenCalledWith(
      expect.stringContaining('collections/a/move-preview?parentId=b'),
      expect.anything()
    );
    expect(h.post).not.toHaveBeenCalled();

    await userEvent.click(screen.getByTestId('move-access-confirm'));
    await waitFor(() => expect(h.post).toHaveBeenCalledTimes(1));
    expect(h.post).toHaveBeenCalledWith('collections/a/move', {
      parentId: 'b',
      expectedVersion: 4,
    });
  });

  it('does not move when the confirmation is cancelled', async () => {
    renderTree();
    act(() => {
      h.handlers.current?.onMoveRequest({
        sourceIds: ['a'],
        destinationParentId: 'b',
        insertIndex: 0,
        mode: 'move',
      });
    });
    await screen.findByTestId('move-preview-gained');
    await userEvent.click(screen.getByRole('button', { name: /cancel/i }));
    expect(h.post).not.toHaveBeenCalled();
  });

  it('does not even preview an illegal drop (a collection into itself)', async () => {
    renderTree();
    act(() => {
      h.handlers.current?.onMoveRequest({
        sourceIds: ['a'],
        destinationParentId: 'a',
        insertIndex: 0,
        mode: 'move',
      });
    });
    await waitFor(() => expect(screen.queryByTestId('move-access-confirm')).toBeNull());
    expect(h.get).not.toHaveBeenCalledWith(
      expect.stringContaining('move-preview'),
      expect.anything()
    );
    expect(h.post).not.toHaveBeenCalled();
  });
});

describe('CollectionTree show deleted', () => {
  const rootRequests = () =>
    h.get.mock.calls.map((call) => String(call[0])).filter((path) => path.includes('rootOnly'));

  it('re-reads the open levels when Show deleted changes, asking for deleted ones', async () => {
    renderTree();
    // Mounting reads nothing: the roots are already in the store.
    expect(rootRequests()).toEqual([]);

    act(() => useTreeStore.getState().setShowDeleted(true));
    await waitFor(() => expect(rootRequests()).toHaveLength(1));
    expect(rootRequests()[0]).toContain('includeDeleted=true');

    // Switching it off re-reads without them, which is what drops the deleted rows.
    act(() => useTreeStore.getState().setShowDeleted(false));
    await waitFor(() => expect(rootRequests()).toHaveLength(2));
    expect(rootRequests()[1]).not.toContain('includeDeleted');
  });
});

describe('CollectionTree delete', () => {
  it('explains that descendants go with the deleted root', async () => {
    useTreeStore.getState().upsert({ id: 'a', descendantCount: 7 });
    renderTree();
    act(() => {
      h.handlers.current?.onDelete('a');
    });
    expect(await screen.findByTestId('delete-root-only')).toBeInTheDocument();
  });
});
