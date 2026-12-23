/**
 * SegmentMetadataTab — Component Tests (timeline metadata model).
 *
 * Lane groups render from the SERVER's marker-bar projection (labels, groups and
 * order are the server's, not re-derived here), payloads render with typed
 * actors, 👁 toggles the shared lane store, per-level toggles key
 * `{namespace}:{value}`, the transcript reader seeks + highlights, the lane
 * filter matches names, the cursor's Load-more fetches the next page, and the
 * candidate-held chip states are honest.
 */
import { describe, it, expect, vi, afterEach, beforeEach } from 'vitest';
import { render, screen, cleanup, renderHook, act, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import type { MarkerEditorSession } from '../useMarkerEditorSession';

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, vars?: Record<string, unknown>) =>
      vars ? `${key} ${Object.values(vars).join(' ')}` : key,
  }),
}));

const requestTransitionMock = vi.fn(async (transition: () => void) => {
  transition();
  return true;
});
vi.mock('../../../../context/SegmentEditorGuardContext', () => ({
  useSegmentEditorGuard: () => ({
    isDirty: false,
    setDirty: vi.fn(),
    requestTransition: requestTransitionMock,
  }),
}));

const barsMock = vi.fn();
const pagesMock = vi.fn();
const fetchNextPage = vi.fn();
vi.mock('../../../../api/segments', async () => {
  const actual = await vi.importActual<typeof import('../../../../api/segments')>(
    '../../../../api/segments'
  );
  return {
    ...actual,
    useMarkerBars: (assetId: string) => barsMock(assetId),
    useNamespaceSegments: (assetId: string, namespace: string, alias: string | null) =>
      pagesMock(assetId, namespace, alias),
    useSegmentVersions: () => ({
      data: { items: [{ version: 1 }] },
      isLoading: false,
    }),
  };
});

// The version plane is exercised in SegmentVersionPanel.test.tsx; here it is
// stubbed to a closed panel so these tests stay about the tab itself (and do
// not need a QueryClient for the history/diff queries it would fire).
const versionPanelMock = vi.fn();
vi.mock('../SegmentVersionPanel', () => ({
  SegmentVersionPanel: (props: { namespace: string | null; laneName?: string }) => {
    versionPanelMock(props);
    return props.namespace ? (
      <div data-testid="version-panel-open" data-lane={props.laneName ?? ''} />
    ) : null;
  },
}));

// The editor itself is covered separately; this suite verifies its contextual placement.
const markerEditorMock = vi.fn();
vi.mock('../MarkerEditor', async () => {
  const actual = await vi.importActual<typeof import('../MarkerEditor')>('../MarkerEditor');
  return {
    ...actual,
    MarkerInspection: ({ onEdit }: { onEdit: () => void }) => (
      <div data-testid="marker-inspection-stub">
        <button type="button" onClick={onEdit} data-testid="marker-edit-open">
          edit
        </button>
      </div>
    ),
    MarkerEditor: (props: {
      selection: unknown;
      row: { id: string };
      onClose: () => void;
      session: MarkerEditorSession;
    }) => {
      markerEditorMock(props);
      const value = String(props.session.state.draft.label ?? '');
      return (
        <div
          data-testid="marker-editor-stub"
          data-row={props.row.id}
          data-dirty={props.session.state.dirty || undefined}
        >
          <input
            aria-label="editor draft"
            value={value}
            onChange={(event) =>
              props.session.setState((current) => ({
                ...current,
                draft: { ...current.draft, label: event.target.value },
                dirty: true,
              }))
            }
          />
          <button type="button" onClick={props.onClose}>
            close editor
          </button>
        </div>
      );
    },
  };
});

// The asset read and the voice labels read — stubbed so these tests need no QueryClient.
// `assetMock` decides whether the asset has a media timeline (a live source or hour).
const assetMock = vi.fn((): { data: Record<string, unknown> | undefined } => ({
  data: { id: 'ast-1' },
}));
vi.mock('../../../../api/queries', () => ({
  useAsset: () => assetMock(),
}));
// The asset's entity links name a whole-asset run's diarizer labels; stubbed with no
// links, so the transcript falls back to the labels read and the turns themselves.
vi.mock('../../../../api/entities', () => ({
  useAssetEntities: () => ({ groups: [] }),
}));
const voiceLabelsMock = vi.fn<
  (
    assetId: string,
    personIds: readonly string[],
    options?: { enabled?: boolean }
  ) => {
    data: unknown;
  }
>(() => ({ data: undefined }));
const faceLabelsMock = vi.fn<
  (
    assetId: string,
    personIds: readonly string[],
    options?: { enabled?: boolean }
  ) => {
    data: unknown;
  }
>(() => ({ data: undefined }));
vi.mock('@/features/entities', () => ({
  VOICE_LABELS_MAX_PERSONS: 50,
  FACE_LABELS_MAX_PERSONS: 50,
  useVoiceLabels: (
    assetId: string,
    personIds: readonly string[],
    options?: { enabled?: boolean }
  ) => voiceLabelsMock(assetId, personIds, options),
  useFaceLabels: (assetId: string, personIds: readonly string[], options?: { enabled?: boolean }) =>
    faceLabelsMock(assetId, personIds, options),
}));

// Provenance name resolution — stubbed so these tests need no QueryClient. The
// `usr-` prefix mirrors the real resolver's "name when known, raw id when not".
const resolveUserMock = vi.fn((id: string) => (id === 'usr-alice' ? 'Alice Ng' : id));
vi.mock('@/shared/hooks/useUserLabels', () => ({
  useUserLabels: () => ({ resolveUser: resolveUserMock }),
}));

// The lane attribution line resolves a run-written lane's pipeline name with two
// execution queries. Rows that carry `createdByRunId` (the speaker-header fixtures)
// reach it, so it is stubbed like the other reads: unresolved, the line shows the actor.
vi.mock('../../../../api/writer-label', () => ({
  useWorkflowWriter: () => ({}),
}));

// The lane block's display settings (order, states, the field holding each job, each field's
// format and label) are a catalog read; each case states its own. Empty order is "the block is
// not read": a row then draws every detail. By default the block gives `label` the title job
// and `confidence` the confidence job.
interface LaneDisplay {
  order: string[];
  showOf: (name: string) => 'card' | 'more' | 'hidden';
  unnamedKeys: 'more' | 'hidden';
  jobs: ReadonlyMap<string, string>;
  formats: ReadonlyMap<string, { type: string; unit: string | null }>;
  labels: ReadonlyMap<string, { displayName: string }>;
}
const jobMap = (jobs: Record<string, string>) => new Map(Object.entries(jobs));
const defaultLaneDisplay = (over: Partial<LaneDisplay> = {}): LaneDisplay => ({
  order: [],
  showOf: () => 'card',
  unnamedKeys: 'more',
  jobs: jobMap({ title: 'label', confidence: 'confidence' }),
  formats: new Map(),
  labels: new Map(),
  ...over,
});
const laneDisplay = vi.hoisted(() => ({ value: null as unknown as LaneDisplay }));
laneDisplay.value = defaultLaneDisplay();
vi.mock('../../../../api/namespace-catalog', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../../../api/namespace-catalog')>()),
  useNamespaceFieldDisplay: () => laneDisplay.value,
}));

import { SegmentMetadataTab } from '../SegmentMetadataTab';
import { AssetWallClockProvider } from '../../../../hooks/useAssetTimeFormat';
import { setPreferredTimeZone } from '@/shared/utils/timeZone';
import type { MarkerBar } from '../../../../api/segments';
import {
  useAssetDetailActions,
  useCandidateLanes,
  useHiddenLanes,
  useSelectedMarker,
} from '../../../../store/assetDetailStore';
import { detailPlayerTimeStore } from '../../../../store/detailPlayerTimeStore';
function bar(over: Partial<MarkerBar> & Pick<MarkerBar, 'namespace' | 'alias'>): MarkerBar {
  return {
    id: `${over.namespace}#${over.alias}`,
    visibilityKey: over.namespace,
    label: over.namespace,
    group: 'Other',
    order: 1,
    version: 1,
    colorToken: 'neutral',
    colorOverride: null,
    markerCount: 0,
    flattenedCount: 0,
    levels: null,
    editable: false,
    editEndpoint: null,
    editableFields: [],
    defaultVisible: over.alias === 'production',
    ...over,
  };
}

/**
 * The projection's output, in the projection's own order.
 *
 * Fixtures are BARS now, not alias-map summaries: the tab folds a namespace's
 * production/candidate pair into one row, so the server emitting two bars is what
 * a two-state lane looks like. structure.shots has ONE bar on purpose —
 * `_alias_states` suppresses a candidate that equals production, so a lane with
 * nothing to review simply has no candidate bar.
 */
