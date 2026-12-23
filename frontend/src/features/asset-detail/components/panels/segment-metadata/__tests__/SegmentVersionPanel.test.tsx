/**
 * SegmentVersionPanel — Component Tests (segment plane).
 *
 * The pending list (promote one or several, reject), the applied history (revert,
 * ranged restore), ID-level diff counts, the 403 diff read-only state, conflict
 * ranges in the message, and grant gating.
 */
import { describe, it, expect, vi, afterEach, beforeEach } from 'vitest';
import { render, screen, cleanup } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

// The prompt-name lookup (GenerationSource) is a query; these tests have no client.
vi.mock('@/features/prompts/api', () => ({ usePrompt: () => ({ data: undefined }) }));
vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, vars?: Record<string, unknown>) =>
      vars ? `${key} ${Object.values(vars).join(' ')}` : key,
  }),
}));

vi.mock('@/hooks/useResizable', () => ({
  useResizable: () => ({ width: 380, isResizing: false, resizeHandleProps: {} }),
}));
vi.mock('@/hooks/useKeyboard', () => ({ useKeyboard: () => {} }));

// Data-plane mocks — swapped per test.
type Paged = {
  data: unknown;
  isLoading: boolean;
  isError?: boolean;
  error?: unknown;
  hasNextPage?: boolean;
  isFetchingNextPage?: boolean;
  fetchNextPage?: () => void;
};
let versionsResult: Paged;
let pendingResult: Paged;
let diffResult: { data: unknown; isLoading: boolean; isError: boolean; error: unknown };
let compareResult: { data: unknown; isLoading: boolean; isError: boolean };
const compareCalls: Array<{ a: unknown; b: unknown }> = [];
const promoteMutate = vi.fn();
const rejectMutate = vi.fn();
const revertMutate = vi.fn();
const restoreMutate = vi.fn();
// The lane's displayed rows, for the segment sources on the version it shows.
let displayedRows: Array<Record<string, unknown>> = [];
const displayedAliasCalls: Array<string | null> = [];
vi.mock('../../../../api/segments', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../../../api/segments')>();
  const paged = (r: Paged) => ({
    isError: false,
    error: null,
    hasNextPage: false,
    isFetchingNextPage: false,
    fetchNextPage: () => {},
    ...r,
  });
  return {
    conflictRanges: actual.conflictRanges,
    useNamespaceSegments: (_assetId: string, _namespace: string, alias: string | null) => {
      displayedAliasCalls.push(alias);
      return { data: alias ? { pages: [{ items: displayedRows }] } : undefined };
    },
    segmentsFromPages: (data: { pages: Array<{ items: unknown[] }> } | undefined) =>
      data?.pages.flatMap((page) => page.items) ?? [],
    useSegmentVersions: () => paged(versionsResult),
    useSegmentPendingVersions: () => paged(pendingResult),
    useSegmentDiff: () => diffResult,
    useLaneCompare: (_assetId: string, a: unknown, b: unknown) => {
      compareCalls.push({ a, b });
      return compareResult;
    },
    usePromoteSegmentVersions: () => ({ mutate: promoteMutate, isPending: false }),
    useRejectSegmentVersion: () => ({ mutate: rejectMutate, isPending: false }),
    useRevertSegmentVersion: () => ({ mutate: revertMutate, isPending: false }),
    useRestoreSegmentRange: () => ({ mutate: restoreMutate, isPending: false }),
  };
});

// Friendly attribution resolver. `writerName` set → the run resolves to a
// pipeline and links to the canvas; unset → the id-tail fallback.
let writerName: string | undefined;
vi.mock('../../../../api/writer-label', () => ({
  useWorkflowWriter: (source: { executionId?: string | null } | null) => ({
    pipelineName: source?.executionId ? writerName : undefined,
    link:
      source?.executionId && writerName
        ? { pipelineId: 'pipe-1', executionId: source.executionId, step: 'story_lane' }
        : undefined,
    stepName: writerName ? 'story_lane' : undefined,
  }),
}));

