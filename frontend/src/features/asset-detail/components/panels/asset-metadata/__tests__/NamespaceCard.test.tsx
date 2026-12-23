/**
 * NamespaceCard — Component Tests.
 *
 * Values grid + verbatim keys, more-fields pill, honest pill absence, candidate
 * banner Review→promote, versions-pill history trigger, and the
 * capability-permutation + inline-edit behaviours (editable/locked/grant-less,
 * candidate-outcome toast, field-level 422 inline error, 403 grant message).
 */
import { describe, it, expect, vi, afterEach, beforeEach } from 'vitest';
import { render, screen, cleanup, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

// The prompt-name lookup (GenerationSource) is a query; these tests have no client.
vi.mock('@/features/prompts/api', () => ({ usePrompt: () => ({ data: undefined }) }));
vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, vars?: Record<string, unknown>) =>
      vars ? `${key} ${Object.values(vars).join(' ')}` : key,
  }),
}));

const promoteMutate = vi.fn();
const updateMutateAsync = vi.fn();
// The write-mode chip is fed by a per-namespace config read now, not by the `catalog` prop:
// a block's promotion policy is a separate record, so the tenant-wide list cannot carry it.
// Mocked here so each case can state the mode it is about.
let governanceWriteMode: 'direct' | 'review' = 'direct';
// Field display names come from the block's published major; each case states its own.
let fieldLabels = new Map<string, { displayName: string; unit?: string }>();
// The version's field names, in the version's own order; empty means the block is not read.
let versionNames: string[] = [];
// Each field's catalog type and unit: what a value is formatted from.
let formats = new Map<string, { type: string; unit: string | null }>();
vi.mock('../../../../api/namespace-catalog', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../../../api/namespace-catalog')>()),
  useNamespaceGovernance: () => ({ data: { writeMode: governanceWriteMode } }),
  useNamespaceFieldNames: () => ({ labels: fieldLabels, versionNames, formats }),
}));

vi.mock('../../../../api/metadata', () => ({
  usePromoteMetadataVersion: () => ({ mutate: promoteMutate, isPending: false }),
  useUpdateNamespaceField: () => ({ mutateAsync: updateMutateAsync, isPending: false }),
}));

// Capability resolver — overridden per test via `editability`. Namespace-grained
// `isFieldEditable(scope, namespace, field)` + `canWriteNamespace(ns)`.
let editability: {
  isFieldEditable: (scope: string, namespace: string, field: string) => boolean;
  canWriteNamespace: (namespace: string) => boolean;
  canPromoteNamespace: (namespace: string) => boolean;
  canRollbackNamespace: (namespace: string) => boolean;
  isLoading: boolean;
};
vi.mock('@/shared/api/capabilities', () => ({
  useEffectiveEditability: () => editability,
}));

// Friendly attribution resolver (executionId -> pipeline name). Overridden per
// test via `writerName`; the real hook reads through React Query.
let writerName: string | undefined;
vi.mock('../../../../api/writer-label', () => ({
  useWorkflowWriter: () => ({
    pipelineName: writerName,
    link: writerName
      ? { pipelineId: 'pipe-1', executionId: 'exec-1', step: 'update_asset_metadata' }
      : undefined,
    stepName: writerName ? 'update_asset_metadata' : undefined,
  }),
  usePipelineWriterName: () => writerName,
}));

// Permission gate for the "Manage namespace grants" deep link.
let canManageGrants = false;
vi.mock('@/authorization', () => ({
  usePermission: () => ({ can: () => canManageGrants }),
}));

