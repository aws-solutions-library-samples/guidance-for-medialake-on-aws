/**
 * The provenance panel and the rebuild section.
 *
 * Assertions are on namespaced i18n KEYS and on test ids, matching the sibling suites: `t` is
 * mocked as a key echo, so asserting English would make a wording change look like a regression
 * and asserting an accessible NAME derived from `t` would assert the mock.
 *
 * What is worth pinning:
 *
 * * the model's CLAIMS render in their own section, labelled as claims, and disappear on a
 *   fallback — where they would otherwise credit the rules' output to the model's reasoning;
 * * a rebuild is OFFERED only where the write path would accept it, and the three refusals read
 *   as three different answers;
 * * pressing rebuild does not touch the draft — the request is a candidate, and the caches for
 *   the draft and the overview are deliberately NOT invalidated;
 * * accept sends the DRAFT's revision, and is withheld when the candidate is identical;
 * * discard destroys the candidate and nothing else.
 */

import { beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';

const mockGet = vi.fn();
const mockPost = vi.fn();
const mockDelete = vi.fn();
const mockToast = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn(), warning: vi.fn() }));
const mockLogger = vi.hoisted(() => ({
  info: vi.fn(),
  warn: vi.fn(),
  error: vi.fn(),
  debug: vi.fn(),
}));
const permissions = vi.hoisted(() => ({
  canCreate: true,
  canRead: true,
  canUpdate: true,
  canPublish: true,
  canDelete: true,
  canAuthor: true,
}));

vi.mock('@/utils/logger', () => ({ logger: mockLogger }));
vi.mock('@/shared/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/shared/api')>();
  return {
    ...actual,
    api: {
      ...actual.api,
      // Options forwarded so an assertion about them is not vacuous (see the api suite).
      get: (url: string, options?: unknown) => mockGet(url, options),
      post: (url: string, body?: unknown) => mockPost(url, body),
      delete: (url: string) => mockDelete(url),
    },
  };
});
vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, vars?: Record<string, unknown>) =>
      vars ? `${key}:${Object.values(vars).join(',')}` : key,
  }),
}));
vi.mock('@/authorization/hooks', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/authorization/hooks')>();
  return { ...actual, useEntityViewPermissions: () => permissions };
});
vi.mock('@/shared/components/ui/primitives', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/shared/components/ui/primitives')>();
  return { ...actual, toast: mockToast };
});

import type { WizardGenerationProvenance } from '../../api/wizard';
import { GenerationProvenancePanel } from '../GenerationProvenancePanel';
import { RebuildSection } from '../RebuildSection';

function provenance(
  overrides: Partial<WizardGenerationProvenance> = {}
): WizardGenerationProvenance {
  return {
    outcome: 'generated',
    usedModel: true,
    modelId: 'catalog-sonnet',
    generatedAt: '2026-08-15T10:00:00Z',
    bundleFingerprint: 'abcdef0123456789',
    restarts: 0,
    recommendedArchetype: 'media',
    detectedSignals: ['asset-plane'],
    exemplarCount: 3,
    attempts: [{ kind: 'initial', parsed: true, findingCount: 0, invoked: true }],
    residualFindings: [],
    telemetry: { inputTokens: 900, outputTokens: 120 },
    ...overrides,
  };
}

function candidate(overrides: Record<string, unknown> = {}) {
  return {
    entityTypeId: 'person',
    definition: { schemaVersion: '1', entityTypeId: 'person', sections: [] },
    source: 'ai',
    comparedAgainst: 'draft',
    createdAt: '2026-08-15T11:00:00Z',
    createdBy: 'sam@x.io',
    diff: {
      entries: [
        { change: 'added', kind: 'section', section: 'bio', path: 'sections.bio' },
        { change: 'removed', kind: 'binding', section: 'assets', path: 'sections.assets.fields' },
      ],
      counts: { added: 1, removed: 1, changed: 0 },
    },
    identical: false,
    generation: provenance(),
    ...overrides,
  };
}

function renderPanel(value: WizardGenerationProvenance | null) {
  return render(<GenerationProvenancePanel provenance={value} />);
}

function renderRebuild(props: Partial<React.ComponentProps<typeof RebuildSection>> = {}) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  return render(
    <QueryClientProvider client={client}>
      <RebuildSection entityTypeId="person" rebuildRefusal={null} draftRevision={3} {...props} />
    </QueryClientProvider>
  );
}

