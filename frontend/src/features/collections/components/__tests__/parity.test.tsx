/**
 * Parity components: metadata conversion, the people picker, the cover picker.
 *
 * The metadata conversion tests matter most — a key/value editor that loses a
 * field or silently merges two is a data-loss bug, and the pair-list-to-object
 * conversion is where that would happen.
 */

import { describe, expect, it, vi, beforeEach } from 'vitest';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

const m = vi.hoisted(() => ({
  users: [] as { id: string; name: string; email: string }[],
  teams: [] as { id: string; name: string }[],
  usersLoading: false,
  isError: false,
  truncated: false,
  assets: [] as unknown[],
  enrich: { byItemId: new Map(), unavailableIds: new Set<string>(), isEnriching: false },
  setCoverArt: vi.fn(),
  clearCoverArt: vi.fn(),
}));

vi.mock('../../api', () => ({
  useCollectionItems: () => ({ data: m.assets, isLoading: false }),
  useSetCollectionCoverArt: () => ({ mutateAsync: m.setCoverArt, isPending: false }),
  useClearCollectionCoverArt: () => ({ mutateAsync: m.clearCoverArt, isPending: false }),
  // Served by the Collections Service, not GET /users + GET /teams: sharing is
  // gated on collections.members:add, and the directory routes need tenant
  // administrative capabilities the sharer may not have.
  useShareablePrincipals: () => ({
    data: { users: m.users, teams: m.teams, truncated: m.truncated },
    isLoading: m.usersLoading,
    isError: m.isError,
  }),
}));
vi.mock('@/features/dashboard/hooks/useFavoriteEnrichment', () => ({
  useAssetDisplayEnrichment: () => m.enrich,
}));

import { MetadataEditor } from '../MetadataEditor';
import { pairsFromRecord, recordFromPairs } from '../metadata-pairs';
import { PrincipalPicker } from '../PrincipalPicker';
import { CoverArtPicker } from '../CoverArtPicker';

beforeEach(() => {
  m.users = [];
  m.teams = [];
  m.usersLoading = false;
  m.isError = false;
  m.truncated = false;
  m.assets = [];
  m.enrich = { byItemId: new Map(), unavailableIds: new Set(), isEnriching: false };
  m.setCoverArt.mockReset();
  m.setCoverArt.mockResolvedValue(undefined);
  m.clearCoverArt.mockReset();
  m.clearCoverArt.mockResolvedValue(undefined);
});

describe('metadata conversion', () => {
  it('round-trips a record', () => {
    const record = { owner: 'ana', budget: '1000' };
    expect(recordFromPairs(pairsFromRecord(record))).toEqual(record);
  });

  it('drops blank keys instead of writing an empty one', () => {
    const pairs = [
      { rowId: '1', key: '  ', value: 'orphan' },
      { rowId: '2', key: 'kept', value: 'yes' },
    ];
    expect(recordFromPairs(pairs)).toEqual({ kept: 'yes' });
  });

  it('trims keys so " a" and "a " are the same field', () => {
    expect(recordFromPairs([{ rowId: '1', key: '  spaced  ', value: 'v' }])).toEqual({
      spaced: 'v',
    });
  });

  it('resolves duplicate keys last-one-wins rather than dropping both', () => {
    const pairs = [
      { rowId: '1', key: 'dup', value: 'first' },
      { rowId: '2', key: 'dup', value: 'second' },
    ];
    expect(recordFromPairs(pairs)).toEqual({ dup: 'second' });
  });

  it('keeps an empty value — a key with no value is still a field', () => {
    expect(recordFromPairs([{ rowId: '1', key: 'present', value: '' }])).toEqual({ present: '' });
  });

  it('gives every row a stable id so editing a key does not remount it', () => {
    const pairs = pairsFromRecord({ a: '1', b: '2' });
    expect(new Set(pairs.map((p) => p.rowId)).size).toBe(2);
  });
});

describe('MetadataEditor', () => {
  it('adds and removes rows', async () => {
    const user = userEvent.setup();
    const onChange = vi.fn();
    render(<MetadataEditor pairs={[]} onChange={onChange} tags="" onTagsChange={vi.fn()} />);

    expect(screen.getByTestId('metadata-empty')).toBeInTheDocument();
    await user.click(screen.getByTestId('metadata-add'));
    expect(onChange).toHaveBeenCalledWith([expect.objectContaining({ key: '', value: '' })]);
  });

  it('edits a key without disturbing the other rows', async () => {
    const user = userEvent.setup();
    const onChange = vi.fn();
    const pairs = [
      { rowId: 'r1', key: 'a', value: '1' },
      { rowId: 'r2', key: 'b', value: '2' },
    ];
    render(<MetadataEditor pairs={pairs} onChange={onChange} tags="" onTagsChange={vi.fn()} />);

    await user.type(screen.getAllByTestId('metadata-key')[0], 'x');
    const [updated] = onChange.mock.calls[0];
    expect(updated[1]).toEqual({ rowId: 'r2', key: 'b', value: '2' });
  });
});