const bars: MarkerBar[] = [
  bar({
    namespace: 'structure.shots',
    alias: 'production',
    label: 'Shots',
    group: 'Structure',
    version: 2,
    markerCount: 2,
    levels: {
      field: 'shotType',
      display: 'nested',
      values: [
        { value: 'wide', label: 'Wide', order: 1 },
        { value: 'close', label: 'Close-up', order: 2 },
      ],
    },
  }),
  bar({
    namespace: 'audio.transcript',
    alias: 'production',
    label: 'Transcript',
    group: 'Audio',
    version: 4,
    markerCount: 2,
  }),
  bar({
    namespace: 'audio.transcript',
    alias: 'candidate',
    label: 'Transcript',
    group: 'Audio',
    version: 5,
    markerCount: 2,
  }),
  bar({
    namespace: 'editorial.highlights',
    alias: 'candidate',
    label: 'Highlights',
    group: 'Editorial',
    version: 1,
    markerCount: 1,
  }),
];

const itemsByNamespace: Record<string, unknown[]> = {
  'structure.shots': [
    {
      id: 'shot-1',
      timeRange: null,
      startMs: 0,
      endMs: 30_000,
      payload: { label: 'Harbor wide', shotType: 'wide', confidence: 0.91 },
      createdBy: 'run-1',
      createdByType: 'workflow',
    },
    {
      id: 'shot-2',
      timeRange: null,
      startMs: 30_000,
      endMs: 34_000,
      payload: { label: 'Skipper close', shotType: 'close' },
      createdBy: 'run-1',
      createdByType: 'workflow',
    },
  ],
  'audio.transcript': [
    {
      id: 'line-1',
      timeRange: null,
      startMs: 2000,
      endMs: 9000,
      payload: { label: 'Dawn breaks.' },
      createdBy: 'run-2',
      createdByType: 'workflow',
    },
    {
      id: 'line-2',
      timeRange: null,
      startMs: 9000,
      endMs: 14_000,
      payload: { label: 'Our drone lifts.' },
      createdBy: 'run-2',
      createdByType: 'workflow',
    },
  ],
  'editorial.highlights': [
    {
      id: 'hl-1',
      timeRange: null,
      startMs: 5000,
      endMs: 12_000,
      payload: { reason: 'Goal', score: 3 },
      createdBy: 'ak-1',
      createdByType: 'api_key',
    },
  ],
};

/** One face row, optionally attributed to a person. */
function faceRow(id: string, personId: string | null) {
  return {
    id,
    timeRange: null,
    startMs: 0,
    endMs: 2000,
    payload: personId ? { label: `face ${id}`, personId } : { label: `face ${id}` },
    createdBy: 'run-3',
    createdByType: 'workflow' as const,
  };
}

function pageResult(
  namespace: string,
  extra?: { hasNextPage?: boolean; isFetchNextPageError?: boolean }
) {
  return {
    data: {
      pages: [
        {
          namespace,
          alias: 'production',
          version: 1,
          items: itemsByNamespace[namespace] ?? [],
          pagination: { nextCursor: null, hasMore: false, pageSize: 200 },
        },
      ],
      pageParams: [undefined],
    },
    hasNextPage: extra?.hasNextPage ?? false,
    isFetchingNextPage: false,
    isFetchNextPageError: extra?.isFetchNextPageError ?? false,
    fetchNextPage,
  };
}

beforeEach(() => {
  requestTransitionMock.mockClear();
  detailPlayerTimeStore.getState().setDuration(134);
  detailPlayerTimeStore.getState().setCurrentTime(3);
  const { result } = renderHook(() => ({
    actions: useAssetDetailActions(),
    hidden: useHiddenLanes(),
    candidates: useCandidateLanes(),
  }));
  act(() => {
    for (const key of result.current.hidden) result.current.actions.toggleLane(key);
    // Candidate opt-in is store state too, so it leaks between tests exactly the
    // way lane visibility does.
    for (const ns of result.current.candidates) result.current.actions.toggleCandidateLane(ns);
  });
  barsMock.mockReturnValue({ data: bars, isLoading: false, isError: false });
  pagesMock.mockImplementation((_assetId: string, namespace: string) => pageResult(namespace));
});

afterEach(() => {
  cleanup();
  laneDisplay.value = defaultLaneDisplay();
  barsMock.mockReset();
  pagesMock.mockReset();
  fetchNextPage.mockReset();
  markerEditorMock.mockReset();
  const { result } = renderHook(() => useAssetDetailActions());
  act(() => result.current.clearMarkerSelection());
});