beforeEach(() => {
  vi.clearAllMocks();
  Object.assign(permissions, {
    canCreate: true,
    canRead: true,
    canUpdate: true,
    canPublish: true,
    canDelete: true,
    canAuthor: true,
  });
  mockGet.mockRejectedValue({ status: 404 });
  mockPost.mockResolvedValue({ data: candidate() });
  mockDelete.mockResolvedValue({ data: null });
});

// The provenance panel

describe('the provenance panel', () => {
  it('renders nothing for a draft with no model run', () => {
    // An empty panel beside a wizard draft would imply a generation that recorded nothing.
    renderPanel(null);

    expect(screen.queryByTestId('view-provenance')).not.toBeInTheDocument();
  });

  it('says whether the document is the MODEL’s or the rules’', () => {
    renderPanel(provenance());
    expect(screen.getByTestId('view-provenance-outcome')).toHaveTextContent(
      'entities:VIEW_BUILDER.PROVENANCE.BY_MODEL'
    );

    renderPanel(provenance({ outcome: 'model-unavailable', usedModel: false }));
    expect(screen.getAllByTestId('view-provenance-outcome')[1]).toHaveTextContent(
      'entities:VIEW_BUILDER.PROVENANCE.BY_RULES'
    );
  });

  it('renders the platform’s observations as facts', () => {
    renderPanel(provenance());

    const facts = screen.getByTestId('view-provenance-facts');
    expect(facts).toHaveTextContent('catalog-sonnet');
    expect(facts).toHaveTextContent('1020');
    // The fingerprint is truncated: 64 characters of hash is noise, and the only use for it is
    // comparing two.
    expect(facts).toHaveTextContent('abcdef012345');
  });

  it('keeps the model’s CLAIMS in their own labelled section', () => {
    // Not one list of bullets: a confidence beside a measured finding count would read as a
    // measurement, and it is the model's self-report with nothing checking it.
    renderPanel(
      provenance({
        modelNotes: {
          confidence: 0.55,
          assumptions: ['no asset plane was described'],
          rationale: [{ target: 'bio', why: 'the type declares a description' }],
          openQuestions: ['should the gallery be first?'],
        },
      })
    );

    const claims = screen.getByTestId('view-provenance-claims');
    expect(claims).toHaveTextContent('entities:VIEW_BUILDER.PROVENANCE.CLAIMS_TITLE');
    // The caveat is on screen, not in a tooltip: an author who does not hover would read the
    // percentage as the platform's own estimate.
    expect(claims).toHaveTextContent('entities:VIEW_BUILDER.PROVENANCE.CLAIMS_CAVEAT');
    expect(screen.getByTestId('view-provenance-confidence')).toHaveTextContent(
      'entities:VIEW_BUILDER.PROVENANCE.CONFIDENCE:55'
    );
    expect(screen.getByTestId('view-provenance-rationale')).toHaveTextContent('bio');
    expect(screen.getByTestId('view-provenance-assumptions')).toHaveTextContent(
      'no asset plane was described'
    );
    expect(screen.getByTestId('view-provenance-questions')).toHaveTextContent(
      'should the gallery be first?'
    );
  });

  it('hides the claims section on a FALLBACK, where the notes describe a discarded document', () => {
    renderPanel(provenance({ outcome: 'fell-back-invalid', usedModel: false }));

    expect(screen.queryByTestId('view-provenance-claims')).not.toBeInTheDocument();
    // The observations still render: "the model could not produce a valid page" is exactly what
    // an author needs to read.
    expect(screen.getByTestId('view-provenance-outcome')).toBeInTheDocument();
  });

  it('names the findings the model could not fix', () => {
    renderPanel(
      provenance({
        outcome: 'fell-back-invalid',
        usedModel: false,
        residualFindings: [{ code: 'ENTITYVIEW-021', message: 'field nope is not on this type' }],
      })
    );

    expect(screen.getByTestId('view-provenance-findings')).toHaveTextContent('ENTITYVIEW-021');
  });
});

// The rebuild section

