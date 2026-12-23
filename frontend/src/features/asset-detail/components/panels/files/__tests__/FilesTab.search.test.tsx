/**
 * FilesTab — purpose search matching.
 *
 * Regression coverage for a gap that appeared when purposes became
 * `type/subtype`. Search matched the rendered LABEL and the representation id
 * only, and a label no longer contains its own type: "Viewing Proxy" happens to
 * contain "proxy", but "Thumbnail", "Caption" and "Original" contain nothing a
 * user searching "still", "text" or "source" would type. The canonical value was
 * not searchable either, so a user who knew `still/thumbnail` could not find it.
 */
import { describe, it, expect, vi, afterEach } from 'vitest';
import { render, screen, cleanup } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

// Each deck's Download button reads its permission and handler from the downloads
// feature; this suite is about the purpose filter, not downloads.
vi.mock('@/features/downloads', () => ({
  useDownloads: () => ({ download: vi.fn(), canDownload: true, canRestore: true }),
}));
vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, vars?: Record<string, unknown>) =>
      vars ? `${key} ${Object.values(vars).join(' ')}` : key,
  }),
}));

// The technical blocks' formats are a catalog read; none is needed to search decks.
vi.mock('../../../../api/namespace-catalog', () => ({
  useNamespaceFormats: () => new Map(),
}));
vi.mock('../../../../api/storageTiering', () => ({
  useAssetStorage: () => ({ data: undefined }),
}));
vi.mock('../../../../api/versions', () => ({
  useRepresentationVersions: () => ({ data: undefined, isLoading: false }),
  useRestoreRepresentationVersion: () => ({ mutate: vi.fn(), isPending: false }),
}));

import { FilesTab } from '../FilesTab';
import type { Asset, AssetRepresentation } from '../../../../types';

function rep(id: string, purposes: string[]): AssetRepresentation {
  return {
    representationId: id,
    purposes,
    sizeBytes: 1024,
    version: 1,
    technical: {},
    effectiveStorageStatus: 'available',
    originalSource: null,
    components: [],
  } as AssetRepresentation;
}

const asset = {
  assetId: 'ast-1',
  representations: [
    rep('rep-proxy', ['proxy/viewing']),
    rep('rep-thumb', ['still/thumbnail']),
    rep('rep-cap', ['text/caption']),
    rep('rep-orig', ['source/original']),
  ],
} as Asset;

/**
 * The representation ids whose decks are currently rendered.
 *
 * Keyed off each deck's `data-testid` rather than its heading text: a purpose
 * label appears BOTH on the filter chip and on the deck heading, so matching text
 * finds two elements and cannot distinguish "the deck is visible" from "the chip
 * exists".
 */
function visibleReps(): string[] {
  return screen
    .queryAllByTestId(/^version-deck-(?!toggle)/)
    .map((el) => el.getAttribute('data-testid')!.replace('version-deck-', ''))
    .sort();
}

async function search(term: string) {
  const box = screen.getByRole('textbox');
  await userEvent.clear(box);
  await userEvent.type(box, term);
}

describe('FilesTab purpose search', () => {
  afterEach(cleanup);

  it('matches the rendered label', async () => {
    render(<FilesTab asset={asset} />);
    await search('thumb');
    expect(visibleReps()).toEqual(['rep-thumb']);
  });

  it.each([
    ['still', 'rep-thumb'],
    ['text', 'rep-cap'],
    ['source', 'rep-orig'],
    ['proxy', 'rep-proxy'],
  ])('matches the purpose TYPE %s, whose label may not contain it', async (term, expected) => {
    render(<FilesTab asset={asset} />);
    await search(term);
    expect(visibleReps()).toEqual([expected]);
  });

  it('matches the canonical purpose value', async () => {
    render(<FilesTab asset={asset} />);
    await search('still/thumbnail');
    expect(visibleReps()).toEqual(['rep-thumb']);
  });

  it('still matches the representation id, for deep links', async () => {
    render(<FilesTab asset={asset} />);
    await search('rep-cap');
    expect(visibleReps()).toEqual(['rep-cap']);
  });

  it('a term matching nothing yields no decks rather than all of them', async () => {
    render(<FilesTab asset={asset} />);
    await search('zzzz-no-such-purpose');
    expect(visibleReps()).toEqual([]);
  });

  it('an empty query shows every representation', async () => {
    render(<FilesTab asset={asset} />);
    await search('still');
    await userEvent.clear(screen.getByRole('textbox'));
    expect(visibleReps()).toHaveLength(4);
  });

  it('matches a stem by its name, which the deck title now shows', async () => {
    // Every stem shares the `stem/audio` purpose, so before the stem name was in
    // the title a search for "dialogue" could not tell three stem decks apart.
    const stem = (id: string, name: string): AssetRepresentation => ({
      ...rep(id, ['stem/audio']),
      technical: { mediaType: 'audio', stem: name },
    });
    render(
      <FilesTab
        asset={
          {
            assetId: 'ast-2',
            representations: [
              stem('rep-dialogue', 'dialogue'),
              stem('rep-music-fx', 'music_fx'),
              stem('rep-effects', 'effects'),
            ],
          } as Asset
        }
      />
    );
    await search('dialogue');
    expect(visibleReps()).toEqual(['rep-dialogue']);
    await search('music_fx');
    expect(visibleReps()).toEqual(['rep-music-fx']);
  });

  it('shows running activity once at tab level and opens Pipelines', async () => {
    const onOpenPipelines = vi.fn();
    render(
      <FilesTab
        asset={asset}
        executions={
          [
            {
              executionId: 'exec-older123',
              pipelineId: 'pipe-older',
              pipelineName: 'Older pipeline',
              status: 'running',
              startTime: 100,
            },
            {
              executionId: 'exec-newer456',
              pipelineId: 'pipe-newer',
              pipelineName: 'Newest pipeline',
              status: 'running',
              startTime: 200,
            },
          ] as never
        }
        onOpenPipelines={onOpenPipelines}
      />
    );

    const banners = screen.getAllByTestId('files-running-activity');
    expect(banners).toHaveLength(1);
    expect(banners[0]).toHaveTextContent('Newest pipeline');
    expect(banners[0]).toHaveTextContent('1');
    await userEvent.click(banners[0]);
    expect(onOpenPipelines).toHaveBeenCalledOnce();
  });
});
