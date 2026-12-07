/**
 * Kind-gated behaviour of the bin when it holds entities beside assets: entity rows
 * render a type line and are never draggable, the collection quick-add only ever sees
 * assets and segments, and launch sends the compatible subset with an explicit
 * exclusion note.
 */
import type { ReactNode } from 'react';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const mutate = vi.fn();
const navigate = vi.hoisted(() => vi.fn());
vi.mock('@tanstack/react-router', () => ({ useNavigate: () => navigate }));
const m = vi.hoisted(() => ({
  bulkAdd: vi.fn(async () => ({
    added: { count: 1, items: [] },
    skipped: { count: 0, items: [] },
    failed: { count: 0, items: [] },
  })),
}));
const view = vi.hoisted(() => ({
  current: 'bin' as 'bin' | 'activity',
  focus: null as string | null,
}));
const actions = {
  setView: vi.fn(),
  closeBin: vi.fn(),
  removeItem: vi.fn(),
  clearBin: vi.fn(),
  setProfileId: vi.fn(),
  setActiveRunGroup: vi.fn(),
  clearActiveRunGroup: vi.fn(),
  showActivity: vi.fn(),
  setPanelWidth: vi.fn(),
};

const assetItem = {
  ref: { kind: 'asset', assetId: 'shared-id' },
  refKey: 'ASSET#shared-id',
  display: { name: 'Clip', type: 'video', size: '1 MB' },
  addedAt: 1,
};
const entityItem = {
  ref: { kind: 'entity', entityId: 'shared-id' },
  refKey: 'ENTITY#shared-id',
  display: { name: 'Jane Example', type: 'other', entityType: 'person' },
  addedAt: 2,
};
const pipeline = {
  pipelineId: 'p-1',
  name: 'Portrait',
  environmentId: 'dev',
  environments: ['dev'],
  pipelineVersionId: 'v-1',
  accepts: [],
  subjectKinds: ['entity'],
  compatibleSubjectKeys: ['ENTITY#shared-id'],
  totalSubjects: 2,
  triggerForm: [],
};

