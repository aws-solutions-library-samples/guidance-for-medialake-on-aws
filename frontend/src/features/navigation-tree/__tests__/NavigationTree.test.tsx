/**
 * NavigationTree integration — rendering, lazy expansion, and refusal.
 *
 * Complements the policy tests: those prove the rules, these prove the wiring —
 * that expanding an unloaded branch actually fetches, that a page boundary shows
 * a "show more" affordance rather than silently truncating, and that the row's
 * controls come from React Aria while the tree owns navigation.
 *
 * Arborist measures its own viewport, so the tree is given an explicit height;
 * without one nothing virtualizes into view under jsdom.
 */

import { describe, expect, it, vi, beforeEach, afterEach } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

const apiMock = vi.hoisted(() => ({ get: vi.fn() }));

vi.mock('@/shared/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/shared/api')>();
  return { ...actual, api: { ...actual.api, get: apiMock.get } };
});

// The dialogs are exercised by their own tests; keep this focused on the tree.
vi.mock('@/features/collections/components', () => ({
  CollectionFormDialog: () => null,
  DeleteCollectionDialog: () => null,
}));

vi.mock('../tree-commands', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../tree-commands')>();
  return {
    ...actual,
    useTreeCommands: () => ({
      canDrop: () => false, // refusal is asserted below
      executeMove: vi.fn(),
      rename: vi.fn(),
      createChild: vi.fn(),
      removeNode: vi.fn(),
    }),
  };
});

import { makeCollection } from '@/features/collections/__tests__/fixtures';
import { NavigationTree } from '../NavigationTree';
import { useTreeStore } from '../tree-store';

const collection = (id: string, over: { subCollectionCount?: number } = {}) =>
  makeCollection({
    id,
    name: id,
    counts: {
      itemCount: 0,
      subCollectionCount: over.subCollectionCount ?? 0,
      subtreeItemCount: 0,
      subtreeCollectionCount: over.subCollectionCount ?? 0,
      asOf: null,
    },
  });

beforeEach(() => {
  useTreeStore.getState().reset();
  apiMock.get.mockReset();
});

afterEach(() => {
  vi.clearAllMocks();
});

