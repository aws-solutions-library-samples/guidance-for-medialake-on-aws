/**
 * Collections UI dialogs.
 *
 * These tests target the behaviours that come from real API constraints — the
 * ones that would silently regress into a broken or misleading UI:
 *
 * * a parent with children cannot be deleted without an explicit cascade choice
 *   (the API returns 400 HAS_CHILDREN otherwise, so enabling the button would
 *   only produce an error the user cannot act on);
 * * membership type and collection type are fixed at creation, so edit must not
 *   offer to change them;
 * * a rule preview that could not run must NOT be shown as "0 matches", because
 *   that reads as "nothing matches" and invites saving a rule that empties the
 *   collection;
 * * the move picker must not offer a move the backend would reject.
 */

import { describe, expect, it, vi, beforeEach } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import type { ReactNode } from 'react';

const mocks = vi.hoisted(() => ({
  create: vi.fn(),
  update: vi.fn(),
  del: vi.fn(),
  preview: vi.fn(),
  evaluate: vi.fn(),
  createRule: vi.fn(),
  deleteRule: vi.fn(),
  move: vi.fn(),
  addShare: vi.fn(),
  removeShare: vi.fn(),
  setCoverArt: vi.fn(),
  clearCoverArt: vi.fn(),
  members: [] as unknown[],
  rules: [] as unknown[],
  collections: [] as unknown[],
  types: [{ typeId: 'default', name: 'Default' }],
}));

const asMutation = (fn: ReturnType<typeof vi.fn>) => ({
  mutate: fn,
  // The cover picker awaits its mutations, so the fake needs the async form
  // too — a bare `mutate` made it throw on click rather than fail an assertion.
  mutateAsync: fn,
  isPending: false,
});

vi.mock('@/features/collections/api', () => ({
  useCreateCollection: () => asMutation(mocks.create),
  useUpdateCollection: () => asMutation(mocks.update),
  useDeleteCollectionWithCascade: () => asMutation(mocks.del),
  useCollectionTypes: () => ({ data: mocks.types }),
  useCollectionMembers: () => ({ data: mocks.members, isLoading: false }),
  useAddCollectionMemberShare: () => asMutation(mocks.addShare),
  useRemoveCollectionMemberShare: () => asMutation(mocks.removeShare),
  useCollectionRules: () => ({ data: mocks.rules, isLoading: false }),
  useCreateCollectionRule: () => asMutation(mocks.createRule),
  useDeleteCollectionRule: () => asMutation(mocks.deleteRule),
  usePreviewCollectionRule: () => asMutation(mocks.preview),
  useEvaluateCollectionRules: () => asMutation(mocks.evaluate),
  useCollections: () => ({ data: mocks.collections }),
  useMoveCollection: () => asMutation(mocks.move),
  // The form dialog now embeds the cover picker, which reads the collection's
  // assets to offer them as a cover and writes art through its own routes (cover
  // art is image bytes, not a field on this form's patch).
  useCollectionItems: () => ({ data: [], isLoading: false }),
  useSetCollectionCoverArt: () => asMutation(mocks.setCoverArt),
  useClearCollectionCoverArt: () => asMutation(mocks.clearCoverArt),
}));

vi.mock('@/features/dashboard/hooks/useFavoriteEnrichment', () => ({
  useAssetDisplayEnrichment: () => ({
    byItemId: new Map(),
    unavailableIds: new Set<string>(),
    isEnriching: false,
  }),
}));

import { CollectionFormDialog } from '../CollectionFormDialog';
import { DeleteCollectionDialog } from '../DeleteCollectionDialog';
import { CollectionRulesDialog } from '../CollectionRulesDialog';
import { MoveCollectionDialog } from '../MoveCollectionDialog';

function wrap(ui: ReactNode) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={qc}>{ui}</QueryClientProvider>);
}

beforeEach(() => {
  Object.values(mocks).forEach((m) => {
    if (typeof m === 'function' && 'mockReset' in m) (m as ReturnType<typeof vi.fn>).mockReset();
  });
  mocks.members = [];
  mocks.rules = [];
  mocks.collections = [];
});

