/**
 * The drift section: four states, the two choices, and the running import.
 *
 * These rows are about what an admin is TOLD, because every wrong answer here is a wrong
 * answer that looks fine:
 *
 * - an unreadable release rendered as "nothing would change" (absent vs empty `diff`);
 * - a refusal rendered as a dead button instead of a sentence;
 * - a diff row that announces as punctuation because the glyph carried the meaning;
 * - a re-adopt that returns to a surface still showing the pre-import version.
 *
 * The i18n mock echoes keys, so each assertion names the key it expects rather than English
 * copy — a wording change must not read as a regression.
 */

import { beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';

const mockGet = vi.fn();
const mockPost = vi.fn();
const mockToast = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn() }));
const mockLogger = vi.hoisted(() => ({
  info: vi.fn(),
  warn: vi.fn(),
  error: vi.fn(),
  debug: vi.fn(),
}));

vi.mock('@/utils/logger', () => ({ logger: mockLogger }));
vi.mock('@/shared/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/shared/api')>();
  return {
    ...actual,
    api: {
      ...actual.api,
      get: (url: string) => mockGet(url),
      post: (url: string, body?: unknown) => mockPost(url, body),
    },
  };
});
vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, vars?: Record<string, unknown>) =>
      vars ? `${key}:${Object.values(vars).join(',')}` : key,
  }),
}));
vi.mock('@/shared/components/ui/primitives', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/shared/components/ui/primitives')>();
  return { ...actual, toast: mockToast };
});

import type { TemplateDiffResponse } from '../../api/templateDiff';
import { TemplateDriftSection } from '../TemplateDriftSection';

function response(overrides: Partial<TemplateDiffResponse> = {}): TemplateDiffResponse {
  return {
    entityTypeId: 'person',
    comparand: 'active',
    currency: {
      currency: 'update-available',
      plane: 'resource',
      entryId: 'person-entity-view',
      importedVersion: '1.0.0',
      newestVersion: '1.1.0',
    },
    reAdopt: {
      available: true,
      plane: 'resource',
      entryId: 'person-entity-view',
      version: '1.1.0',
    },
    hasDraft: false,
    diff: {
      entries: [
        {
          kind: 'section',
          change: 'added',
          path: 'sections.6',
          label: 'Awards',
          section: 'awards',
          theirs: 'stat-strip · 3 bindings',
        },
        {
          kind: 'option',
          change: 'removed',
          path: 'sections.2.density',
          label: 'density',
          section: 'gallery',
          mine: 'comfortable',
        },
      ],
      counts: { added: 1, removed: 1, changed: 0 },
    },
    ...overrides,
  };
}

function renderSection(
  data: TemplateDiffResponse | null,
  state: Partial<{ isLoading: boolean; isError: boolean }> = {}
) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  return render(
    <QueryClientProvider client={client}>
      <TemplateDriftSection
        entityTypeId="person"
        data={data}
        isLoading={state.isLoading ?? false}
        isError={state.isError ?? false}
      />
    </QueryClientProvider>
  );
}

beforeEach(() => {
  vi.clearAllMocks();
  mockGet.mockRejectedValue(new Error('no GET expected'));
  mockPost.mockRejectedValue(new Error('no POST expected'));
});

// What the section says