vi.mock('@tanstack/react-router', () => ({
  Link: ({ to, children, ...props }: { to: string; children: React.ReactNode }) => (
    <a href={to} {...props}>
      {children}
    </a>
  ),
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
// The card resolves a person's id to a name through the shared directory
// resolver; stub it so the test needs no QueryClient.
vi.mock('@/shared/hooks/useUserLabels', () => ({
  useUserLabels: () => ({
    resolveUser: (id: string | null | undefined) =>
      id === 'u-alice' ? 'Alice Example' : (id ?? '—'),
    resolveTeam: (id: string) => id,
    userOptions: [],
    teamOptions: [],
    isReady: true,
  }),
}));

import { NamespaceCard } from '../NamespaceCard';
import cardSource from '../NamespaceCard.tsx?raw';
import type { MetadataNamespaceEntry } from '../../../../api/metadata';
import type { NamespaceCatalogEntry } from '../../../../api/namespace-catalog';

const entry = (overrides: Partial<MetadataNamespaceEntry> = {}): MetadataNamespaceEntry => ({
  namespace: 'descriptive',
  activeVersion: 3,
  versionCount: 3,
  candidateVersion: null,
  provenance: null,
  updatedAt: '2026-07-10T00:00:00Z',
  complianceStatus: 'unvalidated',
  ...overrides,
});

const allEditable = {
  isFieldEditable: () => true,
  canWriteNamespace: () => true,
  canPromoteNamespace: () => true,
  canRollbackNamespace: () => true,
  isLoading: false,
};
const noneEditable = {
  isFieldEditable: () => false,
  canWriteNamespace: () => false,
  canPromoteNamespace: () => false,
  canRollbackNamespace: () => false,
  isLoading: false,
};

const apiError = (status: number, code: string, extra: Record<string, unknown> = {}): ApiError =>
  new ApiError({
    status,
    error: {
      code,
      message: (extra.message as string) ?? `HTTP ${status}`,
      correlationId: 'c',
      timestamp: 't',
      ...extra,
    },
  });

beforeEach(() => {
  editability = allEditable;
  writerName = undefined;
  canManageGrants = false;
});

afterEach(() => {
  cleanup();
  promoteMutate.mockReset();
  updateMutateAsync.mockReset();
  toastSuccess.mockReset();
  toastError.mockReset();
});

describe('NamespaceCard', () => {
  beforeEach(() => {
    fieldLabels = new Map();
    versionNames = [];
    formats = new Map();
  });

  it('formats a value from its catalog unit, never from its name', () => {
    formats = new Map([['weight', { type: 'integer', unit: 'bytes' }]]);
    render(
      <NamespaceCard
        assetId="ast-1"
        entry={entry()}
        values={{ weight: 612_000_000, bitrate: 8_000_000, size_bytes: '1048576' }}
      />
    );
    // `weight` is a governed bytes field, so it reads as a size.
    expect(screen.getByText('583.65 MB')).toBeInTheDocument();
    // `bitrate` has no governed field, so it is a grouped number.
    expect(screen.getByText('8,000,000')).toBeInTheDocument();
    // A string under a name that used to read as a size is shown as written.
    expect(screen.getByText('1048576')).toBeInTheDocument();
  });

  it('labels a governed field with its declared name and unit, machine key on hover', () => {
    fieldLabels = new Map([
      ['triangleCount', { displayName: 'Triangles' }],
      ['duration', { displayName: 'Duration', unit: 'seconds' }],
    ]);
    render(
      <NamespaceCard
        assetId="ast-1"
        entry={entry()}
        values={{ triangleCount: 4620, duration: 12, shoot_day: 'day-1' }}
      />
    );
    const triangles = screen.getByText('Triangles');
    expect(triangles.closest('dt')).toHaveAttribute('title', 'triangleCount');
    expect(screen.queryByText('triangleCount')).toBeNull();
    expect(screen.getByText('(seconds)')).toBeInTheDocument();
    // A key the block does not declare gets a readable fallback label.
    expect(screen.getByText('Shoot Day')).toBeInTheDocument();
  });

  it('humanizes fallback keys and keeps active/version affordances', () => {
    render(
      <NamespaceCard
        assetId="ast-1"
        entry={entry()}
        values={{ shoot_day: 'day-1', summary: 'Aerial tour' }}
      />
    );
    expect(screen.getByText('Shoot Day')).toBeInTheDocument(); // humanized fallback
    expect(screen.getByText(/ACTIVE_CHIP 3/)).toBeInTheDocument();
    expect(screen.getByText(/VERSIONS_PILL 3/)).toBeInTheDocument();
    expect(screen.queryByTestId('candidate-banner')).toBeNull();
  });

  it('titles the card with the governed display name, keeping the machine key visible', () => {
    render(
      <NamespaceCard
        assetId="ast-1"
        entry={entry()}
        values={{ summary: 'x' }}
        catalog={{
          namespace: 'descriptive',
          displayName: 'Descriptive',
        }}
      />
    );
    expect(screen.getByText('Descriptive')).toBeInTheDocument();
    expect(screen.getByText('descriptive')).toBeInTheDocument(); // machine key kept
    expect(screen.queryByTestId('namespace-write-mode-descriptive')).toBeNull();
  });

  it('marks a review-mode namespace so a candidate outcome is not a surprise', () => {
    governanceWriteMode = 'review';
    render(
      <NamespaceCard
        assetId="ast-1"
        entry={entry()}
        values={{ summary: 'x' }}
        catalog={{
          namespace: 'descriptive',
          displayName: 'Descriptive',
        }}
      />
    );
    expect(screen.getByTestId('namespace-write-mode-descriptive')).toHaveTextContent(
      'WRITE_MODE_REVIEW'
    );
    governanceWriteMode = 'direct';
  });

  it('falls back to the machine key when the namespace is not governed', () => {
    render(<NamespaceCard assetId="ast-1" entry={entry()} values={{ summary: 'x' }} />);
    expect(screen.getByText('descriptive')).toBeInTheDocument();
  });

  it('names who wrote the values on one line and opens the history at that version', async () => {
    writerName = 'Ingest video';
    const onOpenHistory = vi.fn();
    render(
      <NamespaceCard
        onOpenHistory={onOpenHistory}
        assetId="ast-1"
        entry={entry({
          provenance: {
            origin: 'pipeline',
            createdByRunId: 'nr-aaaabbbb11112222',
            executionId: 'exec-1',
            version: 3,
            state: 'production',
            confidence: 0.92,
            createdAt: '2026-07-09T00:00:00Z',
            provenance: {
              origin: 'pipeline',
              actor: { kind: 'pipeline', id: 'pipe-1' },
              contributions: [],
              derivedFrom: [{ kind: 'representation', id: 'rep-source', version: 2 }],
              writtenAt: '2026-07-09T00:00:00Z',
            },
          },
        })}
        values={{ codec: 'h264' }}
        catalog={{
          namespace: 'descriptive',
          displayName: 'Descriptive',
          blockId: 'descriptive-block',
          latestMajor: 4,
        }}
      />
    );

    // Provenance and lineage are on the version's history row now, not the card.
    expect(screen.queryByTestId('provenance-disclosure-descriptive')).toBeNull();
    expect(screen.queryByTestId('lineage-descriptive')).toBeNull();
    expect(screen.queryByText('92%')).toBeNull();

    const line = screen.getByTestId('provenance-line-descriptive');
    expect(line).toHaveTextContent('Ingest video');
    expect(line).toHaveTextContent('DETAIL.SHELL.METADATA.VERSION_LABEL');
    expect(line).toHaveTextContent('DETAIL.SHELL.METADATA.PROVENANCE_STATE_PRODUCTION');
    expect(line).not.toHaveTextContent('11112222');

    await userEvent.click(line);
    expect(onOpenHistory).toHaveBeenCalledWith('descriptive', 3);
  });

  it('shows the attribution as plain text when there is no history to open', () => {
    render(
      <NamespaceCard
        assetId="ast-1"
        onOpenHistory={vi.fn()}
        entry={entry({
          versionCount: 0,
          provenance: { createdBy: 'someone@example.com', version: 1 },
        })}
        values={{ topics: 'a' }}
      />
    );
    const line = screen.getByTestId('provenance-line-descriptive');
    expect(line.tagName).toBe('P');
    expect(line).toHaveTextContent('someone@example.com');
  });

  it('falls back to a short run reference when the execution cannot be named', () => {
    render(
      <NamespaceCard
        assetId="ast-1"
        entry={entry({ provenance: { createdByRunId: 'nr-aaaabbbb11112222' } })}
        values={{ codec: 'h264' }}
      />
    );
    expect(screen.getByText(/WRITTEN_BY_RUN 11112222/)).toBeInTheDocument();
  });

  it('hides version affordances on mirror-only namespaces (honest degradation)', () => {
    render(
      <NamespaceCard
        assetId="ast-1"
        entry={entry({ activeVersion: null, versionCount: 0 })}
        values={{ codec: 'h264' }}
      />
    );
    expect(screen.queryByText(/ACTIVE_CHIP/)).toBeNull();
    expect(screen.queryByText(/VERSIONS_PILL/)).toBeNull();
  });

  it('shows every field with a value while the block is not known, with no pill', () => {
    const values = Object.fromEntries(Array.from({ length: 9 }, (_, i) => [`field_${i}`, `v${i}`]));
    render(<NamespaceCard assetId="ast-1" entry={entry()} values={values} />);

    expect(screen.getByText('Field 8')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /MORE_FIELDS_PILL/ })).toBeNull();
  });

  describe('display settings', () => {
    const catalog = (extra: Partial<NamespaceCatalogEntry> = {}): NamespaceCatalogEntry => ({
      namespace: 'descriptive',
      displayName: 'Descriptive',
      ...extra,
    });
    const labelsOf = () => screen.getAllByRole('term').map((el) => el.textContent);

    beforeEach(() => {
      versionNames = ['alpha', 'beta', 'gamma', 'delta'];
    });

    it('shows more than six shown fields and treats a name like episodeCount as a row', () => {
      versionNames = ['a1', 'a2', 'a3', 'a4', 'a5', 'a6', 'a7', 'episodeCount'];
      const values = Object.fromEntries(versionNames.map((n) => [n, `v-${n}`]));
      render(<NamespaceCard assetId="ast-1" entry={entry()} values={values} catalog={catalog()} />);

      expect(screen.getAllByRole('term')).toHaveLength(8);
      expect(screen.getByText('Episode Count')).toBeInTheDocument();
      expect(screen.queryByRole('button', { name: /MORE_FIELDS_PILL/ })).toBeNull();
    });

    it("draws the shown fields in the block's saved order", () => {
      render(
        <NamespaceCard
          assetId="ast-1"
          entry={entry()}
          values={{ alpha: 1, beta: 2, gamma: 3, delta: 4 }}
          catalog={catalog({
            fieldDisplay: [
              { name: 'gamma', show: 'card' },
              { name: 'alpha', show: 'card' },
            ],
          })}
        />
      );
      expect(labelsOf()).toEqual(['Gamma', 'Alpha', 'Beta', 'Delta']);
    });

    it('puts more fields and unnamed keys under a pill that counts them, then expands', async () => {
      render(
        <NamespaceCard
          assetId="ast-1"
          entry={entry()}
          values={{ alpha: 1, beta: 2, gamma: 3, delta: null, loose: 5 }}
          catalog={catalog({ fieldDisplay: [{ name: 'beta', show: 'more' }] })}
        />
      );
      expect(labelsOf()).toEqual(['Alpha', 'Gamma']);
      const pill = screen.getByRole('button', { name: /MORE_FIELDS_PILL 2/ });
      await userEvent.click(pill);

      expect(labelsOf()).toEqual(['Alpha', 'Gamma', 'Beta', 'Loose']);
      expect(screen.queryByRole('button', { name: /MORE_FIELDS_PILL/ })).toBeNull();
      // Expanded rows keep the copy button and stay editable.
      expect(screen.getByRole('button', { name: /COPY_FIELD beta/ })).toBeInTheDocument();
      expect(screen.getByRole('button', { name: /EDIT_FIELD beta/ })).toBeInTheDocument();
    });

    it('keeps a hidden field off the card, before and after the pill is opened', async () => {
      render(
        <NamespaceCard
          assetId="ast-1"
          entry={entry()}
          values={{ alpha: 1, beta: 2, gamma: 3, delta: 4 }}
          catalog={catalog({
            fieldDisplay: [
              { name: 'beta', show: 'hidden' },
              { name: 'gamma', show: 'more' },
            ],
          })}
        />
      );
      expect(labelsOf()).toEqual(['Alpha', 'Delta']);
      // The pill counts only what is behind it: gamma, not the hidden beta.
      await userEvent.click(screen.getByRole('button', { name: /MORE_FIELDS_PILL 1/ }));
      expect(labelsOf()).toEqual(['Alpha', 'Delta', 'Gamma']);
      expect(screen.queryByText('Beta')).toBeNull();
    });

    it('drops unnamed keys when the block hides them, and shows no pill for them', () => {
      render(
        <NamespaceCard
          assetId="ast-1"
          entry={entry()}
          values={{ alpha: 1, loose: 5 }}
          catalog={catalog({ unnamedKeys: 'hidden' })}
        />
      );
      expect(labelsOf()).toEqual(['Alpha']);
      expect(screen.queryByRole('button', { name: /MORE_FIELDS_PILL/ })).toBeNull();
    });

    it('shows no pill when nothing is behind it', () => {
      render(
        <NamespaceCard
          assetId="ast-1"
          entry={entry()}
          values={{ alpha: 1, beta: 2 }}
          catalog={catalog()}
        />
      );
      expect(screen.queryByRole('button', { name: /MORE_FIELDS_PILL/ })).toBeNull();
    });

    it('has no cap and no field-name rules left in the card source', () => {
      const source = cardSource;
      for (const gone of [
        'VISIBLE_FIELDS',
        'fieldNameWords',
        'isOperationalField',
        'isSummaryField',
        'operationalDisplayValue',
        'TECHNICAL_DETAILS',
        'namespace-summary',
      ]) {
        expect(source).not.toContain(gone);
      }
    });
  });

  it('renders the candidate banner and promotes on Review', async () => {
    render(
      <NamespaceCard
        assetId="ast-1"
        entry={entry({ candidateVersion: 4 })}
        values={{ summary: 'x' }}
      />
    );
    expect(screen.getByTestId('candidate-banner')).toBeInTheDocument();
    await userEvent.click(screen.getByRole('button', { name: /REVIEW/ }));
    expect(promoteMutate).toHaveBeenCalledWith(
      { namespace: 'descriptive', version: 4 },
      expect.anything()
    );
  });

  it('opens the version-history slide-over from the versions pill', async () => {
    const onOpenHistory = vi.fn();
    render(
      <NamespaceCard
        assetId="ast-1"
        entry={entry()}
        values={{ summary: 'x' }}
        onOpenHistory={onOpenHistory}
      />
    );
    await userEvent.click(screen.getByTestId('versions-pill-descriptive'));
    expect(onOpenHistory).toHaveBeenCalledWith('descriptive');
  });

  // --- Capability permutations -------------------------------

  it('shows an edit affordance on editable fields', () => {
    editability = allEditable;
    render(<NamespaceCard assetId="ast-1" entry={entry()} values={{ summary: 'x' }} />);
    expect(screen.getByRole('button', { name: /EDIT_FIELD summary/ })).toBeInTheDocument();
    expect(screen.queryByTestId('namespace-readonly-descriptive')).toBeNull();
  });

  it('renders locked fields read-only with no edit affordance', () => {
    editability = {
      isFieldEditable: () => false,
      canWriteNamespace: () => true, // namespace writable, this field is not
      canPromoteNamespace: () => true,
      canRollbackNamespace: () => true,
      isLoading: false,
    };
    render(<NamespaceCard assetId="ast-1" entry={entry()} values={{ summary: 'x' }} />);
    expect(screen.queryByRole('button', { name: /EDIT_FIELD/ })).toBeNull();
    // Namespace is writable → no read-only lock on the card.
    expect(screen.queryByTestId('namespace-readonly-descriptive')).toBeNull();
  });

  it('renders a grant-less namespace read-only with an explanatory tooltip', () => {
    editability = noneEditable;
    render(<NamespaceCard assetId="ast-1" entry={entry()} values={{ summary: 'x' }} />);
    expect(screen.getByTestId('namespace-readonly-descriptive')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /EDIT_FIELD/ })).toBeNull();
  });

  it('names the missing grant in the read-only tooltip', () => {
    editability = noneEditable;
    render(<NamespaceCard assetId="ast-1" entry={entry()} values={{ summary: 'x' }} />);
    // The mocked t() appends the interpolation values, so the grant string and
    // namespace both have to reach the tooltip.
    const lock = screen.getByTestId('namespace-readonly-descriptive');
    expect(lock.getAttribute('title')).toContain('READ_ONLY_GRANT_TOOLTIP');
    expect(lock.getAttribute('title')).toContain('metadata_grants: write · descriptive');
  });

  it('offers the grants deep link only to a caller who can edit permission sets', () => {
    editability = noneEditable;
    const { unmount } = render(
      <NamespaceCard assetId="ast-1" entry={entry()} values={{ summary: 'x' }} />
    );
    expect(screen.queryByTestId('namespace-manage-grants-descriptive')).toBeNull();
    unmount();

    canManageGrants = true;
    render(<NamespaceCard assetId="ast-1" entry={entry()} values={{ summary: 'x' }} />);
    expect(screen.getByTestId('namespace-manage-grants-descriptive')).toHaveAttribute(
      'href',
      '/settings/permissions'
    );
  });

  it('shows neither the lock nor the grants link when the caller can write', () => {
    canManageGrants = true;
    render(<NamespaceCard assetId="ast-1" entry={entry()} values={{ summary: 'x' }} />);
    expect(screen.queryByTestId('namespace-readonly-descriptive')).toBeNull();
    expect(screen.queryByTestId('namespace-manage-grants-descriptive')).toBeNull();
  });

  it('locks a namespace the caller lacks a write grant on (per-namespace, honest)', () => {
    // Write grant on `ns-a` only; this card is `descriptive` → locked + tooltip.
    editability = {
      isFieldEditable: (_scope, namespace) => namespace === 'ns-a',
      canWriteNamespace: (namespace) => namespace === 'ns-a',
      canPromoteNamespace: (namespace) => namespace === 'ns-a',
      canRollbackNamespace: (namespace) => namespace === 'ns-a',
      isLoading: false,
    };
    render(<NamespaceCard assetId="ast-1" entry={entry()} values={{ summary: 'x' }} />);
    expect(screen.getByTestId('namespace-readonly-descriptive')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /EDIT_FIELD/ })).toBeNull();
  });

  it('shows pencils on a namespace the caller holds a write grant on', () => {
    // Write grant on `descriptive` → editable, no lock.
    editability = {
      isFieldEditable: (_scope, namespace) => namespace === 'descriptive',
      canWriteNamespace: (namespace) => namespace === 'descriptive',
      canPromoteNamespace: (namespace) => namespace === 'descriptive',
      canRollbackNamespace: (namespace) => namespace === 'descriptive',
      isLoading: false,
    };
    render(<NamespaceCard assetId="ast-1" entry={entry()} values={{ summary: 'x' }} />);
    expect(screen.getByRole('button', { name: /EDIT_FIELD summary/ })).toBeInTheDocument();
    expect(screen.queryByTestId('namespace-readonly-descriptive')).toBeNull();
  });

  // --- Inline editing save/error paths -----------------------

  const openEditor = async (field: string) => {
    await userEvent.click(screen.getByRole('button', { name: new RegExp(`EDIT_FIELD ${field}`) }));
    return screen.getByRole('textbox', { name: new RegExp(`EDIT_FIELD ${field}`) });
  };

  it('saves an edited field as production and toasts SAVED_TOAST', async () => {
    updateMutateAsync.mockResolvedValue({
      results: [{ namespace: 'descriptive', version: 4, state: 'production' }],
    });
    render(<NamespaceCard assetId="ast-1" entry={entry()} values={{ summary: 'old' }} />);
    const input = await openEditor('summary');
    await userEvent.clear(input);
    await userEvent.type(input, 'new value{Enter}');
    await waitFor(() =>
      expect(updateMutateAsync).toHaveBeenCalledWith({
        namespace: 'descriptive',
        field: 'summary',
        value: 'new value',
      })
    );
    expect(toastSuccess).toHaveBeenCalledWith('DETAIL.SHELL.METADATA.SAVED_TOAST');
  });

  it('toasts the candidate outcome when the write lands as candidate', async () => {
    updateMutateAsync.mockResolvedValue({
      results: [{ namespace: 'descriptive', version: 5, state: 'candidate' }],
    });
    render(<NamespaceCard assetId="ast-1" entry={entry()} values={{ summary: 'old' }} />);
    const input = await openEditor('summary');
    await userEvent.clear(input);
    await userEvent.type(input, 'candidate value{Enter}');
    await waitFor(() =>
      expect(toastSuccess).toHaveBeenCalledWith('DETAIL.SHELL.METADATA.SAVED_CANDIDATE_TOAST')
    );
  });

  it('renders a field-level 422 error inline and keeps the editor open', async () => {
    updateMutateAsync.mockRejectedValue(
      apiError(422, 'ASSET_VALIDATION_FAILED', {
        validationErrors: [
          { field: 'descriptive.summary', rule: 'type', message: 'must be a string' },
        ],
      })
    );
    render(<NamespaceCard assetId="ast-1" entry={entry()} values={{ summary: 'old' }} />);
    const input = await openEditor('summary');
    await userEvent.clear(input);
    await userEvent.type(input, 'bad{Enter}');
    const err = await screen.findByTestId('field-error-summary');
    expect(err).toHaveTextContent('must be a string');
    // Editor stays open (input still present) so the error is visible.
    expect(screen.getByRole('textbox', { name: /EDIT_FIELD summary/ })).toBeInTheDocument();
    expect(toastError).not.toHaveBeenCalled();
  });

  it('surfaces the grant message on a 403 denial', async () => {
    updateMutateAsync.mockRejectedValue(
      apiError(403, 'FORBIDDEN', { message: 'No write grant for descriptive' })
    );
    render(<NamespaceCard assetId="ast-1" entry={entry()} values={{ summary: 'old' }} />);
    const input = await openEditor('summary');
    await userEvent.clear(input);
    await userEvent.type(input, 'nope{Enter}');
    await waitFor(() => expect(toastError).toHaveBeenCalledWith('No write grant for descriptive'));
  });

  it('names a person who wrote the value, not their id', () => {
    render(
      <NamespaceCard
        {...allEditable}
        assetId="a-1"
        entry={entry({ provenance: { createdBy: 'u-alice' } })}
        values={{ topics: 'a' }}
      />
    );
    expect(screen.getByText('Alice Example')).toBeInTheDocument();
    expect(screen.queryByText('u-alice')).toBeNull();
  });

  describe('prompt provenance', () => {
    // The prompt behind a value is on its version's row in the history panel
    // (VersionHistoryPanel.test). The card only names the writer.
    it('shows no prompt affordance for a value no prompt produced', () => {
      render(
        <NamespaceCard
          {...allEditable}
          assetId="a-1"
          entry={entry({ provenance: { createdBy: 'someone@example.com' } })}
          values={{ topics: 'a' }}
        />
      );
      expect(screen.queryByTestId('prompt-provenance-pill-descriptive')).toBeNull();
    });

    it('shows no prompt for a workflow write that recorded none — never a guess', () => {
      render(
        <NamespaceCard
          {...allEditable}
          assetId="a-1"
          entry={entry({ provenance: { createdByRunId: 'nr-write', executionId: 'exec-1' } })}
          values={{ topics: 'a' }}
        />
      );
      expect(screen.queryByTestId('prompt-provenance-descriptive')).toBeNull();
    });
  });
});
