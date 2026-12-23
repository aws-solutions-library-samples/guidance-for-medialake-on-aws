/**
 * CollectionDetailRoute: the screen's own decisions. Its parts (header, grid, excluded panel)
 * have their own tests, so they are stubbed here.
 */

import { beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import type { ReactNode } from 'react';

const h = vi.hoisted(() => ({
  collection: { data: undefined as unknown, isLoading: false },
  rules: { data: [] as unknown[] },
  live: vi.fn(),
  recoverMutate: vi.fn(),
  items: vi.fn(),
  settingUp: '' as string,
  children: vi.fn(),
  rulesHook: vi.fn(),
  readArgs: vi.fn(),
  ancestorArgs: vi.fn(),
  excluded: vi.fn(),
}));

vi.mock('@tanstack/react-router', () => ({
  useNavigate: () => vi.fn(),
  Link: ({ children, ...rest }: { children: ReactNode }) => <a {...(rest as object)}>{children}</a>,
}));

vi.mock('../../api', () => ({
  isSettingUp: (id: string) => h.settingUp === id,
  useCollection: (...args: unknown[]) => {
    h.readArgs(...args);
    return h.collection;
  },
  useCollectionAncestors: (...args: unknown[]) => {
    h.ancestorArgs(...args);
    return { data: [] };
  },
  useCollectionChildren: (...args: unknown[]) => {
    h.children(...args);
    return { data: undefined, hasNextPage: false };
  },
  useCollectionRules: (...args: unknown[]) => {
    h.rulesHook(...args);
    return h.rules;
  },
  useFavoriteCollectionIds: () => new Set<string>(),
  useRecoverCollection: () => ({ mutate: h.recoverMutate, isPending: false }),
  useSetCollectionFavorite: () => ({ mutate: vi.fn() }),
}));
vi.mock('../../realtime', () => ({ useCollectionLive: h.live }));
vi.mock('../../components', () => ({
  CollectionFormDialog: () => null,
  CollectionRulesDialog: () => null,
  DeleteCollectionDialog: () => null,
  MoveCollectionDialog: () => null,
  ShareCollectionDialog: () => null,
}));
vi.mock('../../actions', () => ({
  CollectionActionSlot: ({ slot, collection }: { slot: string; collection: { id: string } }) => (
    <div data-testid={`slot-${slot}`} data-collection={collection.id} />
  ),
}));
vi.mock('../CollectionHeader', () => ({ CollectionHeader: () => <div data-testid="header" /> }));
vi.mock('../ItemsSection', () => ({
  ItemsSection: (props: unknown) => {
    h.items(props);
    return <div data-testid="items" />;
  },
}));
// The reference-library panel owns its own queries (Models service); covered separately.
vi.mock('../../components/LibraryPreparePanel', () => ({
  LibraryPreparePanel: () => null,
}));
vi.mock('../ExcludedItemsPanel', () => ({
  ExcludedItemsPanel: (props: unknown) => {
    h.excluded(props);
    return <div data-testid="excluded" />;
  },
}));

import { makeCollection } from '../../__tests__/fixtures';
import { CollectionDetailRoute } from '../CollectionDetailRoute';

beforeEach(() => {
  vi.clearAllMocks();
  h.collection = { data: makeCollection({ id: 'c1' }), isLoading: false };
  h.rules = { data: [] };
});

describe('CollectionDetailRoute', () => {
  it('names a 403 as expected on the collection and ancestors reads: the page says it itself', () => {
    render(<CollectionDetailRoute collectionId="c1" />);
    expect(h.readArgs).toHaveBeenCalledWith('c1', [403]);
    expect(h.ancestorArgs).toHaveBeenCalledWith('c1', [403]);
  });

  it('subscribes to the collection channel', () => {
    render(<CollectionDetailRoute collectionId="c1" />);
    expect(h.live).toHaveBeenCalledWith('c1');
  });

  it('mounts the toolbar slot and hands the summary to the grid', () => {
    render(<CollectionDetailRoute collectionId="c1" />);
    expect(screen.getByTestId('slot-toolbar')).toHaveAttribute('data-collection', 'c1');
    expect(h.items.mock.calls[0][0]).toMatchObject({ summary: { id: 'c1' } });
  });

  it('shows a loading state, then not-found for an unreadable collection', () => {
    h.collection = { data: undefined, isLoading: true };
    const { rerender } = render(<CollectionDetailRoute collectionId="c1" />);
    expect(screen.getByTestId('detail-loading')).toBeInTheDocument();
    h.collection = { data: undefined, isLoading: false };
    rerender(<CollectionDetailRoute collectionId="c1" />);
    expect(screen.getByTestId('detail-not-found')).toBeInTheDocument();
  });

  it('says a new collection is being set up while its first reads are retried', () => {
    h.collection = { data: undefined, isLoading: true };
    h.settingUp = 'c1';
    render(<CollectionDetailRoute collectionId="c1" />);
    expect(screen.getByTestId('detail-setting-up')).toHaveTextContent(
      'Setting up your new collection'
    );
    h.settingUp = '';
  });

  it('shows no setting-up note for a collection this client did not just create', () => {
    h.collection = { data: undefined, isLoading: true };
    render(<CollectionDetailRoute collectionId="c1" />);
    expect(screen.queryByTestId('detail-setting-up')).toBeNull();
  });

  it('lets a contributor change items and an owner see the actions', () => {
    render(<CollectionDetailRoute collectionId="c1" />);
    expect(h.items).toHaveBeenCalledWith(expect.objectContaining({ canContribute: true }));
    expect(screen.getByTestId('detail-delete')).toBeInTheDocument();
  });

  it('gives a viewer a read-only screen', () => {
    h.collection = {
      data: makeCollection({
        id: 'c1',
        myPermission: { level: 'viewer', sourceId: null, inherited: false, canDelete: false },
      }),
      isLoading: false,
    };
    render(<CollectionDetailRoute collectionId="c1" />);
    expect(h.items).toHaveBeenCalledWith(expect.objectContaining({ canContribute: false }));
    expect(screen.queryByTestId('detail-delete')).toBeNull();
    expect(screen.queryByTestId('detail-edit')).toBeNull();
  });

  it('shows "Removed by you" only for a collection with rules', () => {
    const { unmount } = render(<CollectionDetailRoute collectionId="c1" />);
    expect(screen.queryByTestId('excluded')).toBeNull();
    unmount();
    h.rules = { data: [{ ruleId: 'r1', name: 'Rule', state: 'active' }] };
    render(<CollectionDetailRoute collectionId="c1" />);
    expect(screen.getByTestId('excluded')).toBeInTheDocument();
  });

  it('shows a deleted collection as read-only with Recover for someone who may delete', async () => {
    h.collection = {
      data: makeCollection({ id: 'c1', status: 'deleted', deletedAt: '2026-12-10T00:00:00Z' }),
      isLoading: false,
    };
    render(<CollectionDetailRoute collectionId="c1" />);
    expect(screen.getByTestId('detail-deleted-banner')).toBeInTheDocument();
    expect(screen.queryByTestId('detail-edit')).toBeNull();
    await userEvent.click(screen.getByTestId('detail-recover'));
    expect(h.recoverMutate).toHaveBeenCalledWith('c1', expect.anything());
  });

  it('shows a collection under a deleted one without Recover', () => {
    h.collection = { data: makeCollection({ id: 'c1', status: 'deleted' }), isLoading: false };
    render(<CollectionDetailRoute collectionId="c1" />);
    expect(screen.getByTestId('detail-deleted-banner')).toHaveTextContent(
      /collection above this one is deleted/
    );
    expect(screen.queryByTestId('detail-recover')).toBeNull();
  });

  it('shows a deleted collection without asking for its items, rules or children', () => {
    h.collection = {
      data: makeCollection({ id: 'c1', status: 'deleted' }),
      isLoading: false,
    };
    h.rules = { data: [{ ruleId: 'r1', name: 'Rule', state: 'active' }] };
    render(<CollectionDetailRoute collectionId="c1" />);
    expect(screen.getByTestId('detail-deleted-banner')).toBeInTheDocument();
    expect(screen.getByTestId('detail-deleted-contents')).toBeInTheDocument();
    expect(h.items).not.toHaveBeenCalled();
    expect(screen.queryByTestId('items')).toBeNull();
    expect(screen.queryByTestId('excluded')).toBeNull();
    expect(h.children).toHaveBeenCalledWith('c1', { enabled: false });
    expect(h.rulesHook).toHaveBeenCalledWith('c1', { enabled: false });
  });

  it('reads the contents of a live collection', () => {
    render(<CollectionDetailRoute collectionId="c1" />);
    expect(h.children).toHaveBeenCalledWith('c1', { enabled: true });
    expect(h.rulesHook).toHaveBeenCalledWith('c1', { enabled: true });
  });
});