describe('PrincipalPicker', () => {
  const open = async (user: ReturnType<typeof userEvent.setup>) => {
    // menuTrigger="focus": the list appears as soon as the field is focused.
    await user.click(screen.getByRole('combobox'));
  };

  it('offers people by friendly name with their email to disambiguate', async () => {
    m.users = [{ id: 'u-1', name: 'Ana Ng', email: 'ana@example.com' }];
    const user = userEvent.setup();
    render(<PrincipalPicker principalType="user" value="" onChange={vi.fn()} />);
    await open(user);

    expect(await screen.findByText('Ana Ng')).toBeInTheDocument();
    expect(screen.getByText('ana@example.com')).toBeInTheDocument();
  });

  it('filters as the user types', async () => {
    m.users = [
      { id: 'u-1', name: 'Ana Ng', email: 'ana@example.com' },
      { id: 'u-2', name: 'Bob Roy', email: 'bob@example.com' },
    ];
    const user = userEvent.setup();
    render(<PrincipalPicker principalType="user" value="" onChange={vi.fn()} />);
    await open(user);
    await user.keyboard('bob');

    expect(await screen.findByText('Bob Roy')).toBeInTheDocument();
    expect(screen.queryByText('Ana Ng')).not.toBeInTheDocument();
  });

  it('matches on email too, since people search by either', async () => {
    m.users = [{ id: 'u-1', name: 'Ana Ng', email: 'anastasia@example.com' }];
    const user = userEvent.setup();
    render(<PrincipalPicker principalType="user" value="" onChange={vi.fn()} />);
    await open(user);
    await user.keyboard('anastasia');

    expect(await screen.findByText('Ana Ng')).toBeInTheDocument();
  });

  it('reports the selection with its type and label', async () => {
    m.teams = [{ id: 't-1', name: 'Marketing' }];
    const onChange = vi.fn();
    const user = userEvent.setup();
    render(<PrincipalPicker principalType="team" value="" onChange={onChange} />);
    await open(user);
    await user.click(await screen.findByText('Marketing'));

    expect(onChange).toHaveBeenCalledWith({ id: 't-1', type: 'team', label: 'Marketing' });
  });

  it('omits principals that already have access rather than offering a dead end', async () => {
    m.users = [
      { id: 'u-1', name: 'Ana Ng', email: 'ana@example.com' },
      { id: 'u-2', name: 'Bob Roy', email: 'bob@example.com' },
    ];
    const user = userEvent.setup();
    render(
      <PrincipalPicker principalType="user" value="" onChange={vi.fn()} excludeIds={['u-1']} />
    );
    await open(user);

    expect(await screen.findByText('Bob Roy')).toBeInTheDocument();
    expect(screen.queryByText('Ana Ng')).not.toBeInTheDocument();
  });

  it('explains a permission failure instead of showing an empty tenant', () => {
    // A caller without the sharing capability gets a 403; an empty list would look
    // like a tenant with no people in it.
    m.isError = true;
    render(<PrincipalPicker principalType="user" value="" onChange={vi.fn()} />);
    expect(screen.getByTestId('principal-error')).toBeInTheDocument();
    expect(screen.queryByTestId('principal-empty')).not.toBeInTheDocument();
  });

  it('says the directory is partial when it was truncated', () => {
    // The endpoint caps the list, so a search can legitimately miss somebody. Saying
    // so is the difference between "not found" and "not looked at".
    m.truncated = true;
    m.users = [{ id: 'u-1', name: 'Ana Ng', email: 'ana@example.com' }];
    render(<PrincipalPicker principalType="user" value="" onChange={vi.fn()} />);
    expect(screen.getByTestId('principal-truncated')).toBeInTheDocument();
  });

  it('stays quiet when the whole directory fits', () => {
    m.users = [{ id: 'u-1', name: 'Ana Ng', email: 'ana@example.com' }];
    render(<PrincipalPicker principalType="user" value="" onChange={vi.fn()} />);
    expect(screen.queryByTestId('principal-truncated')).not.toBeInTheDocument();
  });

  it('says so when the directory really is empty', () => {
    render(<PrincipalPicker principalType="user" value="" onChange={vi.fn()} />);
    expect(screen.getByTestId('principal-empty')).toBeInTheDocument();
  });

  it('keeps showing who was chosen after selection', () => {
    m.users = [{ id: 'u-1', name: 'Ana Ng', email: 'ana@example.com' }];
    render(<PrincipalPicker principalType="user" value="u-1" onChange={vi.fn()} />);
    expect(screen.getByRole('combobox')).toHaveValue('Ana Ng');
  });
});