describe('the currency indicator', () => {
  it('renders the chip and both version numbers when an update exists', () => {
    renderSection(response());
    expect(
      screen.getByText('entities:VIEW_BUILDER.LIST.CURRENCY_CHIP.UPDATE_AVAILABLE')
    ).toBeInTheDocument();
    expect(
      screen.getByText('entities:VIEW_BUILDER.LIST.CURRENCY.VERSIONS:1.0.0,1.1.0')
    ).toBeInTheDocument();
  });

  it('says a deprecated source is deprecated and offers no re-adopt', () => {
    // A distinct indicator, disabled with an explanation, and NO false "update
    // available" — the chip and the sentence both have to be the deprecated ones.
    renderSection(
      response({
        currency: { currency: 'deprecated', plane: 'resource', entryId: 'person-entity-view' },
        reAdopt: { available: false, reasonKey: 'sourceDeprecated' },
        diff: undefined,
      })
    );
    expect(
      screen.getByText('entities:VIEW_BUILDER.LIST.CURRENCY_CHIP.DEPRECATED')
    ).toBeInTheDocument();
    expect(
      screen.getByText('entities:VIEW_BUILDER.LIST.READOPT.REASON.SOURCE_DEPRECATED')
    ).toBeInTheDocument();
    expect(screen.queryByText(/READOPT.ACTION/)).not.toBeInTheDocument();
    expect(
      screen.queryByText('entities:VIEW_BUILDER.LIST.CURRENCY_CHIP.UPDATE_AVAILABLE')
    ).not.toBeInTheDocument();
  });

  it('says a WITHDRAWN source is withdrawn, without naming a reason it must not', () => {
    // The other half, and the pair the vocabulary exists to keep apart: a retired
    // source may say why it is gone; every other reason is a visibility decision the
    // catalog refused to disclose, so the copy is deliberately different.
    renderSection(
      response({
        currency: { currency: 'unavailable', plane: 'resource', entryId: 'person-entity-view' },
        reAdopt: { available: false, reasonKey: 'sourceUnavailable' },
        diff: undefined,
      })
    );
    expect(
      screen.getByText('entities:VIEW_BUILDER.LIST.CURRENCY_CHIP.UNAVAILABLE')
    ).toBeInTheDocument();
    expect(
      screen.getByText('entities:VIEW_BUILDER.LIST.READOPT.REASON.SOURCE_UNAVAILABLE')
    ).toBeInTheDocument();
    expect(
      screen.queryByText('entities:VIEW_BUILDER.LIST.CURRENCY_CHIP.DEPRECATED')
    ).not.toBeInTheDocument();
  });

  it('renders the write-path refusals with their own explanations', () => {
    // These three exist because the read side used to offer a re-adopt the WRITE path
    // refuses: a platform seed (fenced to the installer), a release whose variables only
    // a person can supply, and a release whose body could not be read.
    for (const [reasonKey, expected] of [
      ['platformScopeSource', 'PLATFORM_SCOPE_SOURCE'],
      ['variablesRequired', 'VARIABLES_REQUIRED'],
      ['releaseUnreadable', 'RELEASE_UNREADABLE'],
    ] as const) {
      const { unmount } = renderSection(
        response({ reAdopt: { available: false, reasonKey }, diff: undefined })
      );
      expect(
        screen.getByText(`entities:VIEW_BUILDER.LIST.READOPT.REASON.${expected}`)
      ).toBeInTheDocument();
      expect(screen.queryByText(/READOPT.ACTION/)).not.toBeInTheDocument();
      unmount();
    }
  });

  it('reports a failed READ as unknown rather than as silence', () => {
    // A blank section on a view that does have a template reads as "nothing to update".
    renderSection(null, { isError: true });
    expect(screen.getByText('entities:VIEW_BUILDER.LIST.CURRENCY.UNKNOWN')).toBeInTheDocument();
  });

  it('survives a response with no currency block and says unknown', () => {
    // Found by the 3.7 suite: a response shaped like another route's threw a TypeError out
    // of this section and took the whole panel to the error boundary. A missing block is
    // indistinguishable from a failed read, so it gets the same answer — and the panel,
    // which is the tenant's only map of their views, still renders.
    renderSection({ entityTypeId: 'person', comparand: 'none', hasDraft: false } as never);
    expect(screen.getByTestId('template-drift')).toBeInTheDocument();
    expect(screen.getByText('entities:VIEW_BUILDER.LIST.CURRENCY.UNKNOWN')).toBeInTheDocument();
  });
});

