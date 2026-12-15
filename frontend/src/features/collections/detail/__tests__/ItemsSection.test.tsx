/**
 * ItemsSection: the paged grid of a collection's items.
 *
 * The grid engine and the data hooks are mocked, so these tests pin what this screen decides:
 * how each hydration state shows, what a contributor can do and a viewer cannot, how removal,
 * bulk removal and reordering reach the API, and when the grid switches to a Search scoped to
 * the collection.
 */

import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import type { ReactNode } from 'react';
import type { PressEvent } from 'react-aria';
import type { CollectionItemListEntry, HydratedItem } from '../../types';

const h = vi.hoisted(() => ({
  list: {} as Record<string, unknown>,
  hydrated: {} as Record<string, unknown>,
  search: {} as Record<string, unknown>,
  removeMutateAsync: vi.fn(),
  moveMutate: vi.fn(),
  addMutate: vi.fn(),
  useContentSearch: vi.fn(),
  useCollectionItems: vi.fn(),
  navigate: vi.fn(),
}));

vi.mock('@tanstack/react-router', () => ({
  useNavigate: () => h.navigate,
  Link: ({ children, ...rest }: { children: ReactNode }) => <a {...(rest as object)}>{children}</a>,
}));

vi.mock('@/hooks/useDebouncedValue', () => ({ useDebouncedValue: <T,>(v: T) => v }));

vi.mock('../../api', () => ({
  useCollectionItems: h.useCollectionItems,
  useHydratedItems: () => ({ map: h.hydrated, isLoading: false }),
  useAddItems: () => ({ mutate: h.addMutate, isPending: false }),
  useRemoveItems: () => ({ mutateAsync: h.removeMutateAsync, isPending: false }),
  useMoveItem: () => ({ mutate: h.moveMutate }),
}));

vi.mock('@/features/search/api', () => ({
  useContentSearch: h.useContentSearch,
  useSearchCapabilities: () => ({
    data: { sorts: [{ fieldId: 'createdAt' }, { fieldId: 'title' }] },
  }),
}));

vi.mock('@/shared/components/cards/actions/AddToCollectionDialog', () => ({
  AddToCollectionDialog: ({ isOpen, items }: { isOpen: boolean; items: unknown[] }) =>
    isOpen ? <div data-testid="copy-dialog">{items.length}</div> : null,
}));

// The slot has its own tests; here it shows which slot got which selection.
vi.mock('../../actions', () => ({
  CollectionActionSlot: ({ slot, selection }: { slot: string; selection?: string[] }) => (
    <div data-testid={`slot-${slot}`} data-selection={(selection ?? []).join(',')} />
  ),
}));

// The engine is covered by its own tests; here it lays the cards out in a plain list.
vi.mock('@/shared/components/cards', async () => {
  const actual = await vi.importActual<typeof import('@/shared/components/cards')>(
    '@/shared/components/cards'
  );
  return {
    ...actual,
    VirtualCardGrid: ({
      items,
      renderCard,
      selectionController,
      'aria-label': label,
    }: {
      items: { id: string }[];
      renderCard: (item: never, onPress: (e: PressEvent) => void) => ReactNode;
      selectionController: {
        handlePress: (i: { id: string }, e: PressEvent, ids: readonly string[]) => boolean;
      };
      'aria-label': string;
    }) => (
      <div role="list" aria-label={label}>
        {items.map((item) => (
          <div key={item.id} role="listitem">
            {renderCard(item as never, (event) =>
              selectionController.handlePress(
                item,
                event,
                items.map((i) => i.id)
              )
            )}
          </div>
        ))}
      </div>
    ),
  };
});

import { ItemsSection } from '../ItemsSection';

const entry = (refKey: string, refId: string, over: Partial<CollectionItemListEntry> = {}) =>
  ({
    collectionId: 'c1',
    kind: refKey.startsWith('ENTITY')
      ? 'entity'
      : refKey.startsWith('ASEG')
        ? 'asset_segment'
        : 'asset',
    refKey,
    refId,
    orderKey: refKey,
    inclusions: { manual: {} },
    excluded: false,
    itemVersion: 1,
    ...over,
  }) as CollectionItemListEntry;

