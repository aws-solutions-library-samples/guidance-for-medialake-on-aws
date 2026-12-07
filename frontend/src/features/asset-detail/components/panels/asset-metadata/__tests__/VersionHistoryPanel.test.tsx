/**
 * VersionHistoryPanel — Component Tests.
 *
 * Rows say who wrote a version (a person by name, a workflow by pipeline, with
 * the prompt for an AI write); selection is 2..4 and opens the shared structured
 * compare; promote/rollback remain grant-gated with the four-eyes 403 surfaced
 * verbatim.
 */
import { describe, it, expect, vi, afterEach, beforeEach } from 'vitest';
import { render, screen, cleanup, waitFor, within } from '@testing-library/react';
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
// Monaco touches `document.queryCommandSupported` at import, which jsdom lacks.
// The grid lazy-loads it only for the text expansion; stub it at the source.
vi.mock('@/shared/components/diff/DiffViewer', () => ({
  DiffViewer: () => <div data-testid="monaco-stub" />,
}));
vi.mock('@tanstack/react-router', () => ({
  Link: ({
    children,
    params,
    search,
    ...rest
  }: Record<string, unknown> & { children: React.ReactNode }) => (
    <a
      href={`/workflows/canvas/${(params as { pipelineId: string }).pipelineId}?executionId=${(search as { executionId: string }).executionId}&step=${(search as { step?: string }).step ?? ''}`}
      {...Object.fromEntries(Object.entries(rest).filter(([k]) => k !== 'to'))}
    >
      {children}
    </a>
  ),
}));

let versionsResult: { data: unknown; isLoading: boolean };
const promoteMutate = vi.fn();
const rollbackMutate = vi.fn();
vi.mock('../../../../api/metadata', () => ({
  useMetadataNamespaceVersions: () => versionsResult,
  usePromoteMetadataVersion: () => ({ mutate: promoteMutate, isPending: false }),
  useRollbackMetadataVersion: () => ({ mutate: rollbackMutate, isPending: false }),
}));
vi.mock('../../../../api/writer-label', () => ({
  // Every workflow row resolves to the same run here; the panel keys them by version.
  useWorkflowWriter: (src: { executionId?: string | null; createdByRunId?: string | null }) =>
    src?.executionId
      ? {
          pipelineName: 'Agent-Topic-Extraction',
          stepName: 'update_asset_metadata',
          link: {
            pipelineId: 'pipe-1',
            executionId: src.executionId,
            step: 'update_asset_metadata',
          },
        }
      : {},
  usePipelineWriterName: () => 'Agent-Topic-Extraction',
}));