vi.mock('@/features/auth', () => ({ useAuthUser: () => ({ id: 'u', tenantId: 't' }) }));
vi.mock('../store', () => ({
  useAssetBinView: () => view.current,
  useActivityFocusId: () => view.focus,
  useAssetBinIsOpen: () => true,
  useAssetBinItems: () => [assetItem, entityItem],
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
    data: { environments: ['dev'], pipelines: [pipeline] },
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
  SlidePanel: ({
    children,
    footer,
    headerContent,
  }: {
    children: ReactNode;
    footer: ReactNode;
    headerContent?: ReactNode;
  }) => (
    <div>
      {headerContent}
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
vi.mock('@/features/downloads', () => ({
  DownloadsActivity: ({ focusJobId }: { focusJobId?: string | null }) => (
    <div data-testid="activity-stub">{focusJobId ?? ''}</div>
  ),
  useActiveDownloadCount: () => 2,
  useDownloads: () => ({ download: vi.fn(), canDownload: true, isStarting: false }),
}));
vi.mock('@/shared/components/ui/primitives', () => ({
  ToggleButton: ({
    children,
    onChange,
    isSelected,
    ...rest
  }: {
    children: ReactNode;
    onChange?: () => void;
    isSelected?: boolean;
  }) => (
    <button type="button" aria-pressed={isSelected} onClick={onChange} {...rest}>
      {children}
    </button>
  ),
  Checkbox: ({ children }: { children: ReactNode }) => <label>{children}</label>,
  Spinner: () => null,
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
const tiering = vi.hoisted(() => ({ canTier: false }));
vi.mock('@/authorization', () => ({
  useStorageTieringPermissions: () => ({ canTier: tiering.canTier, canRetrieve: false }),
}));
vi.mock('@/features/asset-detail/components/panels/files/BulkStorageTierDialog', () => ({
  BulkStorageTierDialog: ({ assetIds }: { assetIds: string[] }) => (
    <div data-testid="bulk-tier-dialog-stub">{assetIds.join(',')}</div>
  ),
}));

import { AssetBinPanel } from './AssetBinPanel';

const rowFor = (kind: 'asset' | 'entity') =>
  document.querySelector<HTMLElement>(`[data-subject-kind="${kind}"]`);

describe('AssetBinPanel mixed assets and entities', () => {
  beforeEach(() => {
    tiering.canTier = false;
    view.current = 'bin';
    mutate.mockReset();
    m.bulkAdd.mockClear();
    actions.removeItem.mockReset();
  });

  it('renders an entity row with its type line and never makes it draggable', () => {
    render(<AssetBinPanel />);
    const entityRow = rowFor('entity')!;
    expect(within(entityRow).getByText('Jane Example')).toBeTruthy();
    expect(within(entityRow).getByText('BIN.ENTITY_ROW_TYPE {"type":"person"}')).toBeTruthy();
    expect(entityRow.getAttribute('draggable')).toBe('false');
    // The video asset keeps its editor-timeline drag.
    expect(rowFor('asset')?.getAttribute('draggable')).toBe('true');
  });

  it('removes by canonical key, so an entity never removes a same-id asset', () => {
    render(<AssetBinPanel />);
    fireEvent.click(
      within(rowFor('entity')!).getByRole('button', { name: /BIN\.REMOVE_FROM_BIN/ })
    );
    expect(actions.removeItem).toHaveBeenCalledWith('ENTITY#shared-id');
  });

  it('hands only assets and segments to the collection quick-add', async () => {
    render(<AssetBinPanel />);
    fireEvent.click(screen.getByRole('button', { name: 'CARD_ACTIONS.ADD_TO_COLLECTION' }));
    fireEvent.click(screen.getByRole('option', { name: /Reel/ }));
    fireEvent.click(screen.getByRole('button', { name: /CARD_ACTIONS\.ADD_TO_COLLECTION$/ }));
    await waitFor(() => expect(m.bulkAdd).toHaveBeenCalledTimes(1));
    expect(m.bulkAdd).toHaveBeenCalledWith({
      collectionId: 'col-1',
      items: [{ ref: { kind: 'asset', assetId: 'shared-id' } }],
    });
  });

  it('disables the collection action when the targeted selection holds only entities', () => {
    render(<AssetBinPanel />);
    fireEvent.click(within(rowFor('entity')!).getByRole('checkbox'));
    const collect = screen.getByRole('button', { name: 'CARD_ACTIONS.ADD_TO_COLLECTION' });
    expect(collect).toHaveProperty('disabled', true);
    expect(screen.getByText('BIN.RUN_PIPELINE_COUNT {"count":1}')).toBeTruthy();
  });

  it('launches only the compatible subset and states the exclusion first', () => {
    render(<AssetBinPanel />);
    fireEvent.click(screen.getByRole('button', { name: 'BIN.RUN_PIPELINE_COUNT {"count":2}' }));
    fireEvent.click(screen.getByText('pick-first-pipeline'));
    expect(screen.getByText('BIN.RUNS_ON {"compatible":1,"total":2}')).toBeTruthy();
    const note = screen.getByRole('note');
    expect(note.textContent).toBe('BIN.EXCLUDED_NOTE {"count":1}');
    const launch = screen.getByText('submit-form');
    // The exclusion note precedes the launch control in document order.
    expect(note.compareDocumentPosition(launch) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    fireEvent.click(launch);
    expect(mutate).toHaveBeenCalledTimes(1);
    expect(mutate.mock.calls[0]?.[0]).toEqual({
      pipelineId: 'p-1',
      environmentId: 'dev',
      subjects: [{ kind: 'entity', entityId: 'shared-id', entityType: 'person' }],
      triggerFormValues: { quality: 'high' },
    });
  });

  it("shows the server's own words on a 403, and the generic message otherwise", async () => {
    const { toast } = await import('@/shared/components/ui/primitives');
    const { ApiError } = await import('@/shared/api');
    render(<AssetBinPanel />);
    fireEvent.click(screen.getByRole('button', { name: 'BIN.RUN_PIPELINE_COUNT {"count":2}' }));
    fireEvent.click(screen.getByText('pick-first-pipeline'));
    fireEvent.click(screen.getByText('submit-form'));
    const options = mutate.mock.calls[0]?.[1] as { onError: (e: unknown) => void };
    const refusal = new ApiError({
      status: 403,
      error: {
        code: 'FORBIDDEN',
        message:
          "Starting this pipeline from the Bin would also run 'Batch-Download' on your behalf.",
        correlationId: 'c',
        timestamp: 't',
      },
    });
    options.onError(refusal);
    expect(toast.error).toHaveBeenLastCalledWith(refusal.message);
    options.onError(new Error('boom'));
    expect(toast.error).toHaveBeenLastCalledWith('BIN.LAUNCH_FAILED');
  });

  it('a launch records the run group and opens Activity on it, back at the bin list', () => {
    render(<AssetBinPanel />);
    fireEvent.click(screen.getByRole('button', { name: 'BIN.RUN_PIPELINE_COUNT {"count":2}' }));
    fireEvent.click(screen.getByText('pick-first-pipeline'));
    fireEvent.click(screen.getByText('submit-form'));
    const options = mutate.mock.calls[0]?.[1] as { onSuccess: (d: unknown) => void };
    options.onSuccess({
      runGroupId: 'rg-9',
      pipelineId: 'p-1',
      pipelineName: 'Social-Reframe',
      totalSubjects: 1,
    });
    expect(actions.setActiveRunGroup).toHaveBeenCalledWith(
      expect.objectContaining({ runGroupId: 'rg-9', pipelineName: 'Social-Reframe' })
    );
    // Tracking lives in Activity now: no progress step inside the bin.
    expect(actions.showActivity).toHaveBeenCalledWith('rg-9');
    expect(screen.queryByText('BIN.RUN_GROUP.BACK_TO_BIN')).not.toBeInTheDocument();
  });

  describe('Bin | Activity switch', () => {
    beforeEach(() => {
      view.current = 'bin';
      view.focus = null;
    });

    it('shows the running-job count on the Activity side and flips the view', () => {
      render(<AssetBinPanel />);
      expect(screen.getByTestId('bin-view-activity-count')).toHaveTextContent('2');
      fireEvent.click(screen.getByTestId('bin-view-activity'));
      expect(actions.setView).toHaveBeenCalledWith('activity');
    });

    it('on Activity shows the job list (with its focus) instead of the bin and its footer', () => {
      view.current = 'activity';
      view.focus = 'job-7';
      render(<AssetBinPanel />);
      expect(screen.getByTestId('activity-stub')).toHaveTextContent('job-7');
      expect(screen.queryByText('Clip')).toBeNull();
      expect(screen.queryByTestId('bin-download')).toBeNull();
      expect(screen.getByTestId('bin-view-activity')).toHaveAttribute('aria-pressed', 'true');
    });
  });
  it('hides Move to tier without assets:tier', () => {
    render(<AssetBinPanel />);
    expect(screen.queryByText(/BIN\.MOVE_TO_TIER/)).toBeNull();
  });

  it('moves only whole assets to a tier and names what it leaves out', () => {
    tiering.canTier = true;
    render(<AssetBinPanel />);
    expect(screen.getByText('BIN.TIER_SKIPPED {"count":1}')).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'BIN.MOVE_TO_TIER {"count":1}' }));
    expect(screen.getByTestId('bulk-tier-dialog-stub').textContent).toBe('shared-id');
  });

  it('disables Move to tier when the selection holds no whole asset', () => {
    tiering.canTier = true;
    render(<AssetBinPanel />);
    fireEvent.click(within(rowFor('entity')!).getByRole('checkbox'));
    const move = screen.getByRole('button', { name: 'BIN.MOVE_TO_TIER {"count":0}' });
    expect(move).toHaveProperty('disabled', true);
  });
});