describe('CollectionFormDialog — create', () => {
  it('refuses to submit an empty name', async () => {
    wrap(<CollectionFormDialog isOpen onClose={() => {}} />);
    expect(await screen.findByTestId('collection-submit')).toBeDisabled();
    expect(mocks.create).not.toHaveBeenCalled();
  });

  it('creates with the entered name and chosen membership', async () => {
    const user = userEvent.setup();
    wrap(<CollectionFormDialog isOpen onClose={() => {}} />);

    await user.type(screen.getByTestId('collection-name-input'), 'Campaign');
    await user.click(screen.getByTestId('collection-submit'));

    expect(mocks.create).toHaveBeenCalledTimes(1);
    const [payload] = mocks.create.mock.calls[0];
    expect(payload).toMatchObject({ name: 'Campaign', membershipType: 'manual' });
  });

  it('trims the name so a whitespace-only name cannot be submitted', async () => {
    const user = userEvent.setup();
    wrap(<CollectionFormDialog isOpen onClose={() => {}} />);
    await user.type(screen.getByTestId('collection-name-input'), '   ');
    expect(screen.getByTestId('collection-submit')).toBeDisabled();
  });

  it('passes the parent through when creating inside another collection', async () => {
    const user = userEvent.setup();
    wrap(<CollectionFormDialog isOpen onClose={() => {}} parentCollectionId="parent-1" />);
    await user.type(screen.getByTestId('collection-name-input'), 'Child');
    await user.click(screen.getByTestId('collection-submit'));
    expect(mocks.create.mock.calls[0][0]).toMatchObject({ parentCollectionId: 'parent-1' });
  });
});

describe('CollectionFormDialog — edit', () => {
  const existing = {
    collectionId: 'c-1',
    name: 'Existing',
    description: 'desc',
    membershipType: 'dynamic' as const,
    collectionTypeId: 'default',
    assetCount: 0,
    subCollectionCount: 0,
    isShared: false,
    isFavorite: false,
  };

  it('seeds the form from the collection', async () => {
    wrap(<CollectionFormDialog isOpen onClose={() => {}} collection={existing as never} />);
    expect(await screen.findByTestId('collection-name-input')).toHaveValue('Existing');
  });

  it('does not offer to change membership type — it is fixed at creation', async () => {
    wrap(<CollectionFormDialog isOpen onClose={() => {}} collection={existing as never} />);
    expect(await screen.findByTestId('collection-membership-select')).toBeDisabled();
  });

  it('updates with the id and the patch shape the hook expects', async () => {
    const user = userEvent.setup();
    wrap(<CollectionFormDialog isOpen onClose={() => {}} collection={existing as never} />);
    const name = screen.getByTestId('collection-name-input');
    await user.clear(name);
    await user.type(name, 'Renamed');
    await user.click(screen.getByTestId('collection-submit'));

    expect(mocks.update).toHaveBeenCalledTimes(1);
    const [payload] = mocks.update.mock.calls[0];
    expect(payload).toMatchObject({ id: 'c-1', data: { name: 'Renamed' } });
  });

  it('does NOT put the id in the request body', async () => {
    // The id is the path parameter. The API forbids extra body fields, so sending
    // it produced `400 id: Extra inputs are not permitted` and the rename
    // silently did nothing from the user's point of view.
    const user = userEvent.setup();
    wrap(<CollectionFormDialog isOpen onClose={() => {}} collection={existing as never} />);
    const name = screen.getByTestId('collection-name-input');
    await user.clear(name);
    await user.type(name, 'Renamed');
    await user.click(screen.getByTestId('collection-submit'));

    const [payload] = mocks.update.mock.calls[0];
    expect(payload.data).not.toHaveProperty('id');
  });
});

describe('DeleteCollectionDialog', () => {
  it('deletes without cascade when there are no children', async () => {
    const user = userEvent.setup();
    wrap(
      <DeleteCollectionDialog
        isOpen
        onClose={() => {}}
        collectionId="c-1"
        collectionName="Leaf"
        subCollectionCount={0}
      />
    );
    await user.click(screen.getByTestId('delete-collection-confirm'));
    expect(mocks.del).toHaveBeenCalledWith(
      expect.objectContaining({ collectionId: 'c-1', cascade: false }),
      expect.anything()
    );
  });

  it('blocks deletion of a parent until cascade is acknowledged', async () => {
    wrap(
      <DeleteCollectionDialog isOpen onClose={() => {}} collectionId="c-1" subCollectionCount={3} />
    );
    // The API returns 400 HAS_CHILDREN without cascade, so the button must wait.
    expect(screen.getByTestId('delete-collection-confirm')).toBeDisabled();
    expect(mocks.del).not.toHaveBeenCalled();
  });

  it('enables and cascades once acknowledged', async () => {
    const user = userEvent.setup();
    wrap(
      <DeleteCollectionDialog isOpen onClose={() => {}} collectionId="c-1" subCollectionCount={3} />
    );
    await user.click(screen.getByRole('checkbox'));
    await waitFor(() => expect(screen.getByTestId('delete-collection-confirm')).not.toBeDisabled());
    await user.click(screen.getByTestId('delete-collection-confirm'));
    expect(mocks.del).toHaveBeenCalledWith(
      expect.objectContaining({ cascade: true }),
      expect.anything()
    );
  });

  it('says assets are not deleted, because users assume the opposite', () => {
    wrap(<DeleteCollectionDialog isOpen onClose={() => {}} collectionId="c-1" />);
    expect(screen.getByText(/will not be deleted/i)).toBeInTheDocument();
  });
});

