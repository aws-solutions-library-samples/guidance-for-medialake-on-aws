import { beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

const h = vi.hoisted(() => ({
  list: vi.fn(),
  children: vi.fn(),
  moveMutate: vi.fn(),
}));

vi.mock('@/hooks/useDebouncedValue', () => ({ useDebouncedValue: <T,>(v: T) => v }));
vi.mock('../../api', () => ({
  useInfiniteCollections: h.list,
  useCollectionChildren: h.children,
  useMoveCollection: () => ({ mutate: h.moveMutate, isPending: false }),
}));
vi.mock('../../tree/MoveAccessDialog', () => ({
  MoveAccessDialog: (props: {
    isOpen: boolean;
    parentId: string | null;
    destinationName: string | null;
    onConfirm: () => void;
  }) =>
    props.isOpen ? (
      <div data-testid="move-access">
        <span data-testid="move-access-parent">{String(props.parentId)}</span>
        <span data-testid="move-access-name">{props.destinationName}</span>
        <button onClick={props.onConfirm}>confirm-move</button>
      </div>
    ) : null,
}));

import { makeCollection } from '../../__tests__/fixtures';
import { MoveCollectionDialog } from '../MoveCollectionDialog';

const page = (items: unknown[], over: Record<string, unknown> = {}) => ({
  isLoading: false,
  isError: false,
  hasNextPage: false,
  isFetchingNextPage: false,
  fetchNextPage: vi.fn(),
  data: { pages: [{ data: { items } }] },
  ...over,
});

const moving = { id: 'moving', name: 'Moving', parentId: 'old', version: 4 };
const withCounts = (id: string, name: string, subs: number, path: string[] = []) =>
  makeCollection({
    id,
    name,
    path,
    counts: {
      itemCount: 0,
      subCollectionCount: subs,
      subtreeItemCount: 0,
      subtreeCollectionCount: subs,
      asOf: null,
    } as never,
  });

beforeEach(() => {
  vi.clearAllMocks();
  h.list.mockImplementation((filters: { rootOnly?: boolean; search?: string }) =>
    filters.search
      ? page([
          withCounts('deep', 'Deep match', 0, ['a', 'b']),
          withCounts('mine', 'Mine child', 0, ['moving']),
          withCounts('moving', 'Moving', 0),
        ])
      : page([withCounts('root-a', 'Root A', 2), withCounts('moving', 'Moving', 0)])
  );
  h.children.mockImplementation((parentId: string) =>
    page(parentId === 'root-a' ? [withCounts('child-1', 'Child One', 0, ['root-a'])] : [])
  );
});

function open() {
  return render(<MoveCollectionDialog isOpen onClose={vi.fn()} collection={moving} />);
}

describe('MoveCollectionDialog parent picker', () => {
  it('lists root collections lazily and hides the one being moved', () => {
    open();
    expect(screen.getByTestId('parent-row-root-a')).toBeInTheDocument();
    expect(screen.queryByTestId('parent-row-moving')).toBeNull();
    // Nothing below a closed node is requested.
    expect(h.children).not.toHaveBeenCalled();
  });

  it('opens a node to read its children and picks one', async () => {
    const user = userEvent.setup();
    open();
    await user.click(screen.getByTestId('parent-row-root-a-toggle'));
    await user.click(screen.getByTestId('parent-row-child-1'));
    expect(screen.getByTestId('parent-selected')).toHaveTextContent('Child One');
    expect(h.children).toHaveBeenCalledWith('root-a', expect.anything());
  });

  it('finds a collection anywhere by searching, and never offers the subtree being moved', async () => {
    const user = userEvent.setup();
    open();
    await user.type(screen.getByTestId('parent-search'), 'deep');
    await waitFor(() => expect(screen.getByTestId('parent-row-deep')).toBeInTheDocument());
    expect(h.list).toHaveBeenLastCalledWith(expect.objectContaining({ search: 'deep' }));
    expect(screen.queryByTestId('parent-row-mine')).toBeNull();
    expect(screen.queryByTestId('parent-row-moving')).toBeNull();
  });

  it('confirms through the access preview with the chosen parent, then moves', async () => {
    const user = userEvent.setup();
    open();
    await user.click(screen.getByTestId('parent-row-root-a'));
    await user.click(screen.getByTestId('move-confirm'));
    expect(screen.getByTestId('move-access-parent')).toHaveTextContent('root-a');
    expect(screen.getByTestId('move-access-name')).toHaveTextContent('Root A');
    expect(h.moveMutate).not.toHaveBeenCalled();

    await user.click(screen.getByText('confirm-move'));
    expect(h.moveMutate).toHaveBeenCalledWith(
      { id: 'moving', data: { parentId: 'root-a', expectedVersion: 4 } },
      expect.anything()
    );
  });

  it('moves to the top level and disables Move for the current parent', async () => {
    const user = userEvent.setup();
    open();
    expect(screen.getByTestId('move-confirm')).toBeDisabled();
    await user.click(screen.getByTestId('parent-row-root'));
    expect(screen.getByTestId('move-confirm')).toBeEnabled();
    await user.click(screen.getByTestId('move-confirm'));
    await user.click(screen.getByText('confirm-move'));
    expect(h.moveMutate).toHaveBeenCalledWith(
      { id: 'moving', data: { parentId: null, expectedVersion: 4 } },
      expect.anything()
    );
  });
});