describe('the rebuild section', () => {
  it('offers the rebuild for a page with a re-runnable recipe', async () => {
    renderRebuild();

    expect(await screen.findByTestId('view-rebuild-start')).toBeInTheDocument();
    expect(screen.queryByTestId('view-rebuild-refused')).not.toBeInTheDocument();
  });

  it('WITHHOLDS the offer where the write path would refuse it', async () => {
    // A4-5: an offer is a claim about the write path. An author should not learn about a state by
    // pressing a button and reading a 409.
    renderRebuild({ rebuildRefusal: 'no-recipe' });

    expect(await screen.findByTestId('view-rebuild-refused')).toHaveTextContent(
      'entities:VIEW_BUILDER.REBUILD.REFUSED.NO_RECIPE'
    );
    expect(screen.queryByTestId('view-rebuild-start')).not.toBeInTheDocument();
  });

  it('does NOT read the candidate when the server has already refused the rebuild', async () => {
    // When `rebuildRefusal` is set no candidate can exist — the create route answers
    // ENTITYVIEW-042 — so the read is a guaranteed 404 on every panel open whose only possible
    // result is the `null` this branch ignores. Found on a deployment: it was the source of two
    // console errors per panel open.
    renderRebuild({ rebuildRefusal: 'no-recipe' });

    await screen.findByTestId('view-rebuild-refused');
    expect(mockGet).not.toHaveBeenCalled();
  });

  it('shows no spinner on a refused section', async () => {
    // The invariant is structural rather than a consequence of react-query reporting
    // `isLoading: false` for a disabled query — a refused section has no read to wait on.
    renderRebuild({ rebuildRefusal: 'no-recipe' });

    expect(await screen.findByTestId('view-rebuild-refused')).toBeInTheDocument();
    expect(screen.queryByTestId('view-rebuild-loading')).not.toBeInTheDocument();
  });

  it('STILL reads the candidate when no refusal is set', async () => {
    // The counterweight. Without it, a gate that disabled the read unconditionally would pass
    // every row above while no author could ever see a pending rebuild.
    renderRebuild({ rebuildRefusal: null });

    await waitFor(() =>
      expect(mockGet).toHaveBeenCalledWith('entity-views/person/rebuild', {
        suppressGlobalError: true,
      })
    );
  });

  it('points a template-sourced page at re-adopt rather than calling it a failure', async () => {
    renderRebuild({ rebuildRefusal: 'template' });

    expect(await screen.findByTestId('view-rebuild-refused')).toHaveTextContent(
      'entities:VIEW_BUILDER.REBUILD.REFUSED.TEMPLATE'
    );
  });

  it('posts to the rebuild route and does NOT invalidate the draft', async () => {
    const user = userEvent.setup();
    renderRebuild();

    await user.click(await screen.findByTestId('view-rebuild-start'));

    await waitFor(() =>
      expect(mockPost).toHaveBeenCalledWith('entity-views/person/rebuild', undefined)
    );
    // The draft is untouched by this request, so a refetch of it would put a spinner over the
    // author's own work at the moment they asked to look at an alternative.
    expect(mockGet).not.toHaveBeenCalledWith('entity-views/person');
  });

  it('renders the diff against the current draft once a candidate exists', async () => {
    mockGet.mockResolvedValue({ data: candidate() });
    renderRebuild();

    expect(await screen.findByTestId('view-rebuild-pending')).toHaveTextContent(
      'entities:VIEW_BUILDER.REBUILD.COMPARED_DRAFT'
    );
    const diff = screen.getByTestId('view-rebuild-diff');
    expect(diff).toHaveTextContent('sections.bio');
    // Every row says its change IN WORDS — the glyph is decoration.
    expect(diff).toHaveTextContent('entities:VIEW_BUILDER.LIST.DIFF.CHANGE.ADDED');
    expect(diff).toHaveTextContent('entities:VIEW_BUILDER.LIST.DIFF.KIND.SECTION');
  });

  it('says so and WITHHOLDS accept when the rebuild is identical', async () => {
    // "The schema moved and your page does not need to" is a real answer. An accept that changes
    // nothing would spend the author's decision for no outcome.
    mockGet.mockResolvedValue({
      data: candidate({ identical: true, diff: { entries: [], counts: {} } }),
    });
    renderRebuild();

    expect(await screen.findByTestId('view-rebuild-identical')).toBeInTheDocument();
    expect(screen.queryByTestId('view-rebuild-accept')).not.toBeInTheDocument();
    // Discard stays: the author can still clear it.
    expect(screen.getByTestId('view-rebuild-discard')).toBeInTheDocument();
  });

  it('distinguishes an ABSENT diff from an empty one', async () => {
    // Absent means the comparand is gone; empty means identical. Reporting the first as the
    // second would say "identical to a document that does not exist".
    mockGet.mockResolvedValue({ data: candidate({ diff: undefined, identical: false }) });
    renderRebuild();

    expect(await screen.findByTestId('view-rebuild-no-comparand')).toBeInTheDocument();
    // And it is still acceptable — the author can take it.
    expect(screen.getByTestId('view-rebuild-accept')).toBeInTheDocument();
  });

  it('sends the DRAFT’s revision with the accept', async () => {
    // The candidate has none. The row at risk is the draft this overwrites, and a candidate
    // generated before an editor save must not silently discard the save.
    const user = userEvent.setup();
    mockGet.mockResolvedValue({ data: candidate() });
    mockPost.mockResolvedValue({ data: { entityTypeId: 'person', revision: 4 } });
    renderRebuild({ draftRevision: 3 });

    await user.click(await screen.findByTestId('view-rebuild-accept'));

    await waitFor(() =>
      expect(mockPost).toHaveBeenCalledWith('entity-views/person/rebuild/accept', { revision: 3 })
    );
    expect(mockToast.success).toHaveBeenCalledWith('entities:VIEW_BUILDER.REBUILD.ACCEPTED');
  });

  it('sends a NULL revision when there is no draft to overwrite', async () => {
    const user = userEvent.setup();
    mockGet.mockResolvedValue({ data: candidate() });
    mockPost.mockResolvedValue({ data: { entityTypeId: 'person', revision: 1 } });
    renderRebuild({ draftRevision: null });

    await user.click(await screen.findByTestId('view-rebuild-accept'));

    await waitFor(() =>
      expect(mockPost).toHaveBeenCalledWith('entity-views/person/rebuild/accept', {
        revision: null,
      })
    );
  });

  it('names the server rule when the accept is refused', async () => {
    // The occ conflict is the one an author can act on: their draft moved since the candidate was
    // built, and re-reading is the remedy. A generic failure would hide it.
    const user = userEvent.setup();
    mockGet.mockResolvedValue({ data: candidate() });
    mockPost.mockRejectedValue({
      code: 'ENTITYVIEW-003',
      message: 'The draft moved since you read it',
    });
    renderRebuild();

    await user.click(await screen.findByTestId('view-rebuild-accept'));

    await waitFor(() => expect(mockToast.error).toHaveBeenCalled());
    expect(String(mockToast.error.mock.calls[0][0])).toContain('ENTITYVIEW-003');
  });

  it('discards the candidate and nothing else', async () => {
    const user = userEvent.setup();
    mockGet.mockResolvedValue({ data: candidate() });
    renderRebuild();

    await user.click(await screen.findByTestId('view-rebuild-discard'));

    await waitFor(() => expect(mockDelete).toHaveBeenCalledWith('entity-views/person/rebuild'));
    expect(mockToast.success).toHaveBeenCalledWith('entities:VIEW_BUILDER.REBUILD.DISCARDED');
  });

  it('withholds the offer from an author who cannot edit the draft it would replace', async () => {
    // The server refuses it, so offering it would produce a candidate they can only discard.
    permissions.canUpdate = false;
    renderRebuild({ draftRevision: 3 });

    expect(await screen.findByTestId('view-rebuild-forbidden')).toHaveTextContent(
      'entities:VIEW_BUILDER.REBUILD.NEEDS_UPDATE'
    );
    expect(screen.queryByTestId('view-rebuild-start')).not.toBeInTheDocument();
  });

  it('renders NOTHING for a principal without create, and makes no read', async () => {
    // All four routes require `entity-views:create`, so without it the GET 403s. An error state
    // on a section the author may not use at all is worse than the section not being there —
    // A4-5 applied to a panel rather than to a button.
    permissions.canCreate = false;
    renderRebuild();

    await waitFor(() => expect(screen.queryByTestId('view-rebuild')).not.toBeInTheDocument());
    expect(mockGet).not.toHaveBeenCalled();
  });

  it('STILL offers it when there is no draft, where :update is not needed', async () => {
    // The counterweight. Gating on :update unconditionally would lock out an author who may
    // create a view and has none open — the ordinary first-rebuild-after-publish case.
    permissions.canUpdate = false;
    renderRebuild({ draftRevision: null });

    expect(await screen.findByTestId('view-rebuild-start')).toBeInTheDocument();
    expect(screen.queryByTestId('view-rebuild-forbidden')).not.toBeInTheDocument();
  });
});
