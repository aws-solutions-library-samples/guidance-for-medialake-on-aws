/**
 * The blended list must RENDER — on every path, including its first.
 *
 * This file exists because of a crash that unit tests, typecheck, lint, build and a
 * Storybook story all passed straight through, and that a browser found in one click:
 *
 *   Search Error — useCardConfig must be used within a CardConfigProvider
 *
 * `CardGridSkeleton` and `VirtualCardList` both read card config from context. The
 * component used to return the skeleton BEFORE mounting `CardConfigProvider`, so the
 * loading path threw — and the loading path is the first render of every query. The
 * whole search page fell into its error boundary.
 *
 * It survived review because nothing could reach it: the live profile targeted only
 * assets, so this component never rendered outside Storybook, where `isLoading` is
 * false and the fixture arrives synchronously. The lesson is the test below — exercise
 * the LOADING and EMPTY paths, not just the populated one.
 */

import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen } from '@testing-library/react';
import type { PressEvent } from 'react-aria';
import { beforeEach, describe, expect, it, vi } from 'vitest';

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string) => key,
    i18n: { language: 'en', dir: () => 'ltr', changeLanguage: vi.fn() },
    currentLanguage: 'en',
    changeLanguage: vi.fn(),
    isRTL: false,
    ready: true,
  }),
}));

const navigate = vi.fn();
vi.mock('@tanstack/react-router', () => ({
  useNavigate: () => navigate,
}));

// Live status frames and card actions both reach for query/websocket infrastructure
// that has nothing to do with what this file pins.
vi.mock('@/shared/components/cards', async () => {
  const actual = await vi.importActual<typeof import('@/shared/components/cards')>(
    '@/shared/components/cards'
  );
  return {
    ...actual,
    useAssetStatusLive: () => undefined,
    useAssetCardActions: () => ({
      getActions: () => [],
      getSegmentActions: () => [],
      dialogs: null,
    }),
  };
});

const selectionMocks = vi.hoisted(() => {
  const state = { selected: new Set<string>(), lastSelectedId: null as string | null };
  return {
    state,
    toggle: vi.fn((id: string) => {
      if (state.selected.has(id)) state.selected.delete(id);
      else state.selected.add(id);
      state.lastSelectedId = id;
    }),
    selectRange: vi.fn((ids: readonly string[]) => {
      for (const id of ids) state.selected.add(id);
      state.lastSelectedId = ids[ids.length - 1] ?? state.lastSelectedId;
    }),
  };
});

const gridMocks = vi.hoisted(() => ({
  controller: null as null | {
    handlePress: (
      item: { id: string },
      event: PressEvent,
      orderedIds: readonly string[]
    ) => boolean;
  },
  items: [] as Array<{ id: string }>,
}));

vi.mock('@/stores/selectionStore', () => ({
  useSelectionActions: () => ({
    remove: vi.fn(),
    toggle: selectionMocks.toggle,
    selectRange: selectionMocks.selectRange,
  }),
  getSelectionSnapshot: () => selectionMocks.state,
  useIsSelected: (id: string) => selectionMocks.state.selected.has(id),
}));

/**
 * Render every row instead of virtualizing.
 *
 * `VirtualCardGrid` sizes itself from a ResizeObserver and `getBoundingClientRect`, both
 * of which report zero in jsdom — the global RO mock in `src/test/setup.ts` never even
 * invokes its callback — so the real grid mounts an empty spacer and NO cards. That is
 * why the pre-existing tests in this file could only assert `not.toThrow()`, and it is
 * how a bug in `renderCard` stayed invisible to them.
 *
 * What is under test here is which CARD `renderCard` picks, not the virtualizer's
 * measurement, so the substitute keeps `renderCard` and `onOpen` and drops the geometry.
 * The LOADING and EMPTY tests above are unaffected — neither path mounts this grid — but
 * note the populated one now runs through the substitute too, so the real grid's own
 * behaviour is covered by its own tests and by `make visual`, not here.
 */