// The directory knows alice; anyone else falls back to their id.
vi.mock('@/features/review/hooks/useUserLabels', () => ({
  useUserLabels: () => ({
    resolveUser: (id: string | null | undefined) =>
      id === 'u-alice' ? 'Alice Example' : (id ?? '—'),
    resolveTeam: (id: string) => id,
    userOptions: [],
    teamOptions: [],
    isReady: true,
  }),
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
import { VersionHistoryPanel, MAX_COMPARE } from '../VersionHistoryPanel';

// Wire shape (camelCase), newest first, as the API returns it.
const versions = [
  {
    version: 4,
    value: { summary: 'a person wrote this', topics: ['x', 'y'] },
    origin: 'write',
    createdBy: 'u-alice',
    createdByType: 'user',
    createdByRunId: null,
    executionId: null,
    provenance: null,
    confidence: null,
    createdAt: '2026-09-18T00:00:00Z',
  },
  {
    version: 3,
    value: { summary: 'a model wrote this', topics: ['x', 'z'] },
    origin: 'write',
    createdBy: 'run-1',
    createdByType: 'workflow',
    createdByRunId: 'run-1',
    executionId: 'exec-1',
    provenance: {
      origin: 'pipeline',
      actor: { kind: 'pipeline', id: 'pipe-1' },
      derivedFrom: [],
      writtenAt: 't',
      contributions: [
        {
          role: 'summary',
          invocationId: 'inv-image-topic-summary-1',
          assurance: 'asserted',
          promptAlias: 'latest',
          model: {
            kind: 'model',
            id: 'mdl',
            coordinate: 'bedrock/anthropic.claude-sonnet-4-5',
            nameAtWrite: '',
          },
          prompt: {
            kind: 'prompt',
            id: '01M3IMAGETOPIC',
            version: 1,
            coordinate: 'image-topic-summary',
            nameAtWrite: '',
          },
        },
      ],
    },
    confidence: null,
    createdAt: '2026-09-17T00:00:00Z',
  },
  {
    version: 2,
    value: { summary: 'earlier', topics: ['x'] },
    origin: 'write',
    createdBy: 'run-0',
    createdByType: 'workflow',
    createdByRunId: 'run-0',
    executionId: 'exec-0',
    provenance: {
      origin: 'pipeline',
      actor: { kind: 'pipeline', id: 'pipe-1' },
      derivedFrom: [],
      writtenAt: 't',
      contributions: [
        {
          role: 'summary',
          invocationId: 'inv-image-topic-summary-1',
          assurance: 'asserted',
          model: {
            kind: 'model',
            id: 'mdl',
            coordinate: 'bedrock/anthropic.claude-sonnet-4-5',
            nameAtWrite: '',
          },
          prompt: {
            kind: 'prompt',
            id: '01M3IMAGETOPIC',
            version: 1,
            coordinate: 'image-topic-summary',
            nameAtWrite: '',
          },
        },
      ],
    },
    confidence: null,
    createdAt: '2026-09-16T00:00:00Z',
  },
  {
    version: 1,
    value: { summary: 'first' },
    origin: 'write',
    createdBy: 'u-alice',
    createdByType: 'user',
    createdByRunId: null,
    executionId: null,
    provenance: null,
    confidence: null,
    createdAt: '2026-09-15T00:00:00Z',
  },
];

beforeEach(() => {
  versionsResult = { data: versions, isLoading: false };
  canPromote = true;
  canRollback = true;
});
afterEach(() => {
  cleanup();
  promoteMutate.mockReset();
  rollbackMutate.mockReset();
  toastSuccess.mockReset();
  toastError.mockReset();
});

const forbidden = (message: string) =>
  new ApiError({
    status: 403,
    error: { code: 'FORBIDDEN', message, correlationId: 'c', timestamp: 't' },
  });

const open = () =>
  render(
    <VersionHistoryPanel
      assetId="a-1"
      namespace="descriptive"
      activeVersion={4}
      onClose={() => {}}
    />
  );
const select = (n: number) =>
  userEvent.click(
    screen.getByRole('button', { name: `DETAIL.SHELL.METADATA.HISTORY_SELECT_VERSION ${n}` })
  );

describe('VersionHistoryPanel', () => {
  it('is closed when namespace is null', () => {
    render(
      <VersionHistoryPanel assetId="a-1" namespace={null} activeVersion={null} onClose={() => {}} />
    );
    expect(screen.queryByRole('dialog')).toBeNull();
  });

  describe('attribution', () => {
    it('names a person by their directory name, never their id', () => {
      open();
      const row = screen.getByTestId('version-author-4');
      expect(row).toHaveTextContent('Alice Example');
      expect(row).not.toHaveTextContent('u-alice');
    });

    it('names the pipeline for a workflow write, with the model', () => {
      open();
      const row = screen.getByTestId('version-author-3');
      expect(row).toHaveTextContent('Agent-Topic-Extraction');
      expect(row).toHaveTextContent('claude-sonnet-4-5');
    });

    it('shows the prompt and version for an AI-produced value, and opens its provenance', async () => {
      open();
      const prompt = screen.getByTestId('version-prompt-3');
      expect(prompt).toHaveTextContent('image-topic-summary v1');
      await userEvent.click(prompt);
      // The panel opens on the prompt's stable id, not its (renamable) slug.
      expect(screen.getByTestId('prompt-provenance-panel')).toHaveTextContent('01M3IMAGETOPIC');
    });

    it('shows no prompt affordance on a version no prompt produced', () => {
      open();
      expect(screen.queryByTestId('version-prompt-4')).toBeNull();
    });

    it('links a workflow version to its run on the canvas, at the writing step', () => {
      open();
      const link = screen.getByTestId('open-run-3');
      expect(link).toHaveTextContent('Agent-Topic-Extraction');
      expect(link).toHaveAttribute(
        'href',
        '/workflows/canvas/pipe-1?executionId=exec-1&step=update_asset_metadata'
      );
    });

    it('does not link a person’s version anywhere', () => {
      open();
      expect(screen.queryByTestId('open-run-4')).toBeNull();
    });

    it('shows each version’s date', () => {
      open();
      expect(screen.getByTestId('version-author-4')).not.toHaveTextContent('—');
    });
  });

  describe('provenance & lineage', () => {
    const openAt = (props: { focusVersion?: number | null; schemaLabel?: string } = {}) =>
      render(
        <VersionHistoryPanel
          assetId="a-1"
          namespace="descriptive"
          activeVersion={4}
          onClose={() => {}}
          {...props}
        />
      );
    const disclosure = (n: number) => screen.getByTestId(`version-provenance-${n}`);

    it('gives every version its own provenance, opening on production', () => {
      openAt();
      expect(disclosure(4)).toHaveAttribute('open');
      expect(disclosure(3)).not.toHaveAttribute('open');
      expect(disclosure(2)).not.toHaveAttribute('open');
      expect(disclosure(3)).toHaveTextContent('DETAIL.SHELL.METADATA.PROVENANCE_VIEW');
    });

    it('opens on the version the card asked for instead of production', () => {
      openAt({ focusVersion: 3 });
      expect(disclosure(3)).toHaveAttribute('open');
      expect(disclosure(4)).not.toHaveAttribute('open');
    });

    it("shows a version's own writing step, models, schema and lineage", () => {
      versionsResult = {
        data: versions.map((v) =>
          v.version === 3
            ? {
                ...v,
                confidence: 0.92,
                provenance: {
                  ...v.provenance!,
                  derivedFrom: [{ kind: 'representation', id: 'rep-source', version: 2 }],
                },
              }
            : v
        ),
        isLoading: false,
      };
      openAt({ focusVersion: 3, schemaLabel: 'descriptive-block · v4' });
      const details = screen.getByTestId('version-provenance-3-details');
      expect(details).toHaveTextContent('update_asset_metadata');
      expect(details).toHaveTextContent('bedrock/anthropic.claude-sonnet-4-5');
      expect(details).toHaveTextContent('descriptive-block · v4');
      expect(details).toHaveTextContent('92%');
      expect(screen.getByTestId('version-provenance-3-lineage')).toHaveTextContent(
        'DETAIL.SHELL.METADATA.PROVENANCE_SOURCE_REPRESENTATIONrep-sourceDETAIL.SHELL.METADATA.VERSION_LABEL 2'
      );
      // The source count is on the collapsed summary, so it reads without opening.
      expect(disclosure(3)).toHaveTextContent('DETAIL.SHELL.METADATA.PROVENANCE_SOURCES_COUNT 1');
    });

    it('lets the reader open another version and close the one it landed on', async () => {
      openAt();
      await userEvent.click(disclosure(2).querySelector('summary')!);
      expect(disclosure(2)).toHaveAttribute('open');
      await userEvent.click(disclosure(4).querySelector('summary')!);
      expect(disclosure(4)).not.toHaveAttribute('open');
      expect(disclosure(2)).toHaveAttribute('open');
    });

    it('re-lands on the asked-for version each time the panel opens', () => {
      const { rerender } = openAt({ focusVersion: 3 });
      const props = { assetId: 'a-1', activeVersion: 4, onClose: () => {} };
      rerender(<VersionHistoryPanel {...props} namespace={null} />);
      rerender(<VersionHistoryPanel {...props} namespace="descriptive" focusVersion={2} />);
      expect(disclosure(2)).toHaveAttribute('open');
      expect(disclosure(3)).not.toHaveAttribute('open');
    });
  });

  describe('compare selection', () => {
    it('disables compare until two are selected, then counts them', async () => {
      open();
      const button = screen.getByTestId('compare-button');
      expect(button).toBeDisabled();
      await select(3);
      expect(button).toBeDisabled();
      await select(4);
      expect(button).toBeEnabled();
      expect(screen.getByTestId('compare-count')).toHaveTextContent(`2 ${MAX_COMPARE}`);
    });

    it(`caps selection at ${MAX_COMPARE} and disables the rest`, async () => {
      open();
      for (const n of [1, 2, 3, 4]) await select(n);
      expect(screen.getByTestId('compare-count')).toHaveTextContent(
        `${MAX_COMPARE} ${MAX_COMPARE}`
      );
      // All four selected; nothing more to select, but each stays deselectable.
      await select(2);
      expect(screen.getByTestId('compare-count')).toHaveTextContent(`3 ${MAX_COMPARE}`);
    });

    it('opens the structured compare with the selected versions, oldest first', async () => {
      open();
      await select(4);
      await select(2);
      await select(3);
      await userEvent.click(screen.getByTestId('compare-button'));
      const dialog = await screen.findByTestId('compare-dialog');
      const headers = within(dialog).getAllByRole('columnheader').slice(1);
      expect(headers.map((h) => h.textContent)).toEqual([
        expect.stringContaining('2'),
        expect.stringContaining('3'),
        expect.stringContaining('4'),
      ]);
      // Column headers carry the attribution too.
      expect(headers[2]).toHaveTextContent('Alice Example');
      expect(headers[1]).toHaveTextContent('image-topic-summary v1');
    });

    it('compares values field by field, with array changes as a set delta', async () => {
      open();
      await select(2);
      await select(3);
      await userEvent.click(screen.getByTestId('compare-button'));
      await screen.findByTestId('compare-dialog');
      const topics = screen.getByTestId('diff-row-topics');
      expect(within(topics).getAllByRole('cell')[1].getAttribute('data-status')).toBe('modified');
      expect(topics).toHaveTextContent('z'); // added
      expect(screen.getByTestId('diff-row-summary')).toBeInTheDocument();
    });

    it('offers the baseline toggle for three or more versions', async () => {
      open();
      await select(2);
      await select(3);
      await select(4);
      await userEvent.click(screen.getByTestId('compare-button'));
      await screen.findByTestId('compare-dialog');
      expect(screen.getByTestId('diff-baseline-previous')).toBeInTheDocument();
      expect(screen.getByTestId('diff-baseline-first')).toBeInTheDocument();
    });
  });

  describe('repoint', () => {
    it('shows Promote and Roll back on non-live rows when granted', () => {
      open();
      const row = screen.getByTestId('version-row-3');
      expect(within(row).getByText('DETAIL.SHELL.METADATA.PROMOTE')).toBeInTheDocument();
      expect(within(row).getByText('DETAIL.SHELL.METADATA.ROLLBACK')).toBeInTheDocument();
      // The live version has nothing to repoint to.
      expect(
        within(screen.getByTestId('version-row-4')).queryByText('DETAIL.SHELL.METADATA.PROMOTE')
      ).toBeNull();
    });

    it('hides both and marks the row read-only without either grant', () => {
      canPromote = false;
      canRollback = false;
      open();
      expect(screen.getByTestId('repoint-grantless-3')).toBeInTheDocument();
      expect(screen.queryByText('DETAIL.SHELL.METADATA.PROMOTE')).toBeNull();
    });

    it('surfaces a four-eyes 403 verbatim', async () => {
      promoteMutate.mockImplementation((_vars, opts) => {
        opts.onError(forbidden('Distinct promoter required'));
      });
      open();
      await userEvent.click(
        within(screen.getByTestId('version-row-3')).getByText('DETAIL.SHELL.METADATA.PROMOTE')
      );
      await waitFor(() => expect(toastError).toHaveBeenCalled());
      expect(String(toastError.mock.calls[0][0])).toContain('Distinct promoter required');
    });
  });
});
