/**
 * The bin renders asset segments as timecoded items and launches a
 * run group on SUBJECTS — the refs the items stand for — not on asset ids.
 */
import type { ReactNode } from 'react';
import { fireEvent, render, screen, within } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

const mutate = vi.fn();
const navigate = vi.hoisted(() => vi.fn());
vi.mock('@tanstack/react-router', () => ({ useNavigate: () => navigate }));
const m = vi.hoisted(() => ({
  bulkAdd: vi.fn(async () => ({
    added: { count: 3, items: [] },
    skipped: { count: 0, items: [] },
    failed: { count: 0, items: [] },
  })),
}));
const actions = {
  closeBin: vi.fn(),
  removeItem: vi.fn(),
  clearBin: vi.fn(),
  setProfileId: vi.fn(),
  setActiveRunGroup: vi.fn(),
  setPanelWidth: vi.fn(),
};

const segmentItem = {
  ref: {
    kind: 'asset_segment',
    assetId: 'asset-1',
    extent: {
      kind: 'time_range',
      timeRange: {
        start_time: { value: 80_040, rate: 1000 },
        duration: { value: 25_080, rate: 1000 },
      },
    },
  },
  refKey: 'ASEG#asset-1#T#0000000080040000#0000000105120000',
  provenance: [{ namespace: 'audio.speaker-turns', version: 3, rowId: 'row-9' }],
  display: { name: 'Interview A', type: 'video', lane: 'audio.speaker-turns' },
  addedAt: 2,
};
const drawnItem = {
  ref: {
    kind: 'asset_segment',
    assetId: 'asset-2',
    extent: { kind: 'page_range', pageStart: 3, pageEnd: 4 },
  },
  refKey: 'ASEG#asset-2#G#000003#000004',
  display: { name: 'Contract.pdf', type: 'document' },
  addedAt: 3,
};
const assetItem = {
  ref: { kind: 'asset', assetId: 'asset-1' },
  refKey: 'ASSET#asset-1',
  display: { name: 'Interview A', type: 'video' },
  addedAt: 1,
};

vi.mock('@/features/auth', () => ({ useAuthUser: () => ({ id: 'u', tenantId: 't' }) }));
vi.mock('../store', () => ({
  useAssetBinView: () => 'bin',
  useActivityFocusId: () => null,
  useAssetBinIsOpen: () => true,
  useAssetBinItems: () => [assetItem, segmentItem, drawnItem],
  useActiveRunGroup: () => null,
  useAssetBinActions: () => actions,
}));
vi.mock('../hooks/useRunningRunGroupCount', () => ({
  useRunningRunGroupCount: () => 0,
}));
vi.mock('../api/runGroups', () => ({
  useRunGroupList: () => ({ data: undefined, hasNextPage: false, isFetchingNextPage: false }),
  useDismissRunGroup: () => ({ mutate: vi.fn() }),
  runGroupListItems: () => [],
  toActiveRunGroup: (g: unknown) => g,
  useRunnablePipelines: () => ({
    data: {
      environments: ['production'],
      pipelines: [
        {
          pipelineId: 'p-1',
          name: 'Segments only',
          environmentId: 'production',
          environments: ['production'],
          pipelineVersionId: 'v',
          accepts: ['any'],
          subjectKinds: ['asset_segment'],
          compatibleSubjectKeys: [segmentItem.refKey, drawnItem.refKey],
          totalSubjects: 3,
          triggerForm: [],
        },
      ],
    },
    isLoading: false,
    isError: false,
  }),
  useCreateRunGroup: () => ({ mutate, isPending: false }),
}));
vi.mock('@/features/collections/api', () => ({
  useCollections: () => ({
    data: [{ collectionId: 'col-1', name: 'Reel', assetCount: 0 }],
    isLoading: false,
  }),
  useBulkAddItemsToCollection: () => ({ mutateAsync: m.bulkAdd }),
}));
vi.mock('../components/PipelinePicker', () => ({
  PipelinePicker: ({
    data,
    onSelectPipeline,
  }: {
    data: { pipelines: unknown[] } | undefined;
    onSelectPipeline: (p: unknown) => void;
  }) => <button onClick={() => onSelectPipeline(data?.pipelines[0])}>pick-first-pipeline</button>,
}));
vi.mock('../components/TriggerForm', () => ({
  TriggerForm: ({ onSubmit }: { onSubmit: (v: Record<string, unknown>) => void }) => (
    <button onClick={() => onSubmit({ quality: 'high' })}>submit-form</button>
  ),
}));
vi.mock('../components/RunGroupProgress', () => ({ RunGroupProgress: () => null }));
vi.mock('@/shared/components/SlidePanel', () => ({
  SlidePanel: ({ children, footer }: { children: ReactNode; footer: ReactNode }) => (
    <div>
      {children}
      {footer}
    </div>
  ),
}));
vi.mock('@/config/design-system', () => {
  const Tooltip = ({ children }: { children: ReactNode }) => <>{children}</>;
  Tooltip.Trigger = ({ children }: { children: ReactNode }) => <>{children}</>;
  Tooltip.Content = ({ children }: { children: ReactNode }) => <>{children}</>;
  return {
    Button: ({
      children,
      onPress,
      isDisabled,
    }: {
      children: ReactNode;
      onPress: () => void;
      isDisabled?: boolean;
    }) => (
      <button onClick={onPress} disabled={isDisabled}>
        {children}
      </button>
    ),
    Tooltip,
  };
});
const downloadMock = vi.fn();
vi.mock('@/features/downloads', () => ({
  DownloadsActivity: () => null,
  useActiveDownloadCount: () => 0,
  useDownloads: () => ({ download: downloadMock, canDownload: true, isStarting: false }),
}));
vi.mock('@/shared/components/ui/primitives', () => ({
  ToggleButton: ({ children }: { children: ReactNode }) => (
    <button type="button">{children}</button>
  ),
  Spinner: () => null,
  Checkbox: ({ children }: { children: ReactNode }) => <label>{children}</label>,
  Select: ({ label }: { label: string }) => <div data-testid="bin-download-quality">{label}</div>,
  SelectItem: () => null,
  toast: { success: vi.fn(), warning: vi.fn(), error: vi.fn() },
}));
vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, opts?: Record<string, unknown>) =>
      opts ? `${key} ${JSON.stringify(opts)}` : key,
  }),
}));
vi.mock('@/shared/dnd', () => ({
  TIMELINE_ASSET_DRAG_MIME: 'application/test',
  serializeTimelineAssetDrag: (payload: unknown) => JSON.stringify(payload),
}));
vi.mock('@/utils/logger', () => ({ logger: { info: vi.fn(), error: vi.fn() } }));