vi.mock('@/shared/components/cards/grid/VirtualCardGrid', () => ({
  VirtualCardGrid: ({
    items,
    renderCard,
    onOpen,
    selectionController,
    ...rest
  }: {
    items: readonly { id: string }[];
    renderCard: (row: { id: string }, onPress: (event: PressEvent) => void) => React.ReactNode;
    onOpen?: (row: { id: string }) => void;
    selectionController?: typeof gridMocks.controller;
    'aria-label'?: string;
  }) => {
    gridMocks.controller = selectionController ?? null;
    gridMocks.items = [...items];
    const orderedIds = items.map((item) => item.id);
    return (
      <div role="list" aria-label={rest['aria-label']}>
        {items.map((row) => (
          <div role="listitem" key={row.id}>
            {renderCard(row, (event) => {
              if (selectionController?.handlePress(row, event, orderedIds)) return;
              onOpen?.(row);
            })}
          </div>
        ))}
      </div>
    );
  },
}));

import { ContentResultList } from '../components/ContentResultList';
import type { AssetSearchItem, MomentSearchItem } from '../types';

/**
 * A real QueryClient, because the component genuinely needs one now.
 *
 * A moment card draws the frame nearest its in point, which means resolving the
 * owning asset's filmstrip and frame rate — per DISTINCT asset, through TanStack
 * Query. That is a deliberate new dependency, not an accident, so the test supplies
 * the infrastructure rather than mocking the hook away and losing the render path.
 *
 * `retry: false` so a rejected fetch in jsdom fails once instead of backing off
 * through the test's timeout.
 */
function renderBlended(ui: React.ReactElement) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: 0 } },
  });
  return render(<QueryClientProvider client={client}>{ui}</QueryClientProvider>);
}

function moment(overrides: Partial<MomentSearchItem> = {}): MomentSearchItem {
  return {
    docId: 't-1:asset-1:audio.transcript:seg-1',
    documentKind: 'segment',
    assetId: 'asset-1',
    namespace: 'audio.transcript',
    segmentId: 'seg-1',
    startMs: 12_500,
    endMs: 15_000,
    label: 'The quarterly dividend was approved.',
    score: 3.1,
    ...overrides,
  } as MomentSearchItem;
}

describe('every render path mounts the card-config provider', () => {
  it('renders the LOADING path without throwing', () => {
    // The regression. Against the previous source this throws
    // "useCardConfig must be used within a CardConfigProvider".
    expect(() => renderBlended(<ContentResultList items={[]} isLoading />)).not.toThrow();
  });

  it('renders the EMPTY path and shows the supplied empty state', () => {
    renderBlended(<ContentResultList items={[]} emptyState={<p>nothing found</p>} />);
    expect(screen.getByText('nothing found')).toBeInTheDocument();
  });

  it('renders the POPULATED path with a moment card', () => {
    expect(() => renderBlended(<ContentResultList items={[moment()]} />)).not.toThrow();
  });

  it('prefers loading over an empty state, so a first query does not flash "no results"', () => {
    renderBlended(<ContentResultList items={[]} isLoading emptyState={<p>nothing found</p>} />);
    expect(screen.queryByText('nothing found')).not.toBeInTheDocument();
  });
});

/**
 * A SEMANTIC moment: an asset hit that came back because a clip matched.
 *
 * Note `documentKind: 'asset'` — that is not a shortcut in the fixture, it is the whole
 * difficulty. A vector lane joins its clips to the asset document, so there is no segment
 * document to label, and the row arrives claiming to be an asset while carrying an
 * interval and its evidence.
 */
function semanticMoment(overrides: Partial<AssetSearchItem> = {}): AssetSearchItem {
  return {
    docId: 't-1:asset-9',
    documentKind: 'asset',
    assetId: 'asset-9',
    title: 'Caminandes_3_Llamigos.mp4',
    assetType: 'video',
    startMs: 100_800,
    endMs: 110_800,
    semanticMoment: {
      score: 0.576,
      startSeconds: 100.8,
      endSeconds: 110.8,
      representation: 'visual',
      routeAlias: 'video-visual-segment',
      clipCount: 3,
    },
    score: 0.576,
    ...overrides,
  } as AssetSearchItem;
}

/**
 * A moment card labels itself `RESULTS.MOMENT_LABEL` and renders its span as timecode
 * text; an asset card is named for its title. That pair is the discriminator, because both
 * families render through `CardRoot` and so share `role="article"` — which branch of
 * `renderCard` ran is not otherwise observable.
 *
 * The label is the raw key rather than an interpolated string because the `useI18n` mock
 * at the top of this file returns keys.
 */
const MOMENT_CARD = 'RESULTS.MOMENT_LABEL';