const asset = (id: string, title: string): HydratedItem => ({
  state: 'found',
  summary: {
    kind: 'asset',
    id,
    title,
    assetType: 'video',
    status: 'ready',
    thumbnailPath: `/t/${id}.jpg`,
  },
});

function setList(entries: CollectionItemListEntry[], over: Record<string, unknown> = {}) {
  h.useCollectionItems.mockReturnValue({
    isLoading: false,
    isError: false,
    hasNextPage: false,
    isFetchingNextPage: false,
    fetchNextPage: vi.fn(),
    refetch: vi.fn(),
    data: { pages: [{ data: { items: entries } }] },
    ...over,
  });
}

const collection = { id: 'c1', name: 'Finals' };

const summary = { id: 'c1', name: 'Finals', typeId: 'default' } as never;

function renderSection(
  props: { canContribute?: boolean; hasRules?: boolean; withSummary?: boolean } = {}
) {
  return render(
    <ItemsSection
      collection={collection}
      summary={props.withSummary ? summary : undefined}
      canContribute={props.canContribute ?? true}
      hasRules={props.hasRules ?? false}
    />
  );
}

const cardFor = (refKey: string) =>
  screen
    .getAllByTestId('item-card')
    .find((c) => c.getAttribute('data-ref-key') === refKey) as HTMLElement;

beforeEach(() => {
  vi.clearAllMocks();
  h.hydrated = {};
  h.removeMutateAsync.mockResolvedValue({ summary: { failed: 0 } });
  h.useContentSearch.mockReturnValue({
    isLoading: false,
    isError: false,
    hasNextPage: false,
    isFetchingNextPage: false,
    fetchNextPage: vi.fn(),
    refetch: vi.fn(),
    data: { pages: [{ items: [] }] },
  });
});

describe('item states', () => {
  it('shows found, in trash, no access and not found each in its own way', () => {
    setList([
      entry('ASSET#a1', 'a1'),
      entry('ASSET#a2', 'a2'),
      entry('ASSET#a3', 'secret-3'),
      entry('ASSET#a4', 'a4'),
    ]);
    h.hydrated = {
      'ASSET#a1': asset('a1', 'Harbour at dawn'),
      'ASSET#a2': { state: 'trashed', summary: { ...asset('a2', 'Old cut').summary! } },
      'ASSET#a3': { state: 'no_access' },
      'ASSET#a4': { state: 'not_found' },
    };
    renderSection();

    expect(within(cardFor('ASSET#a1')).getByText('Harbour at dawn')).toBeInTheDocument();
    expect(within(cardFor('ASSET#a1')).getByTestId('open-item')).toBeInTheDocument();

    const trashed = cardFor('ASSET#a2');
    expect(within(trashed).getByTestId('item-trashed-badge')).toBeInTheDocument();
    expect(trashed.querySelector('img')).toBeNull();
    expect(within(trashed).queryByTestId('open-item')).toBeNull();

    const noAccess = cardFor('ASSET#a3');
    expect(noAccess).toHaveAttribute('data-state', 'no_access');
    expect(noAccess.textContent).not.toContain('secret-3');
    expect(noAccess.querySelector('img')).toBeNull();

    expect(cardFor('ASSET#a4')).toHaveAttribute('data-state', 'not_found');
  });

  it('shows an entity by name and a segment with its range', () => {
    setList([entry('ENTITY#e1', 'e1'), entry('ASEG#a1#T#0000000065000000#0000000125000000', 'a1')]);
    h.hydrated = {
      'ENTITY#e1': {
        state: 'found',
        summary: { kind: 'entity', id: 'e1', entityTypeId: 't', name: 'Casey', status: null },
      },
      'ASEG#a1#T#0000000065000000#0000000125000000': asset('a1', 'Interview'),
    };
    renderSection();
    expect(within(cardFor('ENTITY#e1')).getByText('Casey')).toBeInTheDocument();
    expect(within(cardFor('ENTITY#e1')).queryByTestId('open-item')).toBeNull();
    const segment = cardFor('ASEG#a1#T#0000000065000000#0000000125000000');
    expect(within(segment).getByTestId('item-segment')).toHaveTextContent('1:05–2:05');
  });
});