describe('SegmentMetadataTab', () => {
  it('renders the projection’s groups and labels, in the projection’s order', () => {
    render(<SegmentMetadataTab assetId="ast-1" />);

    const groups = screen
      .getAllByTestId(/segment-group-/)
      .map((el) => el.getAttribute('data-testid'));
    // Server order, verbatim. No client sort — a second ordering rule free to
    // disagree with the projection is the bug class this convergence removed.
    expect(groups).toEqual([
      'segment-group-Structure',
      'segment-group-Audio',
      'segment-group-Editorial',
    ]);
    expect(screen.getByTestId('segment-lane-structure.shots')).toHaveTextContent('Shots');
  });

  it('folds a namespace’s two alias bars into ONE lane row', () => {
    render(<SegmentMetadataTab assetId="ast-1" />);

    // audio.transcript arrives as two bars (production 4, candidate 5). The
    // player mounts both; a tab lane has one body, so it must appear once.
    expect(screen.getAllByTestId('segment-lane-audio.transcript')).toHaveLength(1);
    // …and the lane counter counts lanes, not bars: 3, not 4.
    expect(screen.getByText(/LANES_SUMMARY 3/)).toBeInTheDocument();
  });

  it('reads lanes through production and marks gated lanes candidate', () => {
    render(<SegmentMetadataTab assetId="ast-1" />);

    // production 4, newer candidate 5 pending.
    expect(screen.getByTestId('segment-lane-audio.transcript')).toHaveTextContent(
      'DETAIL.SHELL.SEGMENTS.CHIP_PRODUCTION 4'
    );
    expect(screen.getByTestId('segment-lane-audio.transcript')).toHaveTextContent(
      'DETAIL.SHELL.SEGMENTS.CHIP_PENDING 5'
    );
    // production null → the lane does NOT silently read through its candidate.
    // Candidate is opt-in: the old `production ?? candidate` fallback made a
    // draft lane render identically to an approved one, which in QC reads as
    // "signed off" when nothing is.
    expect(pagesMock).not.toHaveBeenCalledWith('ast-1', 'editorial.highlights', 'candidate');
    expect(pagesMock).toHaveBeenCalledWith('ast-1', 'editorial.highlights', null);
    // The lane stays discoverable — hiding the fallback must not hide the lane.
    expect(screen.getByTestId('segment-lane-editorial.highlights')).toBeInTheDocument();
  });

  it('offers a candidate opt-in only where a DISTINCT candidate exists', () => {
    render(<SegmentMetadataTab assetId="ast-1" />);
    // Candidate-only lane, and the lane whose candidate 5 is newer than
    // production 4, both offer it.
    expect(screen.getByTestId('candidate-toggle-editorial.highlights')).toBeInTheDocument();
    expect(screen.getByTestId('candidate-toggle-audio.transcript')).toBeInTheDocument();
    // structure.shots has candidate === production (2): the two aliases resolve
    // to identical rows, so a toggle would change nothing.
    expect(screen.queryByTestId('candidate-toggle-structure.shots')).toBeNull();
  });

  it('opting in reveals the candidate and labels it provisional', async () => {
    render(<SegmentMetadataTab assetId="ast-1" />);

    // Not shown until asked for.
    expect(screen.queryByTestId('provisional-editorial.highlights')).toBeNull();

    await userEvent.click(screen.getByTestId('candidate-toggle-editorial.highlights'));

    expect(pagesMock).toHaveBeenCalledWith('ast-1', 'editorial.highlights', 'candidate');
    // A visible candidate MUST say it is a draft, or opt-in reintroduces the
    // very ambiguity it was added to remove.
    expect(screen.getByTestId('provisional-editorial.highlights')).toBeInTheDocument();
  });

  it('shares the candidate opt-in through the store so the marker bars agree', async () => {
    render(<SegmentMetadataTab assetId="ast-1" />);
    const { result } = renderHook(() => useCandidateLanes());

    await userEvent.click(screen.getByTestId('candidate-toggle-editorial.highlights'));
    expect(result.current).toContain('editorial.highlights');
    await userEvent.click(screen.getByTestId('candidate-toggle-editorial.highlights'));
    expect(result.current).not.toContain('editorial.highlights');
  });

  it('👁 toggles the shared lane store (eyes never collapse)', async () => {
    render(<SegmentMetadataTab assetId="ast-1" />);
    const { result } = renderHook(() => useHiddenLanes());

    await userEvent.click(screen.getByTestId('eye-audio.transcript'));
    expect(result.current).toContain('audio.transcript');
    await userEvent.click(screen.getByTestId('eye-audio.transcript'));
    expect(result.current).not.toContain('audio.transcript');
  });

  it('the toolbar 👁 hides every lane, then shows them all again', async () => {
    render(<SegmentMetadataTab assetId="ast-1" />);
    const { result } = renderHook(() => useHiddenLanes());

    await userEvent.click(screen.getByTestId('eye-all-lanes'));
    expect([...result.current].sort()).toEqual(
      ['audio.transcript', 'editorial.highlights', 'structure.shots'].sort()
    );
    // A single lane shown again leaves the rest hidden...
    await userEvent.click(screen.getByTestId('eye-audio.transcript'));
    expect(result.current).not.toContain('audio.transcript');
    // ...and the toolbar eye, no longer "all hidden", hides everything again.
    await userEvent.click(screen.getByTestId('eye-all-lanes'));
    expect(result.current).toContain('audio.transcript');
    await userEvent.click(screen.getByTestId('eye-all-lanes'));
    expect(result.current).toEqual([]);
  });

  it('a group 👁 toggles only that group’s lanes', async () => {
    render(<SegmentMetadataTab assetId="ast-1" />);
    const { result } = renderHook(() => useHiddenLanes());

    await userEvent.click(screen.getByTestId('eye-group-Audio'));
    expect(result.current).toEqual(['audio.transcript']);
    await userEvent.click(screen.getByTestId('eye-group-Audio'));
    expect(result.current).toEqual([]);
  });

  it('level toggles key {namespace}:{value} and hide that level’s rows', async () => {
    render(<SegmentMetadataTab assetId="ast-1" />);
    const { result } = renderHook(() => useHiddenLanes());

    // Open the Shots lane to see its rows.
    await userEvent.click(screen.getByRole('button', { name: /^Shots/ }));
    expect(screen.getByText('Skipper close')).toBeInTheDocument();

    await userEvent.click(screen.getByTestId('level-structure.shots:close'));
    expect(result.current).toContain('structure.shots:close');
    expect(screen.queryByText('Skipper close')).toBeNull();
    expect(screen.getByText('Harbor wide')).toBeInTheDocument();
  });

  it('expands the transcript lane into the reader; click seeks; active line highlights', async () => {
    const onSeek = vi.fn();
    render(<SegmentMetadataTab assetId="ast-1" onSeek={onSeek} />);

    await userEvent.click(screen.getByRole('button', { name: /^Transcript/ }));
    const reader = screen.getByTestId('transcript-reader');
    // currentTime=3s → first line active.
    expect(reader.querySelector('[data-active]')?.textContent).toContain('Dawn breaks.');

    await userEvent.click(screen.getByRole('button', { name: /Our drone lifts/ }));
    expect(onSeek).toHaveBeenCalledWith(9);
  });

  it('a row click NAMES the marker as well as seeking', async () => {
    // The keystone. Row clicks used to seek and write nothing, so no other surface
    // could know which row was meant: measured on a test deployment with the playhead on one
    // segment, the editor card on a second and the only highlighted row on a third.
    const onSeek = vi.fn();
    const probe = renderHook(() => useSelectedMarker('ast-1'));
    render(<SegmentMetadataTab assetId="ast-1" onSeek={onSeek} />);

    await userEvent.click(screen.getByRole('button', { name: /^Transcript/ }));
    await userEvent.click(screen.getByRole('button', { name: /Our drone lifts/ }));

    expect(onSeek).toHaveBeenCalledWith(9);
    probe.rerender();
    // The bar id is the SERVER's (this fixture joins with `#`, the deployed
    // projection with `:`), which is the point of carrying it through the fold
    // instead of rebuilding `namespace:alias` on this side.
    expect(probe.result.current).toEqual({
      assetId: 'ast-1',
      barId: 'audio.transcript#production',
      segmentId: 'line-2',
      startMs: 9000,
      origin: 'panel',
    });
  });

  it('selection inspects in context and explicit Edit opens beneath the row', async () => {
    render(<SegmentMetadataTab assetId="ast-1" />);

    await userEvent.click(screen.getByRole('button', { name: /^Transcript/ }));
    await userEvent.click(screen.getByRole('button', { name: /Our drone lifts/ }));

    const detail = screen.getByTestId('segment-detail-line-2');
    expect(detail.previousElementSibling).toBe(screen.getByTestId('segment-row-line-2'));
    expect(screen.getByTestId('marker-inspection-stub')).toBeInTheDocument();
    expect(screen.queryByTestId('marker-editor-stub')).toBeNull();

    await userEvent.click(screen.getByTestId('marker-edit-open'));
    expect(screen.getByTestId('marker-editor-stub')).toHaveAttribute('data-row', 'line-2');

    await userEvent.click(screen.getByRole('button', { name: 'close editor' }));
    expect(screen.queryByTestId('marker-editor-stub')).toBeNull();
    await waitFor(() => expect(screen.getByTestId('marker-edit-open')).toHaveFocus());
  });

  it('uses the focused drawer on narrow layouts without opening it on selection', async () => {
    render(<SegmentMetadataTab assetId="ast-1" editorPlacement="drawer" />);

    await userEvent.click(screen.getByRole('button', { name: /^Transcript/ }));
    await userEvent.click(screen.getByRole('button', { name: /Our drone lifts/ }));
    expect(screen.queryByRole('dialog')).toBeNull();

    await userEvent.click(screen.getByTestId('marker-edit-open'));
    expect(await screen.findByRole('dialog')).toBeInTheDocument();
    expect(screen.getByTestId('marker-editor-stub')).toHaveAttribute('data-row', 'line-2');
  });

  it('preserves a dirty draft while responsive placement rerenders inline and drawer', async () => {
    const view = render(<SegmentMetadataTab assetId="ast-1" editorPlacement="inline" />);

    await userEvent.click(screen.getByRole('button', { name: /^Transcript/ }));
    await userEvent.click(screen.getByRole('button', { name: /Our drone lifts/ }));
    await userEvent.click(screen.getByTestId('marker-edit-open'));
    await userEvent.type(screen.getByRole('textbox', { name: 'editor draft' }), 'unsaved');
    expect(screen.getByTestId('marker-editor-stub')).toHaveAttribute('data-dirty', 'true');

    view.rerender(<SegmentMetadataTab assetId="ast-1" editorPlacement="drawer" />);
    expect(await screen.findByRole('dialog')).toBeInTheDocument();
    expect(screen.getByRole('textbox', { name: 'editor draft' })).toHaveValue('unsaved');
    expect(screen.getByTestId('marker-editor-stub')).toHaveAttribute('data-dirty', 'true');

    view.rerender(<SegmentMetadataTab assetId="ast-1" editorPlacement="inline" />);
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(screen.getByRole('textbox', { name: 'editor draft' })).toHaveValue('unsaved');
    expect(screen.getByTestId('marker-editor-stub')).toHaveAttribute('data-dirty', 'true');
  });

  it('keeps a dirty draft through harmless search filtering', async () => {
    render(<SegmentMetadataTab assetId="ast-1" />);

    await userEvent.click(screen.getByRole('button', { name: /^Transcript/ }));
    await userEvent.click(screen.getByRole('button', { name: /Our drone lifts/ }));
    await userEvent.click(screen.getByTestId('marker-edit-open'));
    await userEvent.type(screen.getByRole('textbox', { name: 'editor draft' }), 'unsaved');

    const search = screen.getByRole('textbox', { name: /SEARCH_PLACEHOLDER/ });
    await userEvent.type(search, 'shots');
    expect(requestTransitionMock).not.toHaveBeenCalled();
    expect(screen.queryByTestId('marker-editor-stub')).toBeNull();

    await userEvent.clear(search);
    expect(screen.getByRole('textbox', { name: 'editor draft' })).toHaveValue('unsaved');
    expect(screen.getByTestId('marker-editor-stub')).toHaveAttribute('data-dirty', 'true');
  });

  it('guards a visibility change that removes the dirty selected editor', async () => {
    render(<SegmentMetadataTab assetId="ast-1" />);

    await userEvent.click(screen.getByRole('button', { name: /^Transcript/ }));
    await userEvent.click(screen.getByRole('button', { name: /Our drone lifts/ }));
    await userEvent.click(screen.getByTestId('marker-edit-open'));
    await userEvent.type(screen.getByRole('textbox', { name: 'editor draft' }), 'unsaved');
    await userEvent.click(screen.getByTestId('eye-audio.transcript'));

    expect(requestTransitionMock).toHaveBeenCalledOnce();
    expect(screen.queryByTestId('marker-editor-stub')).toBeNull();
  });

  it('marks the named row, and keeps the playhead cue distinct from it', async () => {
    const onSeek = vi.fn();
    render(<SegmentMetadataTab assetId="ast-1" onSeek={onSeek} />);

    await userEvent.click(screen.getByRole('button', { name: /^Transcript/ }));
    const reader = screen.getByTestId('transcript-reader');
    // currentTime=3s → the FIRST line is where the playhead is.
    expect(reader.querySelector('[data-active]')?.textContent).toContain('Dawn breaks.');

    await userEvent.click(screen.getByRole('button', { name: /Our drone lifts/ }));

    // Two cues, two meanings, two rows: selection is the row the reader named,
    // `data-active` is where the playhead happens to be. Conflating them is what
    // made the panel look like it disagreed with itself.
    expect(reader.querySelector('[data-selected]')?.textContent).toContain('Our drone lifts');
    expect(reader.querySelector('[aria-current="true"]')?.textContent).toContain('Our drone lifts');
    expect(reader.querySelector('[data-active]')?.textContent).toContain('Dawn breaks.');
  });

  it('a selection made on the CANVAS reveals and marks the row', async () => {
    // Lanes are collapsed by default, so a marker clicked on the timeline used to
    // leave the panel showing an editor card for a row that was not even rendered.
    const { result } = renderHook(() => useAssetDetailActions());
    render(<SegmentMetadataTab assetId="ast-1" />);

    expect(screen.queryByTestId('transcript-reader')).not.toBeInTheDocument();

    act(() =>
      result.current.toggleMarkerSelection({
        assetId: 'ast-1',
        barId: 'audio.transcript#production',
        segmentId: 'line-1',
        startMs: 2000,
        origin: 'player',
      })
    );

    const reader = await screen.findByTestId('transcript-reader');
    expect(reader.querySelector('[data-selected]')?.textContent).toContain('Dawn breaks.');
  });

  it('does not mark a row when the selection names a different lane', async () => {
    const { result } = renderHook(() => useAssetDetailActions());
    render(<SegmentMetadataTab assetId="ast-1" />);

    await userEvent.click(screen.getByRole('button', { name: /^Transcript/ }));
    act(() =>
      result.current.toggleMarkerSelection({
        assetId: 'ast-1',
        // Same segment id, different bar — ids are only unique within a lane.
        barId: 'editorial.highlights#candidate',
        segmentId: 'line-1',
        startMs: 2000,
        origin: 'player',
      })
    );

    expect(screen.getByTestId('transcript-reader').querySelector('[data-selected]')).toBeNull();
  });

  it('seeks from the row without duplicating controls or interrupting text selection', async () => {
    const onSeek = vi.fn();
    render(<SegmentMetadataTab assetId="ast-1" onSeek={onSeek} />);

    await userEvent.click(screen.getByRole('button', { name: /^Shots/ }));
    const row = screen.getByTestId('segment-row-shot-2');

    await userEvent.click(row);
    expect(onSeek).toHaveBeenCalledOnce();
    expect(onSeek).toHaveBeenCalledWith(30);
    expect(row).toHaveAttribute('aria-current', 'true');

    onSeek.mockClear();
    await userEvent.click(row.querySelector('button')!);
    expect(onSeek).toHaveBeenCalledOnce();
    expect(onSeek).toHaveBeenCalledWith(30);

    onSeek.mockClear();
    const label = screen.getByText('Skipper close');
    const selectionSpy = vi.spyOn(window, 'getSelection').mockReturnValue({
      isCollapsed: false,
      rangeCount: 1,
      anchorNode: label.firstChild,
      focusNode: label.firstChild,
    } as unknown as Selection);
    await userEvent.click(label);
    selectionSpy.mockRestore();
    expect(onSeek).not.toHaveBeenCalled();
  });

  it('keeps panel clicks anchored and reveals only external marker selections', async () => {
    const reveal = vi.fn();
    (Element.prototype as unknown as Record<string, unknown>).scrollIntoView = reveal;
    try {
      const { result } = renderHook(() => useAssetDetailActions());
      render(<SegmentMetadataTab assetId="ast-1" onSeek={vi.fn()} />);
      await userEvent.click(screen.getByRole('button', { name: /^Shots/ }));
      reveal.mockClear();

      await userEvent.click(screen.getByTestId('segment-row-shot-2'));
      expect(reveal).not.toHaveBeenCalled();

      act(() =>
        result.current.toggleMarkerSelection({
          assetId: 'ast-1',
          barId: 'structure.shots#production',
          segmentId: 'shot-1',
          startMs: 0,
          origin: 'timeline',
        })
      );
      expect(reveal).toHaveBeenCalledOnce();
      expect(reveal).toHaveBeenCalledWith({ block: 'nearest' });

      reveal.mockClear();
      act(() => detailPlayerTimeStore.getState().setCurrentTime(31));
      expect(reveal).not.toHaveBeenCalled();
    } finally {
      delete (Element.prototype as unknown as Record<string, unknown>).scrollIntoView;
    }
  });

  it('renders payload details and the typed actor on generic rows', async () => {
    render(<SegmentMetadataTab assetId="ast-1" />);

    await userEvent.click(screen.getByRole('button', { name: /^Highlights/ }));
    // payload.reason is the primary text (no label field on this schema).
    expect(screen.getByText('Goal')).toBeInTheDocument();
    // score renders as a schema-named detail; actor type names the API key.
    // Each detail is its own labelled value (dt/dd), not one ` · `-joined run, and an
    // unmapped field name renders humanized ("Score") rather than as a raw key.
    const score = document.querySelector('[data-field="score"]');
    expect(score?.querySelector('dt')).toHaveTextContent('Score');
    expect(score?.querySelector('dd')).toHaveTextContent('3');
    expect(screen.getByText(/ACTOR_API_KEY/)).toBeInTheDocument();
  });

  it('titles the row from the block’s title field and draws its confidence field as the chip', async () => {
    laneDisplay.value = defaultLaneDisplay({
      order: ['reason', 'score'],
      jobs: jobMap({ title: 'reason', confidence: 'score' }),
    });
    render(<SegmentMetadataTab assetId="ast-1" />);

    await userEvent.click(screen.getByRole('button', { name: /^Highlights/ }));
    const row = screen.getByTestId('segment-row-hl-1');
    expect(within(row).getByText('Goal')).toBeInTheDocument();
    // `score` is the confidence chip now, so it is not also a detail field.
    expect(document.querySelector('[data-field="score"]')).toBeNull();
    expect(within(row).getByText('DETAIL.SHELL.SEGMENTS.FIELD_CONFIDENCE')).toBeInTheDocument();
    expect(document.querySelector('[data-field="reason"]')).toBeNull();
  });

  it('keeps a hidden detail off the row, before and after its ＋ N more control is opened', async () => {
    laneDisplay.value = defaultLaneDisplay({
      order: ['reason', 'score', 'extra'],
      showOf: (name) => (name === 'score' ? 'hidden' : name === 'extra' ? 'more' : 'card'),
    });
    pagesMock.mockImplementation((_assetId: string, namespace: string) => {
      const page = pageResult(namespace);
      if (namespace === 'editorial.highlights') {
        page.data.pages[0].items = [
          {
            id: 'hl-3',
            timeRange: null,
            startMs: 1000,
            endMs: 2000,
            payload: { reason: 'Goal', score: 3, extra: 'e', stray: 's' },
            createdBy: 'ak-1',
            createdByType: 'api_key',
          },
        ];
      }
      return page;
    });
    render(<SegmentMetadataTab assetId="ast-1" />);

    await userEvent.click(screen.getByRole('button', { name: /^Highlights/ }));
    expect(document.querySelector('[data-field="score"]')).toBeNull();
    const more = screen.getByTestId('row-more-hl-3');
    // The control counts what is behind it: `extra` and the unnamed `stray`, not `score`.
    expect(more).toHaveTextContent('ROW_MORE 2');
    await userEvent.click(more);
    expect(document.querySelector('[data-field="extra"]')).not.toBeNull();
    expect(document.querySelector('[data-field="stray"]')).not.toBeNull();
    expect(document.querySelector('[data-field="score"]')).toBeNull();
  });

  it('offers no control for unnamed keys the block hides', async () => {
    laneDisplay.value = defaultLaneDisplay({ order: ['reason', 'score'], unnamedKeys: 'hidden' });
    pagesMock.mockImplementation((_assetId: string, namespace: string) => {
      const page = pageResult(namespace);
      if (namespace === 'editorial.highlights') {
        page.data.pages[0].items = [
          {
            id: 'hl-4',
            timeRange: null,
            startMs: 1000,
            endMs: 2000,
            payload: { reason: 'Goal', score: 3, stray: 's' },
            createdBy: 'ak-1',
            createdByType: 'api_key',
          },
        ];
      }
      return page;
    });
    render(<SegmentMetadataTab assetId="ast-1" />);

    await userEvent.click(screen.getByRole('button', { name: /^Highlights/ }));
    expect(screen.queryByTestId('row-more-hl-4')).toBeNull();
    expect(document.querySelector('[data-field="stray"]')).toBeNull();
  });

  it('folds a row’s folded details under its own ＋ N more control', async () => {
    laneDisplay.value = defaultLaneDisplay({
      order: ['reason', 'score'],
      showOf: (name) => (name === 'score' ? 'more' : 'card'),
    });
    render(<SegmentMetadataTab assetId="ast-1" />);

    await userEvent.click(screen.getByRole('button', { name: /^Highlights/ }));
    expect(document.querySelector('[data-field="score"]')).toBeNull();
    const more = screen.getByTestId('row-more-hl-1');
    expect(more).toHaveTextContent('ROW_MORE 1');
    expect(more).toHaveAccessibleName(/ROW_MORE_LABEL 1/);

    await userEvent.click(more);
    expect(document.querySelector('[data-field="score"] dd')).toHaveTextContent('3');
    expect(screen.queryByTestId('row-more-hl-1')).toBeNull();
  });

  it('draws a row’s details in the block’s order, and offers no control when none is folded', async () => {
    laneDisplay.value = defaultLaneDisplay({ order: ['score', 'reason'] });
    pagesMock.mockImplementation((_assetId: string, namespace: string) => {
      const page = pageResult(namespace);
      if (namespace === 'editorial.highlights') {
        page.data.pages[0].items = [
          {
            id: 'hl-2',
            timeRange: null,
            startMs: 1000,
            endMs: 2000,
            payload: { label: 'Two', keywords: ['a', 'b'], score: 4 },
            createdBy: 'ak-1',
            createdByType: 'api_key',
          },
        ];
      }
      return page;
    });
    render(<SegmentMetadataTab assetId="ast-1" />);

    await userEvent.click(screen.getByRole('button', { name: /^Highlights/ }));
    const row = screen.getByTestId('row-fields-hl-2');
    // `keywords` is a loose key (the block does not name it), so it is folded, not drawn.
    expect(row.querySelectorAll('[data-field]')).toHaveLength(1);
    expect(row.querySelector('[data-field="score"]')).not.toBeNull();
    expect(screen.getByTestId('row-more-hl-2')).toHaveTextContent('ROW_MORE 1');
  });

  it('colours rows per ENTITY when the lane declares colorBy', async () => {
    // Two rows about the same person must share a colour; a third about someone
    // else must not. The key is the entity, so nothing is stored per marker.
    barsMock.mockReturnValue({
      data: [
        bar({
          namespace: 'appearances.faces',
          alias: 'production',
          label: 'Faces',
          group: 'People',
          colorToken: 'people',
          colorBy: 'personId',
          version: 1,
          markerCount: 3,
        }),
      ],
      isLoading: false,
      isError: false,
    });
    pagesMock.mockImplementation(() => ({
      data: {
        pages: [
          {
            namespace: 'appearances.faces',
            alias: 'production',
            version: 1,
            items: [
              { ...faceRow('f1', 'p-1'), startMs: 0 },
              { ...faceRow('f2', 'p-1'), startMs: 4000 },
              { ...faceRow('f3', 'p-2'), startMs: 8000 },
              { ...faceRow('f4', null), startMs: 12_000 },
            ],
            pagination: { nextCursor: null, hasMore: false, pageSize: 200 },
          },
        ],
        pageParams: [undefined],
      },
      hasNextPage: false,
      isFetchingNextPage: false,
      fetchNextPage,
    }));

    render(<SegmentMetadataTab assetId="ast-1" />);
    await userEvent.click(screen.getByRole('button', { name: /^Faces/ }));

    const colorOf = (id: string) =>
      screen.getByTestId(`row-entity-${id}`).getAttribute('style') ?? '';
    expect(colorOf('f1')).toBe(colorOf('f2'));
    expect(colorOf('f1')).not.toBe(colorOf('f3'));
    // An unidentified face gets NO dot rather than a colour hashed from nothing.
    expect(screen.queryByTestId('row-entity-f4')).toBeNull();
    // Colour is never the only cue — the entity is on the dot itself.
    expect(screen.getByTestId('row-entity-f1')).toHaveAttribute('data-entity', 'p-1');
  });

  it('renders no entity dots on a lane that does not declare colorBy', async () => {
    render(<SegmentMetadataTab assetId="ast-1" />);
    await userEvent.click(screen.getByRole('button', { name: /^Highlights/ }));
    expect(screen.queryByTestId('row-entity-hl-1')).toBeNull();
  });

  it('humanizes raw speaker lanes and speaker ids, and follows playback on generic rows', async () => {
    barsMock.mockReturnValue({
      data: [
        bar({
          namespace: 'audio.speaker-turns',
          alias: 'production',
          label: 'audio.speaker-turns',
          group: 'Audio',
          colorToken: 'people',
          colorBy: 'speaker',
          markerCount: 2,
        }),
      ],
      isLoading: false,
      isError: false,
    });
    pagesMock.mockImplementation(() => ({
      data: {
        pages: [
          {
            namespace: 'audio.speaker-turns',
            alias: 'production',
            version: 1,
            items: [
              {
                id: 'turn-1',
                timeRange: null,
                startMs: 0,
                endMs: 5000,
                payload: {
                  speaker: 'SPEAKER_00',
                  label: 'First spoken turn.',
                  confidence: 0.91,
                },
                createdBy: 'run-1',
                createdByType: 'workflow',
              },
              {
                id: 'turn-2',
                timeRange: null,
                startMs: 5000,
                endMs: 10_000,
                payload: { speaker: 'SPEAKER_01', speakerName: 'Alice Example' },
                createdBy: 'run-1',
                createdByType: 'workflow',
              },
            ],
            pagination: { nextCursor: null, hasMore: false, pageSize: 500 },
          },
        ],
        pageParams: [undefined],
      },
      hasNextPage: false,
      isFetchingNextPage: false,
      fetchNextPage,
    }));

    render(<SegmentMetadataTab assetId="ast-1" />);
    expect(screen.getByText('Speaker turns')).toBeInTheDocument();
    await userEvent.click(screen.getByRole('button', { name: /^Speaker turns/ }));
    expect(screen.getByTestId('speaker-chip-turn-1')).toHaveTextContent('SPEAKER_NUMBER 1');
    expect(screen.getByTestId('row-primary-text-turn-1')).toHaveTextContent('First spoken turn.');
    expect(screen.getByTestId('row-fields-turn-1')).toHaveTextContent(
      'DETAIL.SHELL.SEGMENTS.FIELD_TRANSCRIPTION_CONFIDENCE'
    );
    expect(screen.getByTestId('row-fields-turn-1')).toHaveTextContent('91%');
    expect(screen.getByTestId('speaker-chip-turn-2')).toHaveTextContent('Alice Example');
    expect(screen.getByTestId('speaker-chip-turn-1').style.borderColor).not.toBe('');
    expect(screen.getByTestId('speaker-chip-turn-1').closest('[data-active]')).toBeInTheDocument();
  });

  it('names on-screen faces in the appearances lane by person or by number', async () => {
    barsMock.mockReturnValue({
      data: [
        bar({
          namespace: 'appearances.people',
          alias: 'production',
          label: 'People on screen',
          group: 'Video',
          colorToken: 'people',
          markerCount: 2,
        }),
      ],
      isLoading: false,
      isError: false,
    });
    faceLabelsMock.mockReturnValue({
      data: {
        faceMatching: true,
        faces: {},
        persons: { 'p-ada': { status: 'active', name: 'Ada Example' } },
      },
    });
    pagesMock.mockImplementation(() => ({
      data: {
        pages: [
          {
            namespace: 'appearances.people',
            alias: 'production',
            version: 1,
            items: [
              {
                id: 'face-1',
                timeRange: null,
                startMs: 0,
                endMs: 8000,
                payload: {
                  personId: 'p-ada',
                  nameSource: 'collection_match',
                  hourFaceId: 'F1',
                  faceAssignmentId: 'b1b2c3d4e5f60718',
                },
                createdBy: 'run-1',
                createdByType: 'workflow',
              },
              {
                id: 'face-2',
                timeRange: null,
                startMs: 8000,
                endMs: 12_000,
                payload: {
                  label: 'Face 7',
                  globalFaceId: 'fc_7',
                  nameSource: 'machine_recurrence',
                  hourFaceId: 'F2',
                  faceAssignmentId: 'b1b2c3d4e5f60718',
                },
                createdBy: 'run-1',
                createdByType: 'workflow',
              },
            ],
            pagination: { nextCursor: null, hasMore: false, pageSize: 500 },
          },
        ],
        pageParams: [undefined],
      },
      hasNextPage: false,
      isFetchingNextPage: false,
      fetchNextPage,
    }));

    render(<SegmentMetadataTab assetId="ast-1" />);
    await userEvent.click(screen.getByRole('button', { name: /^People on screen/ }));
    expect(screen.getByTestId('speaker-chip-face-1')).toHaveTextContent('Ada Example');
    expect(screen.getByTestId('speaker-chip-face-1-face')).toBeInTheDocument();
    expect(screen.getByTestId('speaker-chip-face-2')).toHaveTextContent(
      'DETAIL.SHELL.SEGMENTS.FACE_UNNAMED'
    );
    // The stored English label is never shown as text of its own.
    expect(screen.queryByTestId('row-primary-text-face-2')).toBeNull();
    expect(faceLabelsMock).toHaveBeenCalledWith('ast-1', ['p-ada'], { enabled: true });
  });

  it('deduplicates page overlap and keeps the complete lane in timeline order', async () => {
    pagesMock.mockImplementation((_assetId: string, namespace: string) => ({
      data: {
        pages: [
          {
            namespace,
            alias: 'production',
            version: 1,
            items: [itemsByNamespace['structure.shots'][1]],
            pagination: { nextCursor: 'next', hasMore: true, pageSize: 1 },
          },
          {
            namespace,
            alias: 'production',
            version: 1,
            items: [itemsByNamespace['structure.shots'][0], itemsByNamespace['structure.shots'][1]],
            pagination: { nextCursor: null, hasMore: false, pageSize: 2 },
          },
        ],
        pageParams: [undefined, 'next'],
      },
      hasNextPage: false,
      isFetchingNextPage: false,
      fetchNextPage,
    }));
    barsMock.mockReturnValue({ data: [bars[0]], isLoading: false, isError: false });

    render(<SegmentMetadataTab assetId="ast-1" />);
    await userEvent.click(screen.getByRole('button', { name: /^Shots/ }));
    expect(screen.getAllByText('Skipper close')).toHaveLength(1);
    const rows = screen.getAllByTestId(/^row-fields-/).map((row) => row.dataset.testid);
    expect(rows).toEqual(['row-fields-shot-1', 'row-fields-shot-2']);
  });

  it('filters lanes by name and auto-expands matches', async () => {
    render(<SegmentMetadataTab assetId="ast-1" />);

    await userEvent.type(screen.getByRole('textbox', { name: /SEARCH_PLACEHOLDER/ }), 'shots');

    expect(screen.queryByTestId('segment-lane-audio.transcript')).toBeNull();
    expect(screen.queryByTestId('segment-lane-editorial.highlights')).toBeNull();
    // Auto-expanded: the row body is visible without clicking.
    expect(screen.getByText('Harbor wide')).toBeInTheDocument();
  });

  it('shows passive loading progress while the remaining pages auto-fetch', async () => {
    pagesMock.mockImplementation((_assetId: string, namespace: string) =>
      pageResult(namespace, { hasNextPage: namespace === 'audio.transcript' })
    );
    render(<SegmentMetadataTab assetId="ast-1" />);

    await userEvent.click(screen.getByRole('button', { name: /^Transcript/ }));
    expect(screen.getByRole('status')).toHaveTextContent('DETAIL.SHELL.SEGMENTS.LOADING_ALL');
    expect(screen.queryByTestId('load-more-audio.transcript')).toBeNull();
  });

  it('offers a retry instead of permanent loading after a lane page fails', async () => {
    pagesMock.mockImplementation((_assetId: string, namespace: string) =>
      pageResult(namespace, {
        hasNextPage: namespace === 'audio.transcript',
        isFetchNextPageError: namespace === 'audio.transcript',
      })
    );
    render(<SegmentMetadataTab assetId="ast-1" />);

    await userEvent.click(screen.getByRole('button', { name: /^Transcript/ }));
    expect(screen.getByRole('alert')).toHaveTextContent('DETAIL.SHELL.SEGMENTS.LOAD_FAILED');
    await userEvent.click(screen.getByRole('button', { name: 'DETAIL.SHELL.SEGMENTS.RETRY' }));
    expect(fetchNextPage).toHaveBeenCalledOnce();
    expect(screen.queryByText('DETAIL.SHELL.SEGMENTS.LOADING_ALL')).toBeNull();
  });

  it('names who wrote the lane on one line and opens the history at that version', async () => {
    render(<SegmentMetadataTab assetId="ast-1" />);
    await userEvent.click(screen.getByTestId('candidate-toggle-editorial.highlights'));
    await userEvent.click(screen.getByRole('button', { name: /^Highlights/ }));

    // Provenance is no longer a disclosure in the lane: that moved to the version row.
    expect(screen.queryByTestId('segment-provenance-editorial.highlights')).toBeNull();
    const line = screen.getByTestId('lane-provenance-line-editorial.highlights');
    // A machine writer reads as its type, never its raw id.
    expect(line).toHaveTextContent('DETAIL.SHELL.SEGMENTS.ACTOR_API_KEY');
    expect(line).not.toHaveTextContent('ak-1');
    expect(line).toHaveTextContent('DETAIL.SHELL.SEGMENTS.VERSION_LABEL');
    expect(line).toHaveTextContent('DETAIL.SHELL.METADATA.PROVENANCE_STATE_CANDIDATE');

    await userEvent.click(line);
    expect(screen.getByTestId('version-panel-open')).toHaveAttribute('data-lane', 'Highlights');
    expect(versionPanelMock).toHaveBeenLastCalledWith(
      expect.objectContaining({
        namespace: 'editorial.highlights',
        focusVersion: 1,
        displayedAlias: 'candidate',
      })
    );
  });

  it('opens the history on the version the lane shows from the version chip too', async () => {
    render(<SegmentMetadataTab assetId="ast-1" />);
    await userEvent.click(screen.getByTestId('candidate-toggle-editorial.highlights'));
    await userEvent.click(screen.getByTestId('lane-history-editorial.highlights'));
    expect(versionPanelMock).toHaveBeenLastCalledWith(
      expect.objectContaining({ focusVersion: 1, displayedAlias: 'candidate' })
    );
  });

  it('opens the version panel from the lane chip with that lane’s display name', async () => {
    render(<SegmentMetadataTab assetId="ast-1" />);

    // Closed until asked for — the chip is the way in.
    expect(screen.queryByTestId('version-panel-open')).toBeNull();

    await userEvent.click(screen.getByTestId('lane-history-audio.transcript'));
    const panel = screen.getByTestId('version-panel-open');
    expect(panel).toHaveAttribute('data-lane', 'Transcript');
    expect(versionPanelMock).toHaveBeenCalledWith(
      expect.objectContaining({ namespace: 'audio.transcript' })
    );
  });

  it('the version chip does not disclose the lane (separate controls)', async () => {
    render(<SegmentMetadataTab assetId="ast-1" />);

    // Clicking the chip must not expand the rows — that is the chevron's job.
    await userEvent.click(screen.getByTestId('lane-history-structure.shots'));
    expect(screen.queryByText('Harbor wide')).toBeNull();
  });

  it('lets a lane header reopen a lane after ⌃⌄ all (override is not sticky)', async () => {
    render(<SegmentMetadataTab assetId="ast-1" />);
    const shots = () => screen.getByRole('button', { name: /^Shots/ });

    // Collapse all, then click one lane header: it must open. Regression —
    // `forcedOpen` used to win over per-lane state forever, so after
    // "collapse all" every header was a dead control.
    await userEvent.click(screen.getByRole('button', { name: /COLLAPSE_ALL/ }));
    expect(screen.queryByText('Harbor wide')).toBeNull();

    await userEvent.click(shots());
    expect(screen.getByText('Harbor wide')).toBeInTheDocument();

    // Symmetrically: expand all, then a header click must close that lane.
    await userEvent.click(screen.getByRole('button', { name: /EXPAND_ALL/ }));
    expect(screen.getByText('Harbor wide')).toBeInTheDocument();

    await userEvent.click(shots());
    expect(screen.queryByText('Harbor wide')).toBeNull();
  });

  it('re-applies ⌃⌄ all to lanes that were toggled individually', async () => {
    render(<SegmentMetadataTab assetId="ast-1" />);

    // Open one lane by hand, then Collapse all must still collapse it.
    await userEvent.click(screen.getByRole('button', { name: /^Shots/ }));
    expect(screen.getByText('Harbor wide')).toBeInTheDocument();

    await userEvent.click(screen.getByRole('button', { name: /COLLAPSE_ALL/ }));
    expect(screen.queryByText('Harbor wide')).toBeNull();
  });

  it('renders honest empty and error states', () => {
    barsMock.mockReturnValue({ data: [], isLoading: false, isError: false });
    render(<SegmentMetadataTab assetId="ast-1" />);
    expect(screen.getByTestId('segments-empty')).toBeInTheDocument();
    cleanup();

    barsMock.mockReturnValue({ data: undefined, isLoading: false, isError: true });
    render(<SegmentMetadataTab assetId="ast-1" />);
    expect(screen.getByTestId('segments-error')).toBeInTheDocument();
  });

  it('says so when the filter matches nothing, with the way out', async () => {
    render(<SegmentMetadataTab assetId="ast-1" />);
    await userEvent.type(screen.getByRole('textbox', { name: /SEARCH_PLACEHOLDER/ }), 'zzz');

    expect(screen.getByTestId('segments-no-matches')).toBeInTheDocument();
    await userEvent.click(screen.getByRole('button', { name: /CLEAR_FILTERS/ }));
    expect(screen.getByTestId('segment-lane-audio.transcript')).toBeInTheDocument();
  });

  it('hands the player’s marker selection to contextual inspection before editing', async () => {
    const { result } = renderHook(() => useAssetDetailActions());
    render(<SegmentMetadataTab assetId="ast-1" />);
    expect(screen.queryByTestId('marker-inspection-stub')).toBeNull();

    act(() => {
      result.current.toggleCandidateLane('audio.transcript');
      result.current.toggleMarkerSelection({
        assetId: 'ast-1',
        barId: 'audio.transcript#candidate',
        segmentId: 'line-2',
        startMs: 9000,
        origin: 'player',
      });
    });

    expect(screen.getByTestId('marker-inspection-stub')).toBeInTheDocument();
    expect(screen.queryByTestId('marker-editor-stub')).toBeNull();
    await userEvent.click(screen.getByTestId('marker-edit-open'));
    expect(markerEditorMock).toHaveBeenLastCalledWith(
      expect.objectContaining({
        assetId: 'ast-1',
        selection: expect.objectContaining({ segmentId: 'line-2' }),
        bar: expect.objectContaining({ id: 'audio.transcript#candidate' }),
        row: expect.objectContaining({ id: 'line-2' }),
      })
    );
  });

  it('does not open the editor for a selection from another asset', () => {
    const { result } = renderHook(() => useAssetDetailActions());
    render(<SegmentMetadataTab assetId="ast-1" />);

    act(() =>
      result.current.toggleMarkerSelection({
        assetId: 'ast-2',
        barId: 'audio.transcript#production',
        segmentId: 'line-1',
        startMs: 2000,
        origin: 'player',
      })
    );

    expect(screen.queryByTestId('marker-editor-stub')).toBeNull();
  });
});

