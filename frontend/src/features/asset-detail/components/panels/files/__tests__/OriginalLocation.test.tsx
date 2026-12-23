/**
 * The Original in the Files list: where a copied file lives in the system it came from.
 * It shows with its address, version and state, labelled "Original" and "Not read by
 * Media Lake", and it is never offered for play, download or any other byte action.
 */
import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, vars?: Record<string, unknown>) =>
      vars ? `${key} ${Object.values(vars).join(' ')}` : key,
  }),
}));
vi.mock('../../../../api/versions', () => ({
  useRepresentationVersions: () => ({ data: undefined, isLoading: false }),
  useRestoreRepresentationVersion: () => ({ mutate: vi.fn(), isPending: false }),
}));
vi.mock('@/authorization', () => ({
  useAssetPermissions: () => ({ canUpdate: true }),
  useStorageTieringPermissions: () => ({ canTier: true, canRetrieve: true }),
}));
vi.mock('../../../../api/namespace-catalog', () => ({
  useNamespaceFormats: () => new Map(),
}));
vi.mock('../../../../api/storageTiering', () => ({
  useAssetStorage: () => ({ data: undefined }),
}));
const downloadMock = vi.fn();
vi.mock('@/features/downloads', () => ({
  useDownloads: () => ({ download: downloadMock, canDownload: true, canRestore: true }),
}));

import { VersionDeck } from '../VersionDeck';
import { byteLocations, deckStorageTier } from '../deck-utils';
import type { AssetRepresentation, RepresentationLocation } from '../../../../types';

const MANAGED: RepresentationLocation = {
  locationId: 'loc-copy',
  provider: 's3',
  origin: 'managed',
  uri: 's3://derived/tenant/t/assets/a1/representations/rep-src/v1/clip.mp4',
  storageClass: 'STANDARD',
  storageStatus: 'available',
};

const ORIGINAL: RepresentationLocation = {
  locationId: 'loc-original',
  provider: 'made-up',
  origin: 'external',
  uri: 'made-up://source-bucket/folder/clip.mp4',
  key: 'folder/clip.mp4',
  objectVersionId: 'gen-7',
  storageStatus: 'available',
};

const deck = (
  components: AssetRepresentation['components'],
  rep: Partial<AssetRepresentation> = {}
): AssetRepresentation => ({
  representationId: 'rep-src',
  purposes: ['source/original'],
  sizeBytes: 1000,
  currentVersionId: 'ver-1',
  technical: {},
  effectiveStorageStatus: 'available',
  originalSource: null,
  components,
  ...rep,
});

async function show(rep: AssetRepresentation) {
  render(<VersionDeck assetId="a1" rep={rep} inPlayer={false} />);
  await userEvent.click(screen.getByTestId('version-deck-toggle-rep-src'));
}

afterEach(() => {
  cleanup();
  downloadMock.mockReset();
});

describe('the Original in the locations list', () => {
  it('shows its address, version and state, labelled Original and not read', async () => {
    await show(
      deck([
        {
          componentId: 'comp-1',
          kind: 'video',
          format: 'mp4',
          locations: [MANAGED],
          externalLocations: [ORIGINAL],
        },
      ])
    );

    const row = screen.getByTestId('original-location-loc-original');
    expect(within(row).getByText('DETAIL.SHELL.FILES.ORIGINAL_LOCATION')).toBeInTheDocument();
    expect(within(row).getByTestId('original-location-note')).toHaveTextContent(
      'DETAIL.SHELL.FILES.ORIGINAL_NOT_READ'
    );
    expect(within(row).getByTestId('original-location-address')).toHaveTextContent(
      'made-up://source-bucket/folder/clip.mp4'
    );
    expect(within(row).getByTestId('original-location-version')).toHaveTextContent('gen-7');
    expect(within(row).getByTestId('original-location-state')).toHaveTextContent(
      'DETAIL.SHELL.FILES.ORIGINAL_STATE_AVAILABLE'
    );
    expect(row).toHaveAttribute('data-state', 'available');
  });

  it('shows a deleted Original as deleted', async () => {
    await show(
      deck([
        {
          componentId: 'comp-1',
          kind: 'video',
          format: 'mp4',
          locations: [MANAGED],
          externalLocations: [{ ...ORIGINAL, storageStatus: 'deleted' }],
        },
      ])
    );

    const row = screen.getByTestId('original-location-loc-original');
    expect(row).toHaveAttribute('data-state', 'deleted');
    expect(within(row).getByTestId('original-location-state')).toHaveTextContent(
      'DETAIL.SHELL.FILES.ORIGINAL_STATE_DELETED'
    );
  });

  it('shows no Original row when the read did not ask for it', async () => {
    await show(
      deck([{ componentId: 'comp-1', kind: 'video', format: 'mp4', locations: [MANAGED] }])
    );
    expect(screen.queryByTestId('original-location-loc-original')).toBeNull();
  });

  it('has no button of its own: no play, download, copy or tier control', async () => {
    await show(
      deck([
        {
          componentId: 'comp-1',
          kind: 'video',
          format: 'mp4',
          locations: [MANAGED],
          externalLocations: [ORIGINAL],
        },
      ])
    );
    const row = screen.getByTestId('original-location-loc-original');
    expect(within(row).queryAllByRole('button')).toHaveLength(0);
  });
});

describe('the Original is never offered for a byte action', () => {
  it('offers no play and no download on a component that holds only the Original', async () => {
    await show(
      deck([
        {
          componentId: 'comp-1',
          kind: 'video',
          format: 'mp4',
          locations: [{ ...MANAGED, origin: 'managed' }],
        },
        {
          componentId: 'comp-orig',
          kind: 'video',
          format: 'mp4',
          locations: [],
          externalLocations: [ORIGINAL],
        },
      ])
    );

    expect(screen.getByTestId('original-location-loc-original')).toBeInTheDocument();
    expect(screen.queryByTestId('play-component-comp-orig')).toBeNull();
    expect(screen.queryByTestId('download-component-comp-orig')).toBeNull();
  });

  it('ignores an Original that reached `locations` by another route', async () => {
    // Two components, so the per-file download shows on the first byte location of each.
    // A component whose only location is an Original must get no play and no download.
    await show(
      deck([
        { componentId: 'comp-1', kind: 'video', format: 'mp4', locations: [MANAGED] },
        { componentId: 'comp-orig', kind: 'video', format: 'mp4', locations: [ORIGINAL] },
      ])
    );

    expect(screen.getByTestId('download-component-comp-1')).toBeInTheDocument();
    expect(screen.queryByTestId('download-component-comp-orig')).toBeNull();
    expect(screen.queryByTestId('play-component-comp-orig')).toBeNull();
  });

  it('does not offer the Original as playable even if it looks like a managed object', async () => {
    const disguised: RepresentationLocation = { ...ORIGINAL, uri: MANAGED.uri };
    await show(
      deck([{ componentId: 'comp-orig', kind: 'video', format: 'mp4', locations: [disguised] }])
    );
    expect(screen.queryByTestId('play-component-comp-orig')).toBeNull();
  });

  it('leaves an Original out of every list the actions read', () => {
    expect(byteLocations([MANAGED, ORIGINAL])).toEqual([MANAGED]);
    expect(byteLocations(undefined)).toEqual([]);
  });

  it('does not let an Original change the storage tier of the bytes', () => {
    const archivedOriginal = {
      ...ORIGINAL,
      storageClass: 'DEEP_ARCHIVE',
      storageStatus: 'archived',
    };
    expect(
      deckStorageTier({
        components: [{ locations: [MANAGED, archivedOriginal] }],
      })
    ).toBe('online');
  });
});