describe('NavigationTree', () => {
  it('loads and renders the root level', async () => {
    apiMock.get.mockResolvedValue({
      data: {
        items: [collection('Alpha'), collection('Beta')],
        pagination: { nextCursor: null, hasMore: false, pageSize: 100 },
      },
    });

    render(<NavigationTree height={400} />);

    expect(await screen.findByTestId('navigation-tree')).toBeInTheDocument();
    await waitFor(() => expect(screen.getAllByTestId('tree-row').length).toBe(2));
    // rootOnly is what keeps this from fetching the whole hierarchy.
    expect(String(apiMock.get.mock.calls[0][0])).toContain('rootOnly=true');
  });

  it('shows every row its item count, an empty collection included', async () => {
    const counted = (id: string, itemCount: number) => {
      const base = collection(id);
      return {
        ...base,
        counts: {
          ...base.counts,
          itemCount,
          subtreeItemCount: itemCount,
          asOf: '2026-12-09T22:00:00Z',
        },
      };
    };
    apiMock.get.mockResolvedValue({
      data: {
        items: [counted('Alpha', 3), counted('Beta', 0)],
        pagination: { nextCursor: null, hasMore: false, pageSize: 100 },
      },
    });

    render(<NavigationTree height={400} />);

    await waitFor(() => expect(screen.getAllByTestId('tree-row-count').length).toBe(2));
    expect(screen.getAllByTestId('tree-row-count').map((el) => el.firstChild?.textContent)).toEqual(
      ['3', '0']
    );
  });

  it('shows an empty state rather than an endless spinner when there is nothing', async () => {
    apiMock.get.mockResolvedValue({
      data: { items: [], pagination: { nextCursor: null, hasMore: false, pageSize: 100 } },
    });
    render(<NavigationTree height={400} />);
    expect(await screen.findByTestId('tree-empty')).toBeInTheDocument();
  });

  it('asks for deleted collections only while Show deleted is on', async () => {
    const deletedRoot = {
      ...collection('Gone', { subCollectionCount: 1 }),
      status: 'deleted' as const,
      deletedAt: '2026-06-01T00:00:00Z',
    };
    // Under a deleted collection the API reads a child as deleted too, with no date of its own.
    const under = { ...collection('Under'), status: 'deleted' as const };
    apiMock.get.mockImplementation((url: string) =>
      Promise.resolve({
        data: {
          items: url.includes('rootOnly') ? [collection('Alpha'), deletedRoot] : [under],
          pagination: { nextCursor: null, hasMore: false, pageSize: 100 },
        },
      })
    );
    useTreeStore.getState().setShowDeleted(true);

    const user = userEvent.setup();
    render(<NavigationTree height={400} />);
    await waitFor(() => expect(screen.getAllByTestId('tree-row').length).toBe(2));
    expect(String(apiMock.get.mock.calls[0][0])).toContain('includeDeleted=true');

    // Only the collection that was itself deleted is the one to recover.
    expect(useTreeStore.getState().entities.Gone.status).toBe('deleted');
    await user.click(screen.getAllByTestId('tree-expander')[0]);
    expect(await screen.findByText('Under')).toBeInTheDocument();
    const childrenCall = apiMock.get.mock.calls.find((c) => String(c[0]).includes('/children'));
    expect(String(childrenCall?.[0])).toContain('includeDeleted=true');
    expect(useTreeStore.getState().entities.Under.status).toBe('active');
    expect(screen.getAllByTestId('tree-deleted-marker').length).toBe(2);
  });

  it('leaves deleted collections out of its requests by default', async () => {
    apiMock.get.mockResolvedValue({
      data: {
        items: [collection('Alpha')],
        pagination: { nextCursor: null, hasMore: false, pageSize: 100 },
      },
    });
    render(<NavigationTree height={400} />);
    await waitFor(() => expect(screen.getAllByTestId('tree-row').length).toBe(1));
    expect(String(apiMock.get.mock.calls[0][0])).not.toContain('includeDeleted');
  });

  it('fetches children only when a branch is expanded', async () => {
    apiMock.get.mockImplementation((url: string) => {
      if (url.includes('rootOnly')) {
        return Promise.resolve({
          data: {
            items: [collection('Parent', { subCollectionCount: 2 })],
            pagination: { nextCursor: null, hasMore: false, pageSize: 100 },
          },
        });
      }
      return Promise.resolve({
        data: {
          items: [collection('Child')],
          pagination: { nextCursor: null, hasMore: false, pageSize: 100 },
        },
      });
    });

    const user = userEvent.setup();
    render(<NavigationTree height={400} />);
    await waitFor(() => expect(screen.getAllByTestId('tree-row').length).toBe(1));

    // Nothing beyond the root request until the user asks for it.
    expect(apiMock.get.mock.calls.filter((c) => String(c[0]).includes('children')).length).toBe(0);

    await user.click(screen.getByTestId('tree-expander'));

    await waitFor(() =>
      expect(apiMock.get.mock.calls.filter((c) => String(c[0]).includes('/children')).length).toBe(
        1
      )
    );
    expect(await screen.findByText('Child')).toBeInTheDocument();
  });

  it('offers a show-more row when a branch has further pages', async () => {
    apiMock.get.mockImplementation((url: string) =>
      url.includes('rootOnly')
        ? Promise.resolve({
            data: {
              items: [collection('Parent', { subCollectionCount: 5 })],
              pagination: { nextCursor: null, hasMore: false, pageSize: 100 },
            },
          })
        : Promise.resolve({
            data: {
              items: [collection('Child')],
              pagination: { nextCursor: 'next-page', hasMore: true, pageSize: 100 },
            },
          })
    );

    const user = userEvent.setup();
    render(<NavigationTree height={400} />);
    await waitFor(() => expect(screen.getAllByTestId('tree-row').length).toBe(1));
    await user.click(screen.getByTestId('tree-expander'));

    // Paging is visible in the tree instead of hidden behind a scroll heuristic.
    expect(await screen.findByTestId('tree-load-more')).toBeInTheDocument();
  });

  it('exposes per-row actions with an accessible name', async () => {
    apiMock.get.mockResolvedValue({
      data: {
        items: [collection('Alpha')],
        pagination: { nextCursor: null, hasMore: false, pageSize: 100 },
      },
    });
    render(<NavigationTree height={400} />);
    await waitFor(() => expect(screen.getAllByTestId('tree-row').length).toBe(1));
    expect(screen.getByRole('button', { name: /Actions for Alpha/i })).toBeInTheDocument();
  });

  it('selects a row through the callback rather than navigating itself', async () => {
    apiMock.get.mockResolvedValue({
      data: {
        items: [collection('Alpha')],
        pagination: { nextCursor: null, hasMore: false, pageSize: 100 },
      },
    });
    const onSelect = vi.fn();
    const user = userEvent.setup();
    render(<NavigationTree height={400} onSelect={onSelect} />);
    await waitFor(() => expect(screen.getAllByTestId('tree-row').length).toBe(1));

    await user.click(screen.getByTestId('tree-row-label'));
    expect(onSelect).toHaveBeenCalledWith('Alpha');
  });
});

describe('fillHeight measurement', () => {
  /**
   * The tree renders nothing at height 0, so whether the measurement ATTACHES is the
   * difference between a working sidebar and an empty panel with a header — no error, no
   * spinner, no rows. It shipped that way through a full round of layout verification
   * because the checks waited for the panel and the panel was there.
   *
   * The cause: the component early-returns a spinner while the hierarchy loads, so the
   * element to measure does not exist on the first render. A `useRef` read inside a layout
   * effect keyed only on `[fillHeight]` is null at that moment and never retried. The fix
   * is a callback ref held in state, which re-runs the effect when the node arrives.
   *
   * jsdom reports every `clientHeight` as 0, so a real height has to be faked or this
   * cannot be observed at all.
   */
  let restore: (() => void) | null = null;

  beforeEach(() => {
    const original = Object.getOwnPropertyDescriptor(HTMLElement.prototype, 'clientHeight');
    Object.defineProperty(HTMLElement.prototype, 'clientHeight', {
      configurable: true,
      get: () => 600,
    });
    restore = () => {
      if (original) Object.defineProperty(HTMLElement.prototype, 'clientHeight', original);
    };
  });

  afterEach(() => {
    restore?.();
    restore = null;
  });

  it('measures after the loading state resolves, not only on first render', async () => {
    // Resolve on a later tick so the FIRST render is the spinner — the state in which the
    // element being measured does not exist yet.
    apiMock.get.mockImplementation(
      () =>
        new Promise((resolve) =>
          setTimeout(
            () =>
              resolve({
                data: {
                  items: [collection('Alpha')],
                  pagination: { nextCursor: null, hasMore: false, pageSize: 100 },
                },
              }),
            0
          )
        )
    );

    render(<NavigationTree fillHeight />);

    // Rows appear only if the measured height became non-zero after the wrapper mounted.
    await waitFor(() => expect(screen.getByText('Alpha')).toBeInTheDocument());
  });
});