describe('loading, empty and error', () => {
  it('shows a loading state', () => {
    setList([], { isLoading: true, data: undefined });
    renderSection();
    expect(screen.getByTestId('items-loading')).toBeInTheDocument();
  });

  it('shows the empty state with a way to add for a contributor', () => {
    setList([]);
    renderSection();
    expect(screen.getByTestId('items-empty')).toBeInTheDocument();
  });

  it('shows an error with Retry that refetches', async () => {
    const refetch = vi.fn();
    setList([], { isError: true, data: undefined, refetch });
    renderSection();
    expect(screen.getByTestId('items-error')).toBeInTheDocument();
    await userEvent.click(screen.getByRole('button', { name: /retry/i }));
    expect(refetch).toHaveBeenCalled();
  });
});

describe('permissions', () => {
  it('hides remove and reorder from someone who can only view', () => {
    setList([entry('ASSET#a1', 'a1')]);
    h.hydrated = { 'ASSET#a1': asset('a1', 'One') };
    renderSection({ canContribute: false });
    expect(screen.queryByTestId('remove-item')).toBeNull();
    expect(cardFor('ASSET#a1')).toHaveAttribute('draggable', 'false');
  });
});

describe('removal', () => {
  it('removes one item by its ref key', async () => {
    setList([entry('ASSET#a1', 'a1')]);
    h.hydrated = { 'ASSET#a1': asset('a1', 'One') };
    renderSection();
    await userEvent.click(screen.getByTestId('remove-item'));
    expect(h.removeMutateAsync).toHaveBeenCalledWith({
      collectionId: 'c1',
      data: { refKeys: ['ASSET#a1'] },
    });
  });

  it('removes the selected items together from the bulk bar', async () => {
    setList([entry('ASSET#a1', 'a1'), entry('ASSET#a2', 'a2'), entry('ASSET#a3', 'a3')]);
    h.hydrated = {
      'ASSET#a1': asset('a1', 'One'),
      'ASSET#a2': asset('a2', 'Two'),
      'ASSET#a3': asset('a3', 'Three'),
    };
    renderSection();
    expect(screen.queryByTestId('bulk-selection-bar')).toBeNull();

    await userEvent.click(within(cardFor('ASSET#a1')).getByRole('checkbox'));
    await userEvent.click(within(cardFor('ASSET#a3')).getByRole('checkbox'));
    expect(screen.getByTestId('bulk-count')).toHaveTextContent('2');

    await userEvent.click(screen.getByTestId('bulk-remove'));
    expect(h.removeMutateAsync).toHaveBeenCalledTimes(1);
    const call = h.removeMutateAsync.mock.calls[0][0];
    expect([...call.data.refKeys].sort()).toEqual(['ASSET#a1', 'ASSET#a3']);
  });

  it('mounts the itemMenu slot per card and the bulkBar slot with the selection', async () => {
    setList([entry('ASSET#a1', 'a1'), entry('ASSET#a2', 'a2')]);
    h.hydrated = { 'ASSET#a1': asset('a1', 'One'), 'ASSET#a2': asset('a2', 'Two') };
    renderSection({ withSummary: true });

    const menus = screen.getAllByTestId('slot-itemMenu');
    expect(menus.map((m) => m.getAttribute('data-selection'))).toEqual(['ASSET#a1', 'ASSET#a2']);

    await userEvent.click(within(cardFor('ASSET#a2')).getByRole('checkbox'));
    expect(screen.getByTestId('slot-bulkBar')).toHaveAttribute('data-selection', 'ASSET#a2');
  });

  it('mounts no action slot without a collection summary or in search mode', async () => {
    setList([entry('ASSET#a1', 'a1')]);
    h.hydrated = { 'ASSET#a1': asset('a1', 'One') };
    const view = renderSection();
    expect(screen.queryByTestId('slot-itemMenu')).toBeNull();
    view.unmount();

    h.useContentSearch.mockReturnValue({
      isLoading: false,
      isError: false,
      hasNextPage: false,
      isFetchingNextPage: false,
      fetchNextPage: vi.fn(),
      refetch: vi.fn(),
      data: { pages: [{ items: [{ documentKind: 'asset', assetId: 'h1', title: 'Hit' }] }] },
    });
    renderSection({ withSummary: true });
    await userEvent.type(screen.getByTestId('items-search'), 'hit');
    await waitFor(() => expect(screen.getByText('Hit')).toBeInTheDocument());
    expect(screen.queryByTestId('slot-itemMenu')).toBeNull();
  });

  it('sends a selection above the per-call limit in several calls', async () => {
    const many = Array.from({ length: 251 }, (_, i) => entry(`ASSET#a${i}`, `a${i}`));
    setList(many);
    renderSection();
    // Select all through the range controller: click the first, shift-click the last.
    const first = within(cardFor('ASSET#a0')).getByRole('checkbox');
    await userEvent.click(first);
    const last = cardFor('ASSET#a250');
    await userEvent.keyboard('{Shift>}');
    fireEvent.click(within(last).getByRole('article'), { shiftKey: true });
    await userEvent.keyboard('{/Shift}');
    await waitFor(() => expect(screen.getByTestId('bulk-count')).toHaveTextContent('251'));
    await userEvent.click(screen.getByTestId('bulk-remove'));
    await waitFor(() => expect(h.removeMutateAsync).toHaveBeenCalledTimes(2));
    expect(h.removeMutateAsync.mock.calls[0][0].data.refKeys).toHaveLength(250);
    expect(h.removeMutateAsync.mock.calls[1][0].data.refKeys).toHaveLength(1);
  });

  it('offers to add the selection to another collection', async () => {
    setList([entry('ASSET#a1', 'a1')]);
    h.hydrated = { 'ASSET#a1': asset('a1', 'One') };
    renderSection();
    await userEvent.click(within(cardFor('ASSET#a1')).getByRole('checkbox'));
    await userEvent.click(screen.getByTestId('bulk-copy'));
    expect(screen.getByTestId('copy-dialog')).toHaveTextContent('1');
  });
});