vi.mock('@/shared/hooks/useUserLabels', () => ({
  useUserLabels: () => ({ resolveUser: (id: string | null | undefined) => id ?? '—' }),
}));

vi.mock('@tanstack/react-router', () => ({
  Link: ({
    to,
    params,
    search,
    children,
    ...props
  }: {
    to: string;
    params?: Record<string, string>;
    search?: Record<string, unknown>;
    children: React.ReactNode;
  }) => {
    const path = Object.entries(params ?? {}).reduce((acc, [k, v]) => acc.replace(`$${k}`, v), to);
    const qs = new URLSearchParams(
      Object.entries(search ?? {})
        .filter(([, v]) => v !== undefined && v !== false)
        .map(([k, v]) => [k, String(v)])
    ).toString();
    return (
      <a href={qs ? `${path}?${qs}` : path} {...props}>
        {children}
      </a>
    );
  },
}));

vi.mock('@/features/prompts/components/PromptProvenancePanel', () => ({
  PromptProvenancePanel: ({ promptRef }: { promptRef?: string }) => (
    <div data-testid="prompt-provenance-panel">{promptRef}</div>
  ),
}));

let canPromote = true;
let canRollback = true;
vi.mock('@/shared/api/capabilities', () => ({
  useEffectiveEditability: () => ({
    canPromoteNamespace: () => canPromote,
    canRollbackNamespace: () => canRollback,
  }),
}));

const { toastSuccess, toastError } = vi.hoisted(() => ({
  toastSuccess: vi.fn(),
  toastError: vi.fn(),
}));
vi.mock('@/shared/components/ui/primitives', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/shared/components/ui/primitives')>();
  return { ...actual, toast: { success: toastSuccess, error: toastError } };
});

import { ApiError } from '@/shared/api';
import { SegmentVersionPanel } from '../SegmentVersionPanel';

const pagination = { nextCursor: null, hasMore: false, pageSize: 50 };

/**
 * A gated lane: v3 is held for review (the pending list), v2 is the production
 * version (a ranged edit), v1 was the first whole-lane write.
 */
const history = {
  namespace: 'audio.transcript',
  production: 2,
  latest: 3,
  pendingCount: 1,
  candidate: 3,
  candidates: [3],
  pagination,
  items: [
    {
      version: 3,
      state: 'candidate',
      outcome: 'pending',
      kind: 'edit',
      range: { fromMs: 60_000, toMs: 120_000 },
      segmentCount: 42,
      createdBy: null,
      createdByType: 'workflow' as const,
      createdByRunId: 'run-abcdef123456',
      createdAt: '2026-07-12T00:00:00Z',
    },
    {
      version: 2,
      state: 'production',
      outcome: 'production',
      kind: 'edit',
      range: { fromMs: 10_000, toMs: 70_000 },
      segmentCount: 40,
      createdBy: 'alice',
      createdByType: 'user' as const,
      committedAt: '2026-07-11T00:00:00Z',
    },
    {
      version: 1,
      state: 'production',
      outcome: 'production',
      kind: 'replace',
      range: null,
      segmentCount: 12,
      createdBy: 'bob',
      createdByType: 'user' as const,
      committedAt: '2026-07-10T00:00:00Z',
    },
  ],
};

const pending = {
  namespace: 'audio.transcript',
  pagination,
  items: [{ ...history.items[0], heldAt: '2026-07-12T00:00:01Z' }],
};

const forbidden = (message: string) =>
  new ApiError({
    status: 403,
    error: { code: 'FORBIDDEN', message, correlationId: 'c', timestamp: 't' },
  });

const renderPanel = (namespace: string | null = 'audio.transcript') =>
  render(
    <SegmentVersionPanel
      assetId="ast-1"
      namespace={namespace}
      laneName="Transcript"
      onClose={vi.fn()}
    />
  );

beforeEach(() => {
  versionsResult = { data: history, isLoading: false };
  pendingResult = { data: pending, isLoading: false };
  diffResult = { data: undefined, isLoading: false, isError: false, error: null };
  compareResult = { data: undefined, isLoading: true, isError: false };
  compareCalls.length = 0;
  canPromote = true;
  canRollback = true;
  vi.clearAllMocks();
});
afterEach(cleanup);