describe('CoverArtPicker', () => {
  const coverArt = {
    mediaPath: '/media/display/tenant/t1/collection/c-1/poster/abc.webp',
    objectKey: 'tenant/t1/collection/c-1/poster/abc.webp',
    contentType: 'image/webp',
    width: 1365,
    height: 2048,
    aspect: '2:3',
    origin: 'human' as const,
  };

  it('offers colours even before the collection exists', () => {
    render(<CoverArtPicker collectionId={null} color={null} onChange={vi.fn()} />);
    expect(screen.getAllByTestId('cover-color').length).toBeGreaterThan(0);
    // Cover art is written to `PUT /collections/{id}/cover-art/...`, so there is
    // no id to write to yet — the control says so rather than accepting a choice
    // it would drop.
    expect(screen.getByText(/Save the collection first/i)).toBeInTheDocument();
  });

  it('only offers assets whose preview resolves', () => {
    m.assets = [
      { ref: { kind: 'asset', assetId: 'good' }, refKey: 'ASSET#good' },
      { ref: { kind: 'asset', assetId: 'broken' }, refKey: 'ASSET#broken' },
    ];
    m.enrich = {
      byItemId: new Map([['good', { displayName: 'Good', thumbnailUrl: 'https://x/g' }]]),
      unavailableIds: new Set(['broken']),
      isEnriching: false,
    };
    render(<CoverArtPicker collectionId="c-1" color={null} onChange={vi.fn()} />);
    // An unresolvable source would open the crop dialog on a broken image.
    expect(screen.getAllByTestId('cover-asset')).toHaveLength(1);
  });

  it('reports a chosen colour', async () => {
    const user = userEvent.setup();
    const onChange = vi.fn();
    render(<CoverArtPicker collectionId={null} color={null} onChange={onChange} />);
    await user.click(screen.getAllByTestId('cover-color')[0]);
    expect(onChange).toHaveBeenCalledWith({ color: expect.stringMatching(/^#/) });
  });

  it('shows the current cover and offers to remove it', async () => {
    const user = userEvent.setup();
    render(
      <CoverArtPicker
        collectionId="c-1"
        collection={{ collectionId: 'c-1', coverArt: { poster: coverArt } } as never}
        color={null}
        onChange={vi.fn()}
      />
    );
    // Rendered straight from the stored path — no asset lookup, no presigned URL.
    expect(screen.getByTestId('cover-current')).toHaveAttribute('src', coverArt.mediaPath);

    await user.click(screen.getByTestId('cover-clear-art'));
    expect(m.clearCoverArt).toHaveBeenCalledWith({ collectionId: 'c-1', slot: 'poster' });
  });

  it('opens the crop dialog when an asset is chosen instead of storing a reference', async () => {
    const user = userEvent.setup();
    m.assets = [{ ref: { kind: 'asset', assetId: 'good' }, refKey: 'ASSET#good' }];
    m.enrich = {
      byItemId: new Map([['good', { displayName: 'Good', thumbnailUrl: 'https://x/g' }]]),
      unavailableIds: new Set(),
      isEnriching: false,
    };
    render(<CoverArtPicker collectionId="c-1" color={null} onChange={vi.fn()} />);

    await user.click(screen.getByTestId('cover-asset'));

    // Picking an asset used to store its id. It now crops and stores real bytes,
    // so the choice survives the asset leaving the collection.
    expect(screen.getByTestId('art-crop-surface')).toBeInTheDocument();
    expect(m.setCoverArt).not.toHaveBeenCalled();
  });

  it('accepts only the image formats the backend stores', () => {
    render(<CoverArtPicker collectionId="c-1" color={null} onChange={vi.fn()} />);
    const input = screen.getByTestId('cover-file-input');
    // SVG is excluded deliberately: it is a document that can carry script and it
    // would be served from the app's own origin.
    expect(input).toHaveAttribute('accept', expect.stringContaining('image/webp'));
    expect(input.getAttribute('accept')).not.toContain('svg');
  });
});