describe('CollectionRulesDialog', () => {
  it('explains that a manual collection has no rules', () => {
    wrap(
      <CollectionRulesDialog isOpen onClose={() => {}} collectionId="c-1" membershipType="manual" />
    );
    expect(screen.getByText(/manual collection/i)).toBeInTheDocument();
    expect(screen.queryByTestId('rule-add')).not.toBeInTheDocument();
  });

  it('offers the builder for a dynamic collection', () => {
    wrap(
      <CollectionRulesDialog
        isOpen
        onClose={() => {}}
        collectionId="c-1"
        membershipType="dynamic"
      />
    );
    expect(screen.getByTestId('rule-add')).toBeInTheDocument();
  });

  it('requires a value except for the exists operator', async () => {
    const user = userEvent.setup();
    wrap(
      <CollectionRulesDialog
        isOpen
        onClose={() => {}}
        collectionId="c-1"
        membershipType="dynamic"
      />
    );
    await user.type(screen.getByTestId('rule-name'), 'Videos');
    // field defaults to asset_type; no value yet
    expect(screen.getByTestId('rule-add')).toBeDisabled();
    await user.type(screen.getByTestId('rule-value'), 'Video');
    await waitFor(() => expect(screen.getByTestId('rule-add')).not.toBeDisabled());
  });

  it('shows a match count when the preview actually ran', async () => {
    const user = userEvent.setup();
    mocks.preview.mockImplementation((_v, opts) =>
      opts.onSuccess({ totalMatches: 2, sample: ['a-1', 'a-2'], excludedCount: 0, evaluated: true })
    );
    wrap(
      <CollectionRulesDialog
        isOpen
        onClose={() => {}}
        collectionId="c-1"
        membershipType="dynamic"
      />
    );
    await user.type(screen.getByTestId('rule-name'), 'Videos');
    await user.type(screen.getByTestId('rule-value'), 'Video');
    await user.click(screen.getByTestId('rule-preview'));

    const result = await screen.findByTestId('rule-preview-result');
    expect(result).toHaveTextContent(/2/);
    expect(result).toHaveTextContent(/a-1/);
  });

  it('does NOT report zero matches when the check could not run', async () => {
    const user = userEvent.setup();
    // evaluated:false means the backend could not consult the search index.
    mocks.preview.mockImplementation((_v, opts) =>
      opts.onSuccess({ totalMatches: 0, sample: [], excludedCount: 0, evaluated: false })
    );
    wrap(
      <CollectionRulesDialog
        isOpen
        onClose={() => {}}
        collectionId="c-1"
        membershipType="dynamic"
      />
    );
    await user.type(screen.getByTestId('rule-name'), 'Videos');
    await user.type(screen.getByTestId('rule-value'), 'Video');
    await user.click(screen.getByTestId('rule-preview'));

    const result = await screen.findByTestId('rule-preview-result');
    expect(result).toHaveTextContent(/could not be checked/i);
    // "Matches 0 assets" would read as "nothing matches" and invite saving a
    // rule that empties the collection.
    expect(result).not.toHaveTextContent(/matches 0/i);
  });

  it('says that removing a rule keeps the assets it added', () => {
    wrap(
      <CollectionRulesDialog
        isOpen
        onClose={() => {}}
        collectionId="c-1"
        membershipType="dynamic"
      />
    );
    expect(screen.getByText(/keeps the assets it already added/i)).toBeInTheDocument();
  });
});

describe('MoveCollectionDialog', () => {
  const target = {
    collectionId: 'c-1',
    name: 'Movable',
    assetCount: 0,
    subCollectionCount: 0,
    isShared: false,
    isFavorite: false,
  };

  it('disables the action when the parent is unchanged', () => {
    wrap(<MoveCollectionDialog isOpen onClose={() => {}} collection={target as never} />);
    expect(screen.getByTestId('move-confirm')).toBeDisabled();
  });

  it('never offers the collection itself or its descendants as a parent', async () => {
    mocks.collections = [
      { collectionId: 'c-1', name: 'Movable' },
      { collectionId: 'c-2', name: 'Descendant', ancestorIds: ['c-1'] },
      { collectionId: 'c-3', name: 'Elsewhere' },
    ];
    const user = userEvent.setup();
    wrap(<MoveCollectionDialog isOpen onClose={() => {}} collection={target as never} />);
    await user.click(screen.getByTestId('move-parent-select'));

    // Only the unrelated collection and the top-level option are choosable.
    expect(await screen.findByRole('option', { name: 'Elsewhere' })).toBeInTheDocument();
    expect(screen.queryByRole('option', { name: 'Movable' })).not.toBeInTheDocument();
    expect(screen.queryByRole('option', { name: 'Descendant' })).not.toBeInTheDocument();
  });
});