describe('SegmentVersionPanel', () => {
  it('lists the pending version apart from the applied history, newest-first', () => {
    renderPanel();

    // The pending section owns the held version; the history shows what was applied.
    expect(screen.getByTestId('segment-pending-row-3')).toHaveTextContent('HISTORY_PENDING_CHIP');
    const rows = screen
      .getAllByTestId(/segment-version-row-/)
      .map((el) => el.getAttribute('data-testid'));
    expect(rows).toEqual(['segment-version-row-2', 'segment-version-row-1']);
    expect(screen.getByTestId('segment-version-row-2')).toHaveTextContent(
      'HISTORY_PRODUCTION_CHIP'
    );
    // A ranged version names its range; a whole-lane write has none.
    expect(screen.getByTestId('segment-version-range-2')).toHaveTextContent('00:10–01:10');
    expect(screen.queryByTestId('segment-version-range-1')).toBeNull();
  });

  it('renders the run for machine writes and the user otherwise', () => {
    renderPanel();
    // Pipeline-written version whose run cannot be named → the id tail, not an
    // empty author (and not a link to nowhere).
    expect(screen.getByTestId('segment-pending-row-3')).toHaveTextContent('ef123456');
    expect(screen.getByTestId('segment-version-row-2')).toHaveTextContent('alice');
  });

  it('links a pipeline-written version to its run and names its prompt', async () => {
    writerName = 'TwelveLabs-News-Segment-Metadata';
    pendingResult = {
      data: {
        ...pending,
        items: [
          {
            ...pending.items[0],
            executionId: 'exec-1',
            modelId: 'pegasus1.5',
            provenance: {
              origin: 'pipeline',
              actor: { kind: 'pipeline', id: 'pipe-1' },
              derivedFrom: [],
              writtenAt: 't',
              contributions: [
                {
                  role: 'summary',
                  invocationId: 'inv-news-segment-metadata-4',
                  assurance: 'asserted',
                  model: {
                    kind: 'model',
                    id: 'mdl',
                    coordinate: 'bedrock/anthropic.claude-sonnet-4-5',
                    nameAtWrite: '',
                  },
                  prompt: {
                    kind: 'prompt',
                    id: '01M3NEWSSEGMEN',
                    version: 4,
                    coordinate: 'news-segment-metadata',
                    nameAtWrite: '',
                  },
                },
              ],
            },
          },
        ],
      },
      isLoading: false,
    };
    renderPanel();
    const link = screen.getByTestId('segment-version-run-3');
    expect(link).toHaveTextContent('TwelveLabs-News-Segment-Metadata');
    expect(link).toHaveAttribute(
      'href',
      '/workflows/canvas/pipe-1?executionId=exec-1&step=story_lane'
    );
    expect(screen.getByTestId('segment-pending-row-3')).toHaveTextContent('pegasus1.5');
    const prompt = screen.getByTestId('segment-version-generation-3-pill');
    expect(prompt).toHaveTextContent('news-segment-metadata v4');
    await userEvent.click(prompt);
    // The panel opens on the prompt's stable id, not its (renamable) slug.
    expect(screen.getByTestId('prompt-provenance-panel')).toHaveTextContent('01M3NEWSSEGMEN');
    writerName = undefined;
  });

  it('offers promote and reject on a pending version, revert and restore on applied ones', () => {
    renderPanel();

    expect(screen.getByTestId('segment-promote-3')).toBeInTheDocument();
    expect(screen.getByTestId('segment-reject-3')).toBeInTheDocument();
    // Every applied version can be reverted (undo its change); restore reads true for
    // every applied version but the one production is already at.
    expect(screen.getByTestId('segment-revert-2')).toBeInTheDocument();
    expect(screen.queryByTestId('segment-restore-2')).toBeNull();
    expect(screen.getByTestId('segment-revert-1')).toBeInTheDocument();
    expect(screen.getByTestId('segment-restore-1')).toBeInTheDocument();
  });

  it('marks a write that stopped before it finished as failed and offers no revert or restore', () => {
    versionsResult = {
      data: {
        ...history,
        items: [
          {
            ...history.items[1],
            version: 4,
            outcome: 'failed',
            state: 'failed',
            failedReason: 'the write stopped before it finished and was not recovered in time',
          },
          ...history.items.slice(1),
        ],
      },
      isLoading: false,
    };
    renderPanel();
    const chip = screen.getByTestId('segment-version-failed-4');
    expect(chip).toHaveAttribute('title', expect.stringContaining('stopped before it finished'));
    expect(screen.queryByTestId('segment-revert-4')).toBeNull();
    expect(screen.queryByTestId('segment-restore-4')).toBeNull();
  });

  it('promotes a pending version through the promote mutation', async () => {
    renderPanel();
    await userEvent.click(screen.getByTestId('segment-promote-3'));

    expect(promoteMutate).toHaveBeenCalledWith(
      { namespace: 'audio.transcript', versions: [3] },
      expect.anything()
    );
  });

  it('promotes several checked pending versions in one call', async () => {
    pendingResult = {
      data: {
        ...pending,
        items: [
          pending.items[0],
          { ...pending.items[0], version: 4, segmentCount: 7 },
          { ...pending.items[0], version: 5, segmentCount: 9 },
        ],
      },
      isLoading: false,
    };
    renderPanel();
    expect(screen.queryByTestId('segment-promote-selected')).toBeNull();
    await userEvent.click(screen.getByTestId('segment-pending-check-5'));
    await userEvent.click(screen.getByTestId('segment-pending-check-3'));
    await userEvent.click(screen.getByTestId('segment-promote-selected'));

    expect(promoteMutate).toHaveBeenCalledWith(
      { namespace: 'audio.transcript', versions: [3, 5] },
      expect.anything()
    );
  });

  it('rejects a pending version through the reject mutation', async () => {
    rejectMutate.mockImplementation((_vars, opts) => opts.onSuccess({ production: 2 }));
    renderPanel();
    await userEvent.click(screen.getByTestId('segment-reject-3'));

    expect(rejectMutate).toHaveBeenCalledWith(
      { namespace: 'audio.transcript', version: 3 },
      expect.anything()
    );
    expect(toastSuccess).toHaveBeenCalledWith(
      expect.stringContaining('DETAIL.SHELL.SEGMENTS.REJECTED_TOAST')
    );
  });

  it('reverts an applied version through the revert mutation', async () => {
    renderPanel();
    await userEvent.click(screen.getByTestId('segment-revert-2'));

    expect(revertMutate).toHaveBeenCalledWith(
      { namespace: 'audio.transcript', version: 2 },
      expect.anything()
    );
  });

  it('restores a whole-lane version without a range and a ranged version with its own', async () => {
    versionsResult = {
      data: {
        ...history,
        production: 3,
        items: [
          { ...history.items[0], outcome: 'production', state: 'production' },
          ...history.items.slice(1),
        ],
      },
      isLoading: false,
    };
    pendingResult = { data: { ...pending, items: [] }, isLoading: false };
    renderPanel();
    await userEvent.click(screen.getByTestId('segment-restore-1'));
    expect(restoreMutate).toHaveBeenCalledWith(
      { namespace: 'audio.transcript', toVersion: 1 },
      expect.anything()
    );
    await userEvent.click(screen.getByTestId('segment-restore-2'));
    expect(restoreMutate).toHaveBeenCalledWith(
      { namespace: 'audio.transcript', toVersion: 2, fromMs: 10_000, toMs: 70_000 },
      expect.anything()
    );
  });

  it('hides every action and explains why when the caller has no grants', () => {
    canPromote = false;
    canRollback = false;
    renderPanel();

    expect(screen.queryByTestId('segment-promote-3')).toBeNull();
    expect(screen.queryByTestId('segment-reject-3')).toBeNull();
    expect(screen.queryByTestId('segment-revert-2')).toBeNull();
    expect(screen.queryByTestId('segment-restore-1')).toBeNull();
    expect(screen.getByTestId('segment-repoint-grantless-3')).toBeInTheDocument();
    expect(screen.getByTestId('segment-repoint-grantless-1')).toBeInTheDocument();
  });

  it('shows only revert and restore when the caller holds rollback alone', () => {
    canPromote = false;
    renderPanel();

    expect(screen.queryByTestId('segment-promote-3')).toBeNull();
    expect(screen.getByTestId('segment-repoint-grantless-3')).toBeInTheDocument();
    expect(screen.getByTestId('segment-revert-2')).toBeInTheDocument();
    // A rollback grant is a grant on the history rows — no read-only marker there.
    expect(screen.queryByTestId('segment-repoint-grantless-2')).toBeNull();
  });

  it('surfaces a four-eyes 403 message verbatim', async () => {
    promoteMutate.mockImplementation((_vars, opts) => {
      opts.onError(forbidden('Promotion requires a distinct promoter'));
    });
    renderPanel();
    await userEvent.click(screen.getByTestId('segment-promote-3'));

    expect(toastError).toHaveBeenCalledWith('Promotion requires a distinct promoter');
  });

  it('names the ranges a chunk conflict reports', async () => {
    revertMutate.mockImplementation((_vars, opts) => {
      opts.onError(
        new ApiError({
          status: 409,
          error: {
            code: 'SEGMENT_CHUNK_CONFLICT',
            message: 'rows changed',
            correlationId: 'c',
            timestamp: 't',
            details: {
              namespace: 'audio.transcript',
              ranges: [
                { fromMs: 60_000, toMs: 120_000 },
                { fromMs: 180_000, toMs: 240_000 },
              ],
            },
          },
        })
      );
    });
    renderPanel();
    await userEvent.click(screen.getByTestId('segment-revert-2'));

    expect(toastError).toHaveBeenCalledWith(
      'DETAIL.SHELL.SEGMENTS.CONFLICT_RANGES 01:00–02:00, 03:00–04:00'
    );
  });

  it('reports what a promote applied and which versions conflicted', async () => {
    promoteMutate.mockImplementation((_vars, opts) =>
      opts.onSuccess({
        production: 4,
        applied: [{ pendingVersion: 3, version: 4, changed: true, ranges: [] }],
        conflicts: [{ pendingVersion: 5, ranges: [{ fromMs: 0, toMs: 60_000 }] }],
      })
    );
    renderPanel();
    await userEvent.click(screen.getByTestId('segment-promote-3'));

    expect(toastSuccess).toHaveBeenCalledWith(
      expect.stringContaining('DETAIL.SHELL.SEGMENTS.PROMOTED_TOAST')
    );
    expect(toastError).toHaveBeenCalledWith('DETAIL.SHELL.SEGMENTS.PROMOTE_CONFLICT 5 00:00–01:00');
  });

  it('offers to load earlier versions while the history has another page', async () => {
    const fetchNextPage = vi.fn();
    versionsResult = { data: history, isLoading: false, hasNextPage: true, fetchNextPage };
    renderPanel();
    await userEvent.click(screen.getByTestId('segment-history-more'));
    expect(fetchNextPage).toHaveBeenCalled();
  });

  it('renders ID-level diff counts once two versions are selected', async () => {
    diffResult = {
      data: {
        namespace: 'audio.transcript',
        from: 2,
        to: 3,
        added: ['s5', 's6'],
        removed: ['s1'],
        changed: [],
      },
      isLoading: false,
      isError: false,
      error: null,
    };
    renderPanel();

    expect(screen.queryByTestId('segment-diff-view')).toBeNull();
    await userEvent.click(screen.getByLabelText(/HISTORY_SELECT_VERSION 2/));
    await userEvent.click(screen.getByLabelText(/HISTORY_SELECT_VERSION 1/));

    expect(screen.getByTestId('segment-diff-view')).toBeInTheDocument();
    expect(screen.getByTestId('segment-diff-added')).toHaveTextContent('2');
    expect(screen.getByTestId('segment-diff-removed')).toHaveTextContent('1');
    // An empty bucket is omitted rather than rendered as a zero.
    expect(screen.queryByTestId('segment-diff-changed')).toBeNull();
  });

  it('explains a 403 on the diff instead of showing an error', async () => {
    diffResult = {
      data: undefined,
      isLoading: false,
      isError: true,
      error: forbidden('nope'),
    };
    renderPanel();
    await userEvent.click(screen.getByLabelText(/HISTORY_SELECT_VERSION 2/));
    await userEvent.click(screen.getByLabelText(/HISTORY_SELECT_VERSION 1/));

    expect(screen.getByTestId('segment-diff-forbidden')).toBeInTheDocument();
    expect(screen.queryByTestId('segment-diff-error')).toBeNull();
  });

  it('keeps at most two versions selected', async () => {
    versionsResult = {
      data: {
        ...history,
        items: [
          { ...history.items[1], version: 5, range: { fromMs: 0, toMs: 1000 } },
          ...history.items.slice(1),
        ],
      },
      isLoading: false,
    };
    renderPanel();
    await userEvent.click(screen.getByLabelText(/HISTORY_SELECT_VERSION 5/));
    await userEvent.click(screen.getByLabelText(/HISTORY_SELECT_VERSION 2/));
    await userEvent.click(screen.getByLabelText(/HISTORY_SELECT_VERSION 1/));

    // The oldest selection drops out; v2+v1 remain pressed.
    expect(screen.getByLabelText(/HISTORY_SELECT_VERSION 5/)).toHaveAttribute(
      'aria-pressed',
      'false'
    );
    expect(screen.getByLabelText(/HISTORY_SELECT_VERSION 1/)).toHaveAttribute(
      'aria-pressed',
      'true'
    );
  });

  it('renders an empty state for a lane with no committed versions', () => {
    versionsResult = { data: { ...history, production: null, items: [] }, isLoading: false };
    pendingResult = { data: { ...pending, items: [] }, isLoading: false };
    renderPanel();
    expect(screen.getByTestId('segment-history-empty')).toHaveTextContent('HISTORY_EMPTY');
  });

  it('names the production version of a lane written only by window appends', () => {
    // A live lane: production moves with every window, nothing edited yet.
    versionsResult = { data: { ...history, production: 4, items: [] }, isLoading: false };
    pendingResult = { data: { ...pending, items: [] }, isLoading: false };
    renderPanel();
    expect(screen.getByTestId('segment-history-empty')).toHaveTextContent('HISTORY_NO_EDITS 4');
  });

  it('names producers and lets every held version be promoted', () => {
    versionsResult = {
      data: {
        namespace: 'editorial.interviews',
        production: 1,
        candidate: 3,
        candidates: [2, 3],
        pagination,
        items: [
          {
            version: 1,
            state: 'production',
            outcome: 'production',
            segmentCount: 4,
            createdBy: 'alice',
            createdByType: 'user',
          },
        ],
      },
      isLoading: false,
    };
    pendingResult = {
      data: {
        namespace: 'editorial.interviews',
        pagination,
        items: [
          {
            version: 3,
            state: 'candidate',
            outcome: 'pending',
            segmentCount: 5,
            createdBy: null,
            createdByType: 'workflow',
            producerLabel: 'Transcript + Claude',
            promptVersion: 2,
          },
          {
            version: 2,
            state: 'candidate',
            outcome: 'pending',
            segmentCount: 6,
            createdBy: null,
            createdByType: 'workflow',
            producerLabel: 'Pegasus persona',
            promptVersion: 3,
          },
        ],
      },
      isLoading: false,
    };
    render(
      <SegmentVersionPanel
        assetId="ast-1"
        namespace="editorial.interviews"
        laneName="Interviews"
        onClose={vi.fn()}
      />
    );
    expect(screen.getByText('Pegasus persona')).toBeInTheDocument();
    expect(screen.getByText('Transcript + Claude')).toBeInTheDocument();
    expect(screen.getAllByText('DETAIL.SHELL.SEGMENTS.HISTORY_PENDING_CHIP')).toHaveLength(2);
    // Both proposals are alternatives, so both are promotable, not just the newer one.
    expect(screen.getByTestId('segment-promote-2')).toBeInTheDocument();
    expect(screen.getByTestId('segment-promote-3')).toBeInTheDocument();
  });

  describe('provenance & lineage', () => {
    const stamped = {
      ...history,
      items: history.items.map((v) =>
        v.version === 3
          ? {
              ...v,
              executionId: 'exec-3',
              modelId: 'bedrock/anthropic.claude-sonnet-4-5',
              provenance: {
                origin: 'pipeline' as const,
                actor: { kind: 'pipeline', id: 'pipe-1' },
                contributions: [],
                derivedFrom: [{ kind: 'representation', id: 'rep-audio', version: 1 }],
                writtenAt: '2026-07-12T00:00:00Z',
              },
            }
          : v
      ),
    };
    const openLane = (props: {
      focusVersion?: number | null;
      displayedAlias?: 'production' | 'candidate' | null;
    }) =>
      render(
        <SegmentVersionPanel
          assetId="ast-1"
          namespace="audio.transcript"
          laneName="Transcript"
          onClose={vi.fn()}
          {...props}
        />
      );

    it("puts a version's stamp and lineage behind its own disclosure, opened on the focus", () => {
      versionsResult = { data: stamped, isLoading: false };
      // v3 is pending, so the lane's candidate is it and its row is in the pending list.
      pendingResult = {
        data: { ...pending, items: [{ ...stamped.items[0], heldAt: '2026-07-12T00:00:01Z' }] },
        isLoading: false,
      };
      openLane({ focusVersion: 3, displayedAlias: 'candidate' });
      const disclosure = screen.getByTestId('segment-version-provenance-3');
      expect(disclosure).toHaveAttribute('open');
      expect(screen.getByTestId('segment-version-provenance-3-details')).toHaveTextContent(
        'bedrock/anthropic.claude-sonnet-4-5'
      );
      expect(screen.getByTestId('segment-version-provenance-3-lineage')).toHaveTextContent(
        'rep-audio'
      );
    });

    it('shows the lane rows’ sources on the version the lane was showing, and only there', () => {
      displayedRows = [
        {
          id: 'seg-1',
          startMs: 0,
          endMs: 1000,
          payload: {},
          createdBy: 'alice',
          createdByType: 'user',
        },
      ];
      openLane({ focusVersion: 2, displayedAlias: 'production' });
      // Production is v2 here, and it opens on the focus.
      const production = screen.getByTestId('segment-version-provenance-2');
      expect(production).toHaveAttribute('open');
      expect(production).toHaveTextContent('DETAIL.SHELL.METADATA.PROVENANCE_ROW_SOURCES');
      expect(screen.getByTestId('segment-provenance-source-seg-1')).toBeInTheDocument();
      // v1 has no stamp and is not on screen, so it has nothing to disclose.
      expect(screen.queryByTestId('segment-version-provenance-1')).toBeNull();
      expect(displayedAliasCalls).toContain('production');
      displayedRows = [];
    });

    it('reads no lane rows when the panel was not opened from a lane', () => {
      displayedAliasCalls.length = 0;
      openLane({});
      expect(displayedAliasCalls.every((alias) => alias === null)).toBe(true);
      expect(screen.queryByTestId('lane-segment-sources')).toBeNull();
    });
  });

  it('compares this lane with another lane by time', async () => {
    render(
      <SegmentVersionPanel
        assetId="ast-1"
        namespace="audio.transcript"
        laneName="Transcript"
        otherLanes={[{ namespace: 'editorial.stories.pegasus', label: 'Story (Pegasus)' }]}
        onClose={vi.fn()}
      />
    );
    await userEvent.selectOptions(
      screen.getByTestId('lane-compare-select'),
      'editorial.stories.pegasus'
    );
    expect(compareCalls[compareCalls.length - 1]).toEqual({
      a: { namespace: 'audio.transcript', version: null },
      b: { namespace: 'editorial.stories.pegasus' },
    });
  });
});