describe('the diff', () => {
  it('renders one row per entry with the YOURS half where it exists', () => {
    renderSection(response());
    const entries = screen.getAllByTestId('template-diff-entry');
    expect(entries).toHaveLength(2);
    expect(screen.getByText('Awards')).toBeInTheDocument();
    expect(screen.getByText('stat-strip · 3 bindings')).toBeInTheDocument();
    expect(screen.getByText('comfortable')).toBeInTheDocument();
    expect(screen.getByText('entities:VIEW_BUILDER.LIST.DIFF.MINE')).toBeInTheDocument();
  });

  it('says the change in WORDS, not only in glyphs', () => {
    // "+ SECTION" announces as punctuation; the chip carries both words so the row has an
    // accessible name.
    renderSection(response());
    expect(
      screen.getByText(
        'entities:VIEW_BUILDER.LIST.DIFF.CHANGE_OF_KIND:entities:VIEW_BUILDER.LIST.DIFF.CHANGE.ADDED,entities:VIEW_BUILDER.LIST.DIFF.KIND.SECTION'
      )
    ).toBeInTheDocument();
  });

  it('hides the glyph from assistive technology', () => {
    // The word is the accessible name; the glyph is decoration. Without aria-hidden a
    // screen reader announces "plus" ahead of every row — and the rule the docblock cites
    // was unenforced until this row existed (removing the attribute kept the suite green).
    renderSection(response());
    const [firstRow] = screen.getAllByTestId('template-diff-entry');
    const glyph = firstRow.querySelector('span[aria-hidden="true"]');
    expect(glyph).not.toBeNull();
    expect(glyph?.textContent).toBe('+');
  });

  it('names which of the tenant documents was compared', () => {
    renderSection(
      response({ comparand: 'draft', reAdopt: { available: false, reasonKey: 'draftInProgress' } })
    );
    expect(screen.getByText('entities:VIEW_BUILDER.LIST.DIFF.COMPARAND.DRAFT')).toBeInTheDocument();
  });

  it('distinguishes an UNREADABLE release from two documents that agree', () => {
    // The bug this guards: rendering `diff: undefined` as an empty diff tells an admin
    // nothing would change while offering an import that changes something.
    renderSection(response({ diff: undefined }));
    expect(screen.getByText('entities:VIEW_BUILDER.LIST.DIFF.UNAVAILABLE')).toBeInTheDocument();
    expect(screen.queryByText('entities:VIEW_BUILDER.LIST.DIFF.IDENTICAL')).not.toBeInTheDocument();
    // The offer still stands — Templates named a newer release.
    expect(screen.getByText('entities:VIEW_BUILDER.LIST.READOPT.ACTION:1.1.0')).toBeInTheDocument();
  });

  it('says so when the release matches the tenant view exactly', () => {
    renderSection(
      response({ diff: { entries: [], counts: { added: 0, removed: 0, changed: 0 } } })
    );
    expect(screen.getByText('entities:VIEW_BUILDER.LIST.DIFF.IDENTICAL')).toBeInTheDocument();
  });

  it('still shows the diff when a draft is the only obstacle', () => {
    // Whether clearing the draft is worth it is exactly what the diff answers, so it is
    // rendered for the one refusal the admin can act on.
    renderSection(
      response({ hasDraft: true, reAdopt: { available: false, reasonKey: 'draftInProgress' } })
    );
    expect(screen.getAllByTestId('template-diff-entry')).toHaveLength(2);
    expect(
      screen.getByText('entities:VIEW_BUILDER.LIST.READOPT.REASON.DRAFT_IN_PROGRESS')
    ).toBeInTheDocument();
  });

  it('shows no diff for a refusal the admin cannot act on', () => {
    // "Already current" needs no comparison, and rendering one would invite the reader to
    // look for a difference that is not there.
    renderSection(
      response({
        currency: { currency: 'current', plane: 'resource', entryId: 'pev' },
        reAdopt: { available: false, reasonKey: 'alreadyCurrent' },
      })
    );
    expect(screen.queryAllByTestId('template-diff-entry')).toHaveLength(0);
    expect(
      screen.getByText('entities:VIEW_BUILDER.LIST.READOPT.REASON.ALREADY_CURRENT')
    ).toBeInTheDocument();
  });
});

// The two choices