describe('a semantic moment renders as a MOMENT card, not an asset card', () => {
  it('takes the moment branch even though its documentKind says asset', () => {
    // THE REGRESSION. `renderCard` gated on `isMomentItem`, which is
    // `documentKind !== 'asset'`, so every semantic moment fell through to `AssetCard`:
    // the user was told a moment matched and shown the asset's generic thumbnail with no
    // timecode. `toSemanticCardData` was written but unreachable — rollup tree-shook it
    // out of the bundle, which is how the omission stayed invisible through typecheck,
    // lint, unit tests and a build.
    renderBlended(<ContentResultList items={[semanticMoment()]} />);

    const card = screen.getByRole('article');
    expect(card).toHaveAccessibleName(MOMENT_CARD);
    // And it shows WHEN it matched. `01:40` is 100.8s, the merged span's in point.
    expect(screen.getByText(/01:40/)).toBeInTheDocument();
  });

  it('keeps two moments of one asset as two cards', () => {
    // They share `assetId` AND `docId` — only their spans differ — so this fails if any
    // step keys on either. One card here would be the per-asset view that per-segment
    // retrieval exists to replace.
    renderBlended(
      <ContentResultList
        items={[
          semanticMoment(),
          semanticMoment({
            startMs: 7_000,
            endMs: 13_800,
            semanticMoment: { score: 0.572, startSeconds: 7, endSeconds: 13.8, clipCount: 2 },
          }),
        ]}
      />
    );

    expect(screen.getAllByRole('article')).toHaveLength(2);
  });

  it('still renders a plain asset hit as an asset card', () => {
    // The additive guarantee: an asset row with no interval must not acquire a timecode.
    renderBlended(
      <ContentResultList
        items={[
          {
            docId: 't-1:asset-3',
            documentKind: 'asset',
            assetId: 'asset-3',
            title: 'Coffee_Run.mp4',
            assetType: 'video',
          } as AssetSearchItem,
        ]}
      />
    );

    expect(screen.getByRole('article')).not.toHaveAccessibleName(MOMENT_CARD);
  });
});

describe('blended result selection boundaries', () => {
  const asset = (id: string): AssetSearchItem =>
    ({
      docId: `t-1:${id}`,
      documentKind: 'asset',
      assetId: id,
      title: `${id}.mp4`,
      assetType: 'video',
    }) as AssetSearchItem;

  beforeEach(() => {
    selectionMocks.state.selected.clear();
    selectionMocks.state.lastSelectedId = null;
    selectionMocks.toggle.mockClear();
    selectionMocks.selectRange.mockClear();
    navigate.mockClear();
    gridMocks.controller = null;
    gridMocks.items = [];
  });

  it('never includes an interleaved moment id in an asset range', () => {
    renderBlended(
      <ContentResultList
        items={[
          asset('asset-a'),
          moment({ docId: 't-1:asset-m:audio.transcript:seg-m', assetId: 'asset-m' }),
          asset('asset-b'),
        ]}
      />
    );

    const controller = gridMocks.controller;
    expect(controller).not.toBeNull();
    const blendedIds = gridMocks.items.map((item) => item.id);
    expect(
      controller!.handlePress(gridMocks.items[1], { metaKey: true } as PressEvent, blendedIds)
    ).toBe(false);
    controller!.handlePress(gridMocks.items[0], { metaKey: true } as PressEvent, blendedIds);
    controller!.handlePress(gridMocks.items[2], { shiftKey: true } as PressEvent, blendedIds);

    expect(selectionMocks.toggle).toHaveBeenCalledTimes(1);
    expect(selectionMocks.toggle).toHaveBeenCalledWith('asset-a');
    expect(selectionMocks.selectRange).toHaveBeenCalledWith(['asset-a', 'asset-b']);
    expect([...selectionMocks.state.selected]).toEqual(['asset-a', 'asset-b']);
    expect(selectionMocks.state.selected).not.toContain('t-1:asset-m:audio.transcript:seg-m');
  });

  it('keeps a modifier press on a moment open-only', () => {
    renderBlended(<ContentResultList items={[moment()]} />);

    fireEvent.click(screen.getByRole('article', { name: MOMENT_CARD }), { metaKey: true });

    // Opens the moment (its seek point plus its segment identity), never selects it.
    expect(navigate).toHaveBeenCalledWith({
      to: '/assets/$assetId',
      params: { assetId: 'asset-1' },
      search: expect.objectContaining({ source: 'search', t: 12.5 }),
    });
    expect(selectionMocks.toggle).not.toHaveBeenCalled();
    expect(selectionMocks.selectRange).not.toHaveBeenCalled();
  });
});
