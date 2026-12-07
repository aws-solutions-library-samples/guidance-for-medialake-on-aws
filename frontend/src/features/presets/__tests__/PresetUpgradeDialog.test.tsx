/**
 * PresetUpgradeDialog — the shell around the planner.
 *
 * The planner's own suite pins which instances are stale and what payload is written.
 * What can only be asserted here is the SHAPE of a bulk write as an interaction:
 *
 * - it plans before it writes, and the plan is what the reader confirms;
 * - a partial failure is reported per pipeline, not collapsed into one toast — "5 of 7"
 *   with no indication of which 5 leaves the reader worse off than before;
 * - it says out loud that nothing is deployed, because "upgraded" otherwise reads as
 *   "live" and a deployed pipeline keeps serving its old definition;
 * - two different "nothing to do" cases read differently.
 */

import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import type { NodeConfig, Pipeline } from '@/features/pipelines/types';
import type { NodePreset } from '@/features/workflow-canvas/api/presetTypes';

const mockT = (key: string, options?: Record<string, unknown>) =>
  key
    .replace(/^.*?:/, '')
    .replace(/\{\{(\w+)\}\}/g, (_m, name: string) => String(options?.[name] ?? ''));

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: mockT,
    i18n: { language: 'en', dir: () => 'ltr', changeLanguage: vi.fn() },
    currentLanguage: 'en',
    changeLanguage: vi.fn(),
    isRTL: false,
    ready: true,
  }),
}));

const { toastError, toastSuccess } = vi.hoisted(() => ({
  toastError: vi.fn(),
  toastSuccess: vi.fn(),
}));
vi.mock('@/shared/components/ui/primitives', async (importOriginal) => {
  const actual = await importOriginal<Record<string, unknown>>();
  return { ...actual, toast: { error: toastError, success: toastSuccess, info: vi.fn() } };
});

// `useQuery` is mocked rather than provided with a QueryClient: the detail fan-out is
// the one thing this suite must control precisely, and a real client would make the test
// about caching instead of about the plan.
const { apiGet, listQuery, detailState, updateAsync } = vi.hoisted(() => ({
  apiGet: vi.fn(),
  listQuery: vi.fn(),
  detailState: { current: {} as Record<string, unknown> },
  updateAsync: vi.fn(),
}));
vi.mock('@tanstack/react-query', () => ({
  useQuery: () => detailState.current,
}));
vi.mock('@/shared/api', async (importOriginal) => {
  const actual = await importOriginal<Record<string, unknown>>();
  return { ...actual, api: { get: apiGet } };
});
vi.mock('@/features/pipelines/api', () => ({
  usePipelines: (filters: unknown) => listQuery(filters),
  useUpdatePipeline: () => ({ mutateAsync: updateAsync, isPending: false }),
  pipelineKeys: { all: ['pipelines'] },
}));

import { PresetUpgradeDialog } from '../PresetUpgradeDialog';

function preset(over: Partial<NodePreset> = {}): NodePreset {
  return {
    presetId: 'web-proxy',
    nodeId: 'mediaconvert-submit',
    nodeVersionRange: '^2.0.0',
    targetNodeVersion: '2.2.0',
    name: 'Web proxy 720p',
    description: '',
    icon: '',
    origin: 'platform',
    ownerTenantId: null,
    tags: [],
    partial: false,
    configuration: { codec: 'H_265' },
    revision: 0,
    latestVersion: '2.0.0',
    copiedFrom: null,
    deprecated: false,
    createdBy: 'admin',
    createdAt: '2026-01-01T00:00:00Z',
    updatedAt: '2026-02-01T00:00:00Z',
    ...over,
  };
}

function node(over: Partial<NodeConfig> = {}): NodeConfig {
  return {
    nodeType: 'mediaconvert-submit',
    instanceId: 'n_1',
    alias: 'transcode',
    category: 'flow',
    executionPattern: 'lambda',
    configuration: { codec: 'H_264' },
    sourcePresetId: 'web-proxy',
    sourcePresetVersion: '1.0.0',
    sourcePresetOrigin: 'platform',
    ...over,
  };
}

function pipeline(id: string, name: string, nodes: NodeConfig[]): Pipeline {
  return {
    pipelineId: id,
    name,
    description: '',
    status: 'active',
    active: true,
    currentVersion: 1,
    configuration: { nodes, edges: [], settings: {} },
  } as unknown as Pipeline;
}

function setup({
  candidates = [pipeline('p_1', 'Ingest', [node()])],
  details,
  listState = {},
  detailsState = {},
  subject = preset(),
}: {
  candidates?: Pipeline[];
  details?: Pipeline[];
  listState?: Record<string, unknown>;
  detailsState?: Record<string, unknown>;
  subject?: NodePreset;
} = {}) {
  listQuery.mockReturnValue({
    data: candidates,
    isLoading: false,
    isError: false,
    ...listState,
  });
  detailState.current = {
    data: details ?? candidates,
    isLoading: false,
    isError: false,
    ...detailsState,
  };
  return render(<PresetUpgradeDialog isOpen onClose={vi.fn()} preset={subject} />);
}

beforeEach(() => {
  vi.clearAllMocks();
  updateAsync.mockResolvedValue({ pipelineId: 'p_1' });
});