describe('re-adopt', () => {
  it('submits the Templates import for the named release and polls the job', async () => {
    mockPost.mockResolvedValue({
      data: { jobId: 'job-1', state: 'in_progress', settled: false, counts: { failed: 0 } },
    });
    mockGet.mockResolvedValue({
      data: { jobId: 'job-1', state: 'in_progress', settled: false, counts: { failed: 0 } },
    });
    renderSection(response());

    await userEvent.click(screen.getByText('entities:VIEW_BUILDER.LIST.READOPT.ACTION:1.1.0'));

    await waitFor(() =>
      expect(mockPost).toHaveBeenCalledWith(
        'templates/resources/person-entity-view/releases/1.1.0/import',
        { variables: {} }
      )
    );
    // The write lands through Step Functions, so the section reports a RUNNING import
    // rather than returning to a surface that still shows the old version.
    expect(
      await screen.findByText('entities:VIEW_BUILDER.LIST.READOPT.RUNNING')
    ).toBeInTheDocument();
    expect(mockToast.success).toHaveBeenCalledWith('entities:VIEW_BUILDER.LIST.READOPT.STARTED');
  });

  it('submits the variable values the SERVER resolved, not an empty object', async () => {
    // The server resolved these from the release body and diffed against the substituted
    // document. Submitting `{}` for an archetype release fails substitution
    // (TEMPLATE-013) — after the job has been accepted.
    mockPost.mockResolvedValue({
      data: { jobId: 'job-9', state: 'in_progress', settled: false, counts: { failed: 0 } },
    });
    mockGet.mockResolvedValue({
      data: { jobId: 'job-9', state: 'in_progress', settled: false, counts: { failed: 0 } },
    });
    renderSection(
      response({
        reAdopt: {
          available: true,
          plane: 'resource',
          entryId: 'entity-view-archetype-media',
          version: '1.1.0',
          variables: { entity_type_id: 'artwork' },
        },
      })
    );

    await userEvent.click(screen.getByText('entities:VIEW_BUILDER.LIST.READOPT.ACTION:1.1.0'));

    await waitFor(() =>
      expect(mockPost).toHaveBeenCalledWith(
        'templates/resources/entity-view-archetype-media/releases/1.1.0/import',
        { variables: { entity_type_id: 'artwork' } }
      )
    );
  });

  it('offers NO control for an available decision with no coordinates', () => {
    // Otherwise the button renders as "Re-adopt v" (blank version) and its press can only
    // toast a failure — a live-looking dead affordance, the defect this feature has
    // shipped six times.
    renderSection(response({ reAdopt: { available: true }, diff: undefined }));
    expect(screen.queryByText(/READOPT.ACTION/)).not.toBeInTheDocument();
    expect(mockPost).not.toHaveBeenCalled();
  });

  it('refuses to submit a decision with no target even when asked directly', async () => {
    // The guard behind the surface: the hook is what talks to the network, so it holds
    // the line whether or not a caller remembered to disable the control.
    const { useReAdoptTemplate } = await import('../../api/templateDiff');
    let rejected = false;
    function Probe() {
      const hook = useReAdoptTemplate({ available: true });
      return (
        <button
          type="button"
          onClick={() => {
            hook.submit().catch(() => {
              rejected = true;
            });
          }}
        >
          probe
        </button>
      );
    }
    const client = new QueryClient({
      defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
    });
    render(
      <QueryClientProvider client={client}>
        <Probe />
      </QueryClientProvider>
    );
    await userEvent.click(screen.getByText('probe'));
    await waitFor(() => expect(rejected).toBe(true));
    expect(mockPost).not.toHaveBeenCalled();
  });

  it('reports a settled-with-failures import as needing a look, never as done', async () => {
    mockPost.mockResolvedValue({
      data: { jobId: 'job-2', state: 'partial_failed', settled: true, counts: { failed: 1 } },
    });
    mockGet.mockResolvedValue({
      data: { jobId: 'job-2', state: 'partial_failed', settled: true, counts: { failed: 1 } },
    });
    renderSection(response());

    await userEvent.click(screen.getByText('entities:VIEW_BUILDER.LIST.READOPT.ACTION:1.1.0'));

    expect(
      await screen.findByText('entities:VIEW_BUILDER.LIST.READOPT.CHECK_IMPORT')
    ).toBeInTheDocument();
    expect(screen.queryByText('entities:VIEW_BUILDER.LIST.READOPT.DONE')).not.toBeInTheDocument();
  });

  it('announces a clean import as done', async () => {
    mockPost.mockResolvedValue({
      data: { jobId: 'job-3', state: 'completed', settled: true, counts: { failed: 0 } },
    });
    mockGet.mockResolvedValue({
      data: { jobId: 'job-3', state: 'completed', settled: true, counts: { failed: 0 } },
    });
    renderSection(response());

    await userEvent.click(screen.getByText('entities:VIEW_BUILDER.LIST.READOPT.ACTION:1.1.0'));

    expect(await screen.findByText('entities:VIEW_BUILDER.LIST.READOPT.DONE')).toBeInTheDocument();
  });

  it('surfaces a submit failure instead of leaving the button silent', async () => {
    mockPost.mockRejectedValue(new Error('gateway said no'));
    renderSection(response());
    await userEvent.click(screen.getByText('entities:VIEW_BUILDER.LIST.READOPT.ACTION:1.1.0'));
    await waitFor(() =>
      expect(mockToast.error).toHaveBeenCalledWith('entities:VIEW_BUILDER.LIST.READOPT.FAILED')
    );
  });

  it('says the progress is UNKNOWN when the job read fails, never "importing…"', async () => {
    // The bug: `settled` stays false on an error, so `isPolling` stayed true and the
    // surface claimed an in-flight import forever — while the settlement-keyed refresh
    // never fired, so the row went on offering an update the import may have taken.
    mockPost.mockResolvedValue({
      data: { jobId: 'job-4', state: 'in_progress', settled: false, counts: { failed: 0 } },
    });
    mockGet.mockRejectedValue(new Error('job read failed'));
    renderSection(response());

    await userEvent.click(screen.getByText('entities:VIEW_BUILDER.LIST.READOPT.ACTION:1.1.0'));

    expect(
      await screen.findByText('entities:VIEW_BUILDER.LIST.READOPT.STATUS_UNKNOWN')
    ).toBeInTheDocument();
    expect(
      screen.queryByText('entities:VIEW_BUILDER.LIST.READOPT.RUNNING')
    ).not.toBeInTheDocument();
  });

  it('mounts the live region BEFORE there is anything to announce', () => {
    // A `role="status"` that enters the DOM in the same commit as its first content
    // announces nothing: assistive technology has to be observing the region already.
    renderSection(response());
    const region = screen.getByTestId('readopt-status');
    expect(region).toHaveAttribute('role', 'status');
    expect(region.textContent).toBe('');
  });

  it('refreshes the surface once the import SETTLES', async () => {
    // The half that completes it: without this the panel announces success beside
    // a row that still shows the pre-import version and still offers the update. Keyed on
    // settlement rather than success, because a partial import created rows too.
    mockPost.mockResolvedValue({
      data: { jobId: 'job-5', state: 'completed', settled: true, counts: { failed: 0 } },
    });
    mockGet.mockResolvedValue({
      data: { jobId: 'job-5', state: 'completed', settled: true, counts: { failed: 0 } },
    });
    const client = new QueryClient({
      defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
    });
    const invalidated: unknown[] = [];
    const original = client.invalidateQueries.bind(client);
    client.invalidateQueries = ((filters?: { queryKey?: unknown }) => {
      invalidated.push(filters?.queryKey);
      return original(filters as never);
    }) as typeof client.invalidateQueries;

    render(
      <QueryClientProvider client={client}>
        <TemplateDriftSection
          entityTypeId="person"
          data={response()}
          isLoading={false}
          isError={false}
        />
      </QueryClientProvider>
    );
    await userEvent.click(screen.getByText('entities:VIEW_BUILDER.LIST.READOPT.ACTION:1.1.0'));

    await waitFor(() => {
      const keys = invalidated.map((key) => JSON.stringify(key));
      expect(keys).toContain(JSON.stringify(['entity-views', 'overview']));
      expect(keys).toContain(JSON.stringify(['entity-views', 'template-diff', 'person']));
      expect(keys).toContain(JSON.stringify(['entity-views', 'resolve', 'person']));
    });
  });
});

describe('keep my version', () => {
  it('performs NO request and says what it did', async () => {
    renderSection(response());
    await userEvent.click(screen.getByText('entities:VIEW_BUILDER.LIST.READOPT.KEEP'));
    expect(screen.getByText('entities:VIEW_BUILDER.LIST.READOPT.KEPT')).toBeInTheDocument();
    expect(mockPost).not.toHaveBeenCalled();
    // The controls are withdrawn for this session — nothing on the server changed, and the
    // copy says so, so re-opening the panel offers the update again.
    expect(
      screen.queryByText('entities:VIEW_BUILDER.LIST.READOPT.ACTION:1.1.0')
    ).not.toBeInTheDocument();
  });
});