import { AssetBinPanel } from './AssetBinPanel';

describe('AssetBinPanel segments', () => {
  it('renders a segment as a timecoded item naming kind and extent first', () => {
    render(<AssetBinPanel />);
    const segment = screen.getByRole('group', {
      name: 'BIN.ITEM_SEGMENT_LABEL {"extent":"00:01:20.040 → 00:01:45.120","name":"Interview A"}',
    });
    expect(segment.textContent).toContain('00:01:20.040 → 00:01:45.120');
    // The duration rides on the thumbnail, so the range is never truncated to fit it.
    expect(within(segment).getByTestId('bin-item-duration')).toHaveTextContent('25s');
    expect(within(segment).getByTestId('bin-item-extent')).toHaveTextContent(
      '00:01:20.040 → 00:01:45.120'
    );
    expect(segment.textContent).toContain('BIN.ITEM_LANE {"lane":"audio.speaker-turns"}');

    const pages = screen.getByRole('group', {
      name: 'BIN.ITEM_PAGES_LABEL {"extent":"p. 3–4","name":"Contract.pdf"}',
    });
    expect(pages.textContent).toContain('BIN.ITEM_DRAWN');

    expect(
      screen.getByRole('group', {
        name: 'BIN.ITEM_ASSET_LABEL {"type":"video","name":"Interview A"}',
      })
    ).toBeTruthy();
  });

  it('launches on the compatible subjects as refs, not on asset ids', () => {
    render(<AssetBinPanel />);
    fireEvent.click(screen.getByRole('button', { name: 'BIN.RUN_PIPELINE_COUNT {"count":3}' }));
    fireEvent.click(screen.getByText('pick-first-pipeline'));
    fireEvent.click(screen.getByText('submit-form'));

    expect(mutate).toHaveBeenCalledTimes(1);
    const body = mutate.mock.calls[0]?.[0] as {
      subjects: Array<Record<string, unknown>>;
      pipelineId: string;
    };
    expect(body.pipelineId).toBe('p-1');
    // The whole asset is not compatible with a segments-only pipeline and is left out.
    expect(body.subjects.map((s) => s.kind)).toEqual(['asset_segment', 'asset_segment']);
    expect(body.subjects[0]).toEqual({
      ...segmentItem.ref,
      provenance: segmentItem.provenance,
      assetType: 'video',
    });
    expect(body.subjects[1]).toEqual({ ...drawnItem.ref, assetType: 'document' });
    expect(body.subjects.some((s) => 'assetIds' in s || 'id' in s)).toBe(false);
  });

  it('adds segments to a collection as segments, with their provenance', async () => {
    render(<AssetBinPanel />);
    fireEvent.click(screen.getByRole('button', { name: 'CARD_ACTIONS.ADD_TO_COLLECTION' }));
    fireEvent.click(screen.getByRole('option'));
    const confirmButtons = screen.getAllByRole('button', {
      name: 'CARD_ACTIONS.ADD_TO_COLLECTION',
    });
    fireEvent.click(confirmButtons[confirmButtons.length - 1]!);
    await screen.findByRole('button', { name: 'BIN.RUN_PIPELINE_COUNT {"count":3}' });

    expect(m.bulkAdd).toHaveBeenCalledWith({
      collectionId: 'col-1',
      items: [
        { ref: assetItem.ref },
        { ref: segmentItem.ref, provenance: segmentItem.provenance },
        { ref: drawnItem.ref },
      ],
    });
  });

  it('drags a time segment of a video to the timeline; a page segment is not draggable', () => {
    render(<AssetBinPanel />);
    const segment = screen.getByRole('group', { name: /BIN\.ITEM_SEGMENT_LABEL/ });
    const pages = screen.getByRole('group', { name: /BIN\.ITEM_PAGES_LABEL/ });
    expect(segment.getAttribute('draggable')).toBe('true');
    expect(pages.getAttribute('draggable')).toBe('false');

    const data: Record<string, string> = {};
    fireEvent.dragStart(segment, {
      dataTransfer: { setData: (k: string, v: string) => (data[k] = v), effectAllowed: '' },
    });
    expect(JSON.parse(data['application/test']!)).toEqual({
      items: [{ ref: segmentItem.ref, name: 'Interview A', kind: 'video' }],
    });
  });

  it('dragging a selected row carries the selection in bin order (mixed drop)', () => {
    render(<AssetBinPanel />);
    const segment = screen.getByRole('group', { name: /BIN\.ITEM_SEGMENT_LABEL/ });
    const whole = screen.getByRole('group', { name: /BIN\.ITEM_ASSET_LABEL/ });
    const pages = screen.getByRole('group', { name: /BIN\.ITEM_PAGES_LABEL/ });
    // Select in reverse order; the drag still follows bin order. The page segment is
    // selected too but cannot become a clip, so it is left out.
    fireEvent.click(segment);
    fireEvent.click(pages);
    fireEvent.click(whole);

    const data: Record<string, string> = {};
    fireEvent.dragStart(segment, {
      dataTransfer: { setData: (k: string, v: string) => (data[k] = v), effectAllowed: '' },
    });
    const payload = JSON.parse(data['application/test']!) as { items: Array<{ ref: unknown }> };
    expect(payload.items.map((i) => i.ref)).toEqual([assetItem.ref, segmentItem.ref]);
  });

  it('selects a single row from the keyboard through a per-row checkbox', () => {
    render(<AssetBinPanel />);
    const boxes = screen.getAllByRole('checkbox', { name: /SELECTION\.SELECT_ITEM/ });
    expect(boxes).toHaveLength(3);
    const segmentBox = boxes[1]!;
    expect(segmentBox).toHaveAttribute('aria-checked', 'false');
    segmentBox.focus();
    expect(segmentBox).toHaveFocus();
    // A native <button> activates on Enter/Space; jsdom models that as a click.
    fireEvent.click(segmentBox);
    expect(segmentBox).toHaveAttribute('aria-checked', 'true');
    expect(boxes[0]).toHaveAttribute('aria-checked', 'false');
    expect(screen.getByText('LABELS.SELECTED_COUNT {"count":1}')).toBeInTheDocument();
    fireEvent.click(segmentBox);
    expect(segmentBox).toHaveAttribute('aria-checked', 'false');
  });

  it('plays a segment from the bin: its asset opens at the segment', () => {
    navigate.mockClear();
    render(<AssetBinPanel />);
    const segment = screen.getByRole('group', { name: /BIN\.ITEM_SEGMENT_LABEL/ });
    fireEvent.click(within(segment).getByTestId('bin-item-open'));
    expect(navigate).toHaveBeenCalledWith({
      to: '/assets/$assetId',
      params: { assetId: 'asset-1' },
      search: { seg: 't:80.04-105.12', lane: 'audio.speaker-turns' },
    });
  });
});

describe('AssetBinPanel download', () => {
  it('downloads whole assets, a video time range and a document page range', () => {
    render(<AssetBinPanel />);
    // The Button mock renders a plain <button> (no test id), so find it by its label.
    fireEvent.click(screen.getByText(/DOWNLOADS\.DOWNLOAD_COUNT/));
    // The whole asset and its time-range segment are two files, and the PDF's pages a
    // third: every item in this bin has a file to cut out, so nothing is left out.
    expect(downloadMock).toHaveBeenCalledWith(
      [
        { assetId: 'asset-1' },
        { assetId: 'asset-1', extent: segmentItem.ref.extent },
        { assetId: 'asset-2', extent: drawnItem.ref.extent },
      ],
      { includeMetadata: false, quality: 'viewing' }
    );
    expect(screen.queryByTestId('bin-download-skipped')).toBeNull();
    expect(screen.getByText(/DOWNLOADS\.DOWNLOAD_COUNT/).textContent).toContain('"count":3');
  });
});