describe('reordering', () => {
  const three = () => {
    setList([entry('ASSET#a', 'a'), entry('ASSET#b', 'b'), entry('ASSET#c', 'c')]);
    h.hydrated = {
      'ASSET#a': asset('a', 'A'),
      'ASSET#b': asset('b', 'B'),
      'ASSET#c': asset('c', 'C'),
    };
  };

  it('moves an item one place later with Alt+Arrow, between its new neighbours', () => {
    three();
    renderSection();
    fireEvent.keyDown(cardFor('ASSET#a'), { key: 'ArrowRight', altKey: true });
    expect(h.moveMutate).toHaveBeenCalledWith(
      { collectionId: 'c1', refKey: 'ASSET#a', data: { after: 'ASSET#b', before: 'ASSET#c' } },
      expect.anything()
    );
  });

  it('does nothing at the edge', () => {
    three();
    renderSection();
    fireEvent.keyDown(cardFor('ASSET#a'), { key: 'ArrowLeft', altKey: true });
    expect(h.moveMutate).not.toHaveBeenCalled();
  });

  it('drops a card before another with after and before from its neighbours', () => {
    three();
    renderSection();
    const data: Record<string, string> = {};
    const dataTransfer = {
      types: ['application/x-collection-item-refkeys'],
      effectAllowed: '',
      setData: (type: string, value: string) => {
        data[type] = value;
      },
      getData: (type: string) => data[type] ?? '',
    };
    fireEvent.dragStart(cardFor('ASSET#c'), { dataTransfer });
    fireEvent.drop(cardFor('ASSET#b'), { dataTransfer });
    expect(h.moveMutate).toHaveBeenCalledWith(
      { collectionId: 'c1', refKey: 'ASSET#c', data: { after: 'ASSET#a', before: 'ASSET#b' } },
      expect.anything()
    );
  });

  it('adds items dragged from another collection instead of reordering', () => {
    three();
    renderSection();
    const dataTransfer = {
      types: ['application/x-collection-item-refkeys'],
      getData: () => JSON.stringify({ collectionId: 'other', refKeys: ['ASSET#z'] }),
    };
    fireEvent.drop(screen.getByTestId('items-dropzone'), { dataTransfer });
    expect(h.moveMutate).not.toHaveBeenCalled();
    expect(h.addMutate).toHaveBeenCalledWith(
      { collectionId: 'c1', data: { items: [{ kind: 'asset', assetId: 'z' }] } },
      expect.anything()
    );
  });

  it('adds assets dragged from the asset bin', () => {
    three();
    renderSection();
    const payload = JSON.stringify({
      items: [{ ref: { kind: 'asset', assetId: 'bin-1' }, kind: 'video' }],
    });
    const dataTransfer = {
      types: ['application/x-medialake-timeline-asset'],
      getData: (type: string) => (type === 'application/x-medialake-timeline-asset' ? payload : ''),
    };
    fireEvent.drop(screen.getByTestId('items-dropzone'), { dataTransfer });
    expect(h.addMutate).toHaveBeenCalledWith(
      { collectionId: 'c1', data: { items: [{ kind: 'asset', assetId: 'bin-1' }] } },
      expect.anything()
    );
  });

  it('ignores a drop from a viewer', () => {
    three();
    renderSection({ canContribute: false });
    const dataTransfer = {
      types: ['application/x-medialake-timeline-asset'],
      getData: () =>
        JSON.stringify({ items: [{ ref: { kind: 'asset', assetId: 'x' }, kind: 'video' }] }),
    };
    fireEvent.drop(screen.getByTestId('items-dropzone'), { dataTransfer });
    expect(h.addMutate).not.toHaveBeenCalled();
  });
});