describe('lane header layout — nothing overflows onto the version chip', () => {
  /**
   * Found in a browser, measured, not caught here.
   *
   * jsdom has no layout, so this cannot assert pixels. What it CAN pin are the
   * three contracts that made the overlap possible: the disclosure button clipped
   * nothing, the coverage bar demanded a floor width it could not have, and the
   * lane name refused to give way. With a long chip ("v2 · candidate v14 pending")
   * the bar escaped its parent by ~81px and painted through the chip's text —
   * striking out the one place the tab reports a pending draft.
   */
  const laneRow = (namespace: string) =>
    screen.getByTestId(`lane-history-${namespace}`).parentElement!;

  it('clips the disclosure button so a child cannot paint outside it', () => {
    render(<SegmentMetadataTab assetId="ast-1" />);
    const disclosure = laneRow('audio.transcript').querySelector('button[aria-expanded]')!;
    expect(disclosure.className).toContain('overflow-hidden');
    // Still able to shrink — clipping alone would just hide content.
    expect(disclosure.className).toContain('min-w-0');
  });

  it('lets the coverage micro-bar collapse instead of forcing the row wider', () => {
    render(<SegmentMetadataTab assetId="ast-1" />);
    const disclosure = laneRow('audio.transcript').querySelector('button[aria-expanded]')!;
    const micro = disclosure.querySelector('span.relative')!;
    // `min-w-9` was the floor the flex layout satisfied by overflowing the parent.
    expect(micro.className).not.toContain('min-w-9');
    expect(micro.className).toContain('min-w-0');
  });

  it('lets a long row label WRAP rather than ellipsising it', async () => {
    // A row label is a payload value, so it can be a sentence — a lyric line, a
    // caption, a long section name. `truncate` implies `white-space: nowrap`, which
    // made every such value one ellipsised line with the remainder unreachable.
    // Non-prose lanes get this renderer, so the fix has to live here and not only
    // in the prose-lane classification.
    render(<SegmentMetadataTab assetId="ast-1" />);
    await userEvent.click(screen.getByRole('button', { name: /^Shots/ }));

    const label = screen.getByText('Skipper close');
    expect(label.className).toContain('break-words');
    expect(label.className).not.toContain('truncate');
    // The timecode aligns to the FIRST line of a wrapped label, not to its middle.
    expect(label.parentElement?.className).toContain('items-start');
  });

  it('truncates the lane name rather than pushing the chip', () => {
    render(<SegmentMetadataTab assetId="ast-1" />);
    const disclosure = laneRow('audio.transcript').querySelector('button[aria-expanded]')!;
    const label = [...disclosure.querySelectorAll('span')].find(
      (s) => s.textContent === 'Transcript'
    )!;
    expect(label.className).toContain('truncate');
    // A floor, not `min-w-0`: shrinking the name to nothing traded one defect for
    // another — the row became legible and anonymous. The coverage bar collapses
    // first, then the name ellipsizes, and it always keeps a few characters.
    expect(label.className).toContain('min-w-[3.5rem]');
    // Truncating is only acceptable because the full name stays reachable.
    expect(label).toHaveAttribute(
      'title',
      'DETAIL.SHELL.SEGMENTS.LANE_TITLE Transcript audio.transcript'
    );
  });

  it('keeps the version chip unshrinkable — it is the thing being protected', () => {
    render(<SegmentMetadataTab assetId="ast-1" />);
    const chip = screen.getByTestId('lane-history-audio.transcript');
    expect(chip.className).toContain('flex-shrink-0');
    expect(chip.className).toContain('whitespace-nowrap');
  });
});