describe('planning', () => {
  it('asks for the pipelines that use this preset, by id AND origin', () => {
    setup();
    // A bare id would conflate a tenant copy with the shared preset it came from.
    expect(listQuery.mock.calls[0][0]).toMatchObject({ usesPreset: 'web-proxy@platform' });
  });

  it('shows the plan before writing anything', () => {
    setup();

    expect(screen.getByTestId('preset-upgrade-plan')).toBeInTheDocument();
    expect(screen.getByText('Ingest')).toBeInTheDocument();
    // The row states where each instance is moving FROM and TO, so the reader can check
    // the claim rather than take it on faith.
    expect(screen.getByText(/transcode/)).toBeInTheDocument();
    expect(screen.getByText(/v1\.0\.0 → v2\.0\.0/)).toBeInTheDocument();
    expect(updateAsync).not.toHaveBeenCalled();
  });

  it('warns that nothing is deployed', () => {
    setup();
    // The single most important sentence in the dialog: PATCH bumps the pipeline
    // version, it does not touch the running state machine.
    expect(screen.getByText('PRESETS.UPGRADE.NO_DEPLOY_WARNING')).toBeInTheDocument();
  });

  it('distinguishes "no pipeline uses this" from "all already current"', () => {
    setup({ candidates: [] });
    expect(screen.getByTestId('preset-upgrade-empty')).toHaveTextContent(
      'PRESETS.UPGRADE.NO_USAGE'
    );

    setup({
      candidates: [pipeline('p_1', 'Ingest', [node({ sourcePresetVersion: '2.0.0' })])],
    });
    const empties = screen.getAllByTestId('preset-upgrade-empty');
    expect(empties[empties.length - 1]).toHaveTextContent('PRESETS.UPGRADE.ALL_CURRENT');
  });

  it('offers no confirm button when there is nothing to upgrade', () => {
    setup({ candidates: [] });
    expect(
      screen.queryByRole('button', { name: /PRESETS.UPGRADE.SUBMIT/ })
    ).not.toBeInTheDocument();
  });

  it('reports a failed read rather than an empty plan', () => {
    setup({ detailsState: { isError: true, data: undefined } });
    // An unreadable candidate set must not render as "nothing uses this preset".
    expect(screen.getByRole('alert')).toHaveTextContent('PRESETS.UPGRADE.LOAD_ERROR');
  });
});

describe('applying', () => {
  it('PATCHes one pipeline per plan entry and reports success once', async () => {
    const user = userEvent.setup();
    setup({
      candidates: [
        pipeline('p_1', 'Ingest', [node()]),
        pipeline('p_2', 'Archive', [node({ instanceId: 'n_9' })]),
      ],
    });

    await user.click(screen.getByRole('button', { name: /PRESETS.UPGRADE.SUBMIT/ }));

    await waitFor(() => expect(updateAsync).toHaveBeenCalledTimes(2));
    expect(updateAsync.mock.calls[0][0].id).toBe('p_1');
    expect(updateAsync.mock.calls[1][0].id).toBe('p_2');
    // The upgraded configuration is what the planner built — asserted in full there.
    expect(updateAsync.mock.calls[0][0].data.configuration.nodes[0].configuration).toEqual({
      codec: 'H_265',
    });
    expect(toastSuccess).toHaveBeenCalledTimes(1);
    expect(toastError).not.toHaveBeenCalled();
  });

  it('keeps going after one pipeline fails, and names the one that failed', async () => {
    const user = userEvent.setup();
    updateAsync
      .mockRejectedValueOnce(new Error('you cannot edit this pipeline'))
      .mockResolvedValueOnce({ pipelineId: 'p_2' });
    setup({
      candidates: [
        pipeline('p_1', 'Ingest', [node()]),
        pipeline('p_2', 'Archive', [node({ instanceId: 'n_9' })]),
      ],
    });

    await user.click(screen.getByRole('button', { name: /PRESETS.UPGRADE.SUBMIT/ }));

    // There is no transaction to join, so partial completion is a real outcome — and
    // one pipeline's authorization failure must not abandon the rest.
    await waitFor(() => expect(updateAsync).toHaveBeenCalledTimes(2));
    expect(toastError).toHaveBeenCalledTimes(1);
    expect(toastSuccess).not.toHaveBeenCalled();
    // Per row, not just in aggregate: a "1 of 2 failed" toast alone leaves the reader
    // with more work than they started with.
    expect(await screen.findByText(/PRESETS.MANAGEMENT.ERROR_GENERIC/)).toBeInTheDocument();
  });

  it('withdraws the confirm button once applied, so a stale plan cannot be re-run', async () => {
    const user = userEvent.setup();
    setup();

    await user.click(screen.getByRole('button', { name: /PRESETS.UPGRADE.SUBMIT/ }));

    await waitFor(() => expect(updateAsync).toHaveBeenCalled());
    // Re-running would re-PATCH pipelines that already moved, bumping their version
    // again for no change.
    expect(
      screen.queryByRole('button', { name: /PRESETS.UPGRADE.SUBMIT/ })
    ).not.toBeInTheDocument();
  });
});

describe('imported pipelines', () => {
  it('reports instances it cannot vouch for instead of upgrading them', () => {
    const imported = pipeline('p_1', 'Imported ingest', [
      node({ sourcePresetOrigin: 'tenant', sourcePresetVersion: null, sourcePresetRevision: 1 }),
    ]);
    imported.sourceTemplateId = 'tmpl_1';

    setup({
      candidates: [imported],
      subject: { ...preset(), origin: 'tenant', latestVersion: null, revision: 9 },
    });

    // A preset id is unique per tenant, so an imported node's `tenant`-origin reference
    // may name the template author's preset rather than the reader's. Upgrading it would
    // overwrite the node with an unrelated preset's configuration.
    expect(screen.getByTestId('preset-upgrade-foreign')).toHaveTextContent(
      'PRESETS.UPGRADE.FOREIGN'
    );
    expect(
      screen.queryByRole('button', { name: /PRESETS.UPGRADE.SUBMIT/ })
    ).not.toBeInTheDocument();
    expect(updateAsync).not.toHaveBeenCalled();
  });
});