describe('search and sort within the collection', () => {
  it('stays on the collection order until a query or sort is chosen', () => {
    setList([entry('ASSET#a1', 'a1')]);
    renderSection();
    expect(h.useCollectionItems).toHaveBeenCalledWith('c1', { enabled: true });
    expect(h.useContentSearch.mock.calls[0][3]).toEqual({ enabled: false });
  });

  it('searches with filters.collectionId once a query is typed, and shows the hits', async () => {
    setList([entry('ASSET#a1', 'a1')]);
    h.useContentSearch.mockReturnValue({
      isLoading: false,
      isError: false,
      hasNextPage: false,
      isFetchingNextPage: false,
      fetchNextPage: vi.fn(),
      refetch: vi.fn(),
      data: {
        pages: [{ items: [{ documentKind: 'asset', assetId: 'hit-1', title: 'Sunset hit' }] }],
      },
    });
    renderSection();
    await userEvent.type(screen.getByTestId('items-search'), 'sunset');
    await waitFor(() => expect(screen.getByText('Sunset hit')).toBeInTheDocument());
    const last = h.useContentSearch.mock.calls[h.useContentSearch.mock.calls.length - 1];
    expect(last[0]).toEqual({ query: 'sunset', collectionId: 'c1' });
    expect(last[3]).toEqual({ enabled: true });
    expect(screen.getByTestId('items-search-note')).toBeInTheDocument();
    // A search result cannot be reordered or removed from here.
    expect(screen.queryByTestId('remove-item')).toBeNull();
  });

  it('says nothing matches when the search is empty', async () => {
    setList([]);
    renderSection();
    await userEvent.type(screen.getByTestId('items-search'), 'zzz');
    await waitFor(() => expect(screen.getByTestId('items-empty')).toHaveTextContent(/matches/i));
  });
});