describe('transcript speaker headers', () => {
  const transcriptBar = bar({
    namespace: 'audio.transcript',
    alias: 'production',
    label: 'Transcript',
    group: 'Audio',
    markerCount: 3,
  });
  const turnsBar = bar({
    namespace: 'audio.speaker-turns',
    alias: 'production',
    label: 'Speaker turns',
    group: 'Audio',
    colorToken: 'people',
    markerCount: 2,
  });
  const cue = (
    id: string,
    startMs: number,
    endMs: number,
    payload: Record<string, unknown>,
    run: string | null = 'run-a'
  ) => ({
    id,
    timeRange: null,
    startMs,
    endMs,
    payload,
    createdBy: 'run-a',
    createdByType: 'workflow' as const,
    createdByRunId: run,
  });
  const page = (namespace: string, items: unknown[], hasNextPage = false) => ({
    data: {
      pages: [
        {
          namespace,
          alias: 'production',
          version: 1,
          items,
          pagination: { nextCursor: hasNextPage ? 'c' : null, hasMore: hasNextPage, pageSize: 200 },
        },
      ],
      pageParams: [undefined],
    },
    hasNextPage,
    isFetchingNextPage: false,
    isFetchNextPageError: false,
    fetchNextPage,
  });
  const openTranscript = async () => {
    render(<SegmentMetadataTab assetId="ast-1" />);
    await userEvent.click(screen.getByRole('button', { name: /^Transcript/ }));
  };
  const headers = () =>
    screen.queryAllByTestId('transcript-speaker-header').map((el) => el.textContent ?? '');

  afterEach(() => {
    assetMock.mockReset();
    assetMock.mockImplementation(() => ({ data: { id: 'ast-1' } }));
    voiceLabelsMock.mockReset();
    voiceLabelsMock.mockImplementation(() => ({ data: undefined }));
  });

  it('heads each change of speaker from the turns lane, with a colour dot', async () => {
    assetMock.mockImplementation(() => ({
      data: { id: 'ast-1', mediaTimeline: { liveness: 'live' } },
    }));
    barsMock.mockReturnValue({ data: [transcriptBar, turnsBar], isLoading: false, isError: false });
    pagesMock.mockImplementation((_a: string, namespace: string) =>
      namespace === 'audio.speaker-turns'
        ? page(namespace, [
            cue('t1', 0, 4000, { speaker: 'H1', label: 'a' }),
            cue('t2', 4000, 9000, {
              speaker: 'H2',
              speakerName: 'Cleo',
              nameSource: 'transcript_inference',
              label: 'b',
            }),
          ])
        : page(namespace, [
            cue('c1', 0, 2000, { label: 'One.', speaker: 'w01_spk_0' }, 'run-1'),
            cue('c2', 2000, 3900, { label: 'Two.', speaker: 'w01_spk_0' }, 'run-1'),
            cue('c3', 4100, 8000, { label: 'Three.', speaker: 'w02_spk_0' }, 'run-2'),
          ])
    );

    await openTranscript();
    expect(headers()).toEqual([
      'DETAIL.SHELL.SEGMENTS.SPEAKER_NUMBER 1',
      expect.stringContaining('Cleo'),
    ]);
    const [first] = screen.getAllByTestId('transcript-speaker-header');
    expect(first).toHaveAttribute(
      'aria-label',
      'DETAIL.SHELL.SEGMENTS.SPEAKER_CHANGE DETAIL.SHELL.SEGMENTS.SPEAKER_NUMBER 1'
    );
    expect(first.querySelector('span[aria-hidden="true"]')?.getAttribute('style')).toContain(
      'background-color'
    );
    // A window-scoped label is never shown.
    expect(screen.queryByText(/w0\d_spk/)).toBeNull();
  });

  it('reads cue times as time of day for a live source on a real clock', async () => {
    // Time 0 is 2026-12-14T22:09:07Z, 17:09:07 in New York.
    assetMock.mockImplementation(() => ({
      data: {
        id: 'ast-1',
        mediaTimeline: {
          liveness: 'live',
          start: (BigInt(Date.UTC(2026, 11, 14, 22, 9, 7)) * 1_000_000n).toString(),
          clock: { kind: 'epoch_utc' },
        },
      },
    }));
    barsMock.mockReturnValue({ data: [transcriptBar], isLoading: false, isError: false });
    pagesMock.mockImplementation((_a: string, namespace: string) =>
      page(namespace, [cue('c1', 2000, 4000, { label: 'One.' })])
    );
    setPreferredTimeZone('America/New_York');
    try {
      render(
        <AssetWallClockProvider assetId="ast-1">
          <SegmentMetadataTab assetId="ast-1" />
        </AssetWallClockProvider>
      );
      await userEvent.click(screen.getByRole('button', { name: /^Transcript/ }));
      expect(await screen.findByText('17:09:09')).toBeInTheDocument();
    } finally {
      setPreferredTimeZone(null);
    }
  });

  it('marks a spoken name as unverified', async () => {
    barsMock.mockReturnValue({ data: [transcriptBar, turnsBar], isLoading: false, isError: false });
    pagesMock.mockImplementation((_a: string, namespace: string) =>
      namespace === 'audio.speaker-turns'
        ? page(namespace, [
            cue('t1', 0, 4000, {
              speaker: 'H1',
              speakerName: 'Cleo',
              nameSource: 'transcript_inference',
            }),
          ])
        : page(namespace, [cue('c1', 0, 2000, { label: 'One.' })])
    );

    await openTranscript();
    expect(screen.getByTestId('transcript-speaker-c1-unverified')).toHaveTextContent(
      'DETAIL.SHELL.SEGMENTS.SPEAKER_UNVERIFIED'
    );
  });

  it("shows a single-run VoD transcript's spk_N labels once it has fully loaded", async () => {
    barsMock.mockReturnValue({ data: [transcriptBar], isLoading: false, isError: false });
    pagesMock.mockImplementation((_a: string, namespace: string) =>
      page(namespace, [
        cue('c1', 0, 2000, { label: 'One.', speaker: 'spk_0' }),
        cue('c2', 2000, 4000, { label: 'Two.', speaker: 'spk_0' }),
        cue('c3', 4000, 6000, { label: 'Three.', speaker: 'spk_1' }),
      ])
    );

    await openTranscript();
    expect(headers()).toEqual([
      'DETAIL.SHELL.SEGMENTS.SPEAKER_NUMBER 1',
      'DETAIL.SHELL.SEGMENTS.SPEAKER_NUMBER 2',
    ]);
  });

  it('shows no speaker before the last page of a VoD transcript has loaded', async () => {
    barsMock.mockReturnValue({ data: [transcriptBar], isLoading: false, isError: false });
    pagesMock.mockImplementation((_a: string, namespace: string) =>
      page(namespace, [cue('c1', 0, 2000, { label: 'One.', speaker: 'spk_0' })], true)
    );

    await openTranscript();
    expect(headers()).toEqual([]);
  });

  it('shows no speaker on a live transcript written by many runs', async () => {
    assetMock.mockImplementation(() => ({
      data: { id: 'ast-1', mediaTimeline: { liveness: 'live' } },
    }));
    barsMock.mockReturnValue({ data: [transcriptBar], isLoading: false, isError: false });
    pagesMock.mockImplementation((_a: string, namespace: string) =>
      page(namespace, [
        cue('c1', 0, 2000, { label: 'One.', speaker: 'spk_0' }, 'run-1'),
        cue('c2', 2000, 4000, { label: 'Two.', speaker: 'spk_0' }, 'run-2'),
      ])
    );

    await openTranscript();
    expect(headers()).toEqual([]);
    expect(screen.queryByText(/spk_/)).toBeNull();
  });

  it('names a speaker from the labels read, marked as recognised by voice', async () => {
    barsMock.mockReturnValue({ data: [transcriptBar, turnsBar], isLoading: false, isError: false });
    pagesMock.mockImplementation((_a: string, namespace: string) =>
      namespace === 'audio.speaker-turns'
        ? page(namespace, [
            cue('t1', 0, 4000, {
              speaker: 'H1',
              speakerAssignmentId: 'abcdef0123456789',
              globalSpeakerId: 'vs_3',
            }),
          ])
        : page(namespace, [cue('c1', 0, 2000, { label: 'One.' })])
    );
    voiceLabelsMock.mockImplementation(() => ({
      data: {
        voiceMatching: true,
        speakers: {
          'abcdef0123456789/H1': {
            status: 'active',
            globalSpeakerId: 'vs_3',
            number: 3,
            personId: 'p-ada',
            personName: 'Ada Example',
          },
        },
        persons: {},
      },
    }));

    await openTranscript();
    expect(headers()).toEqual([expect.stringContaining('Ada Example')]);
    expect(screen.getByTestId('transcript-speaker-c1-voice')).toHaveTextContent(
      'DETAIL.SHELL.SEGMENTS.SPEAKER_RECOGNISED_BY_VOICE'
    );
    expect(voiceLabelsMock).toHaveBeenCalledWith('ast-1', [], { enabled: true });
  });

  it('ships the speaker strings in French', async () => {
    const fr = (await import('@/i18n/locales/fr/assets.json')).default as {
      DETAIL: { SHELL: { SEGMENTS: Record<string, string> } };
    };
    expect(fr.DETAIL.SHELL.SEGMENTS.SPEAKER_UNVERIFIED).toBe('Non vérifié');
    expect(fr.DETAIL.SHELL.SEGMENTS.SPEAKER_CHANGE).toBe('{{name}} prend la parole');
  });
});
