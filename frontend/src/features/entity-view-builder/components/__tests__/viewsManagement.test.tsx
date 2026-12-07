/**
 * The management surface: the gate, the columns, the filters, and the panel.
 *
 * These rows are about WIRING — the half `viewsList.test.ts` cannot prove. That module owns
 * which chip a state earns; these own that the chip reaches the DOM, that the filter chips
 * actually filter, that selecting a row opens the panel on THAT row, and that a disabled
 * action carries its reason where a screen reader can find it.
 *
 * The i18n mock echoes keys, so every assertion below names the key it expects. That is
 * deliberate: asserting on English copy would make a wording change look like a regression,
 * and asserting on a key proves the surface reached for the right vocabulary.
 */

import { beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';

const mockGet = vi.fn();
const mockPost = vi.fn();
const mockDelete = vi.fn();
const mockToast = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn() }));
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
      get: (url: string) => mockGet(url),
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
vi.mock('@/i18n/i18n', () => ({ default: { t: (key: string) => key } }));
vi.mock('@/authorization/hooks', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/authorization/hooks')>();
  return { ...actual, useEntityViewPermissions: () => permissions };
});
vi.mock('@/shared/components/ui/primitives', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/shared/components/ui/primitives')>();
  return { ...actual, toast: mockToast };
});

import type { ViewOverviewItem } from '../../api/overview';
import { ViewsManagementRoute } from '../ViewsManagementRoute';

function item(overrides: Partial<ViewOverviewItem> = {}): ViewOverviewItem {
  return {
    entityTypeId: 'person',
    displayName: 'Person',
    typePresent: true,
    typeOrigin: 'system',
    status: 'published',
    consumersSee: 'this-view',
    version: 2,
    draftNextVersion: null,
    hasDraft: false,
    platformVersion: null,
    versionCount: 2,
    generationProvenance: 'blank',
    sourceTemplate: null,
    sourceVersion: null,
    sourceCurrency: 'unknown',
    flags: [],
    needsAttention: false,
    checkedAt: null,
    fieldSetResolved: true,
    wizardInProgress: false,
    wizardUpdatedAt: null,
    wizardUpdatedBy: null,
    ...overrides,
  };
}

function overview(items: ViewOverviewItem[]) {
  return { data: { items, count: items.length } };
}

/**
 * Wait for a text node and return a FRESHLY queried element.
 *
 * `findByText` resolves the node it saw during one `waitFor` tick, and the data grid's RAC
 * collection rebuilds its rows a beat after first paint — so the resolved node is detached
 * by the time an assertion or a click reaches it. Re-querying inside `waitFor` (and again
 * after it settles) is what makes these rows about the surface rather than about a race.
 */
async function seeText(text: string): Promise<HTMLElement> {
  await waitFor(() => expect(screen.getByText(text)).toBeInTheDocument());
  return screen.getByText(text);
}

const onEditView = vi.fn();
const onStartWizard = vi.fn();

function renderSurface() {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  return render(
    <QueryClientProvider client={client}>
      <ViewsManagementRoute onEditView={onEditView} onStartWizard={onStartWizard} />
    </QueryClientProvider>
  );
}

beforeEach(() => {
  vi.clearAllMocks();
  mockDelete.mockResolvedValue({ data: null });
  Object.assign(permissions, {
    canCreate: true,
    canRead: true,
    canUpdate: true,
    canPublish: true,
    canDelete: true,
    canAuthor: true,
  });
  mockGet.mockImplementation((url: string) => {
    if (url === 'entity-views/overview') return Promise.resolve(overview([item()]));
    // Opening the panel asks for currency + diff + the re-adopt decision. The
    // default answer here is the quiet one — locally authored, nothing to re-adopt — so the
    // panel rows below stay about what they were written to check.
    if (url.endsWith('/template-diff')) {
      return Promise.resolve({
        data: {
          entityTypeId: 'person',
          comparand: 'active',
          currency: { currency: 'none' },
          reAdopt: { available: false, reasonKey: 'noLineage' },
          hasDraft: false,
        },
      });
    }
    if (url.endsWith('/versions')) {
      return Promise.resolve({
        data: {
          entityTypeId: 'person',
          count: 2,
          items: [
            {
              version: 2,
              isCurrent: true,
              scope: 'tenant',
              schemaVersion: '1',
              createdAt: '2026-05-02T00:00:00Z',
              createdBy: 'a.reyes',
              editors: ['a.reyes'],
              generationProvenance: 'blank',
              sourceTemplate: null,
              sourceVersion: null,
            },
            {
              version: 1,
              isCurrent: false,
              scope: 'tenant',
              schemaVersion: '1',
              createdAt: '2026-04-18T00:00:00Z',
              createdBy: 'a.reyes',
              editors: ['a.reyes'],
              generationProvenance: 'template',
              sourceTemplate: 'person-template',
              sourceVersion: '1',
            },
          ],
        },
      });
    }
    return Promise.reject(new Error(`unexpected GET ${url}`));
  });
});

// The gate

describe('reachability', () => {
  it('refuses a MISSING GRANT with permission copy', async () => {
    permissions.canAuthor = false;
    renderSurface();
    expect(
      await screen.findByText('entities:VIEW_BUILDER.GATE.FORBIDDEN_TITLE')
    ).toBeInTheDocument();
  });

  it('does not even ASK the server when the grant is absent', async () => {
    // The server gate is the enforcement; this one exists so an unauthorized admin
    // sees an explanation rather than an error. Firing the request anyway would guarantee
    // a 403 in every such session's network log.
    permissions.canAuthor = false;
    renderSurface();
    await screen.findByTestId('views-refusal');
    expect(mockGet).not.toHaveBeenCalled();
  });
});

// The list

describe('the list', () => {
  it('renders one row per entity type with its status and resolution', async () => {
    mockGet.mockImplementation((url: string) =>
      url === 'entity-views/overview'
        ? Promise.resolve(
            overview([
              item({ entityTypeId: 'person', displayName: 'Person' }),
              item({
                entityTypeId: 'press_clipping',
                displayName: 'Press Clipping',
                status: 'none',
                version: null,
                versionCount: 0,
                consumersSee: 'generic-fallback',
              }),
            ])
          )
        : Promise.reject(new Error('unexpected'))
    );
    renderSurface();

    await seeText('Person');
    expect(screen.getByText('Press Clipping')).toBeInTheDocument();
    expect(screen.getByText('entities:VIEW_BUILDER.LIST.STATUS.PUBLISHED:2')).toBeInTheDocument();
    expect(screen.getByText('entities:VIEW_BUILDER.LIST.STATUS.NONE:')).toBeInTheDocument();
    // The floor row's truth: readers get the generic screen.
    expect(
      screen.getByText('entities:VIEW_BUILDER.LIST.RESOLUTION.GENERIC_FALLBACK')
    ).toBeInTheDocument();
  });

  it('shows a currency chip in the SOURCE cell for a row that has an answer', async () => {
    // The column once carried no currency at all (the value was unknowable),
    // so this is the row that proves the chip reaches the DOM — and the row below proves
    // the two uninformative values still do not.
    mockGet.mockImplementation((url: string) =>
      url === 'entity-views/overview'
        ? Promise.resolve(
            overview([
              item({
                sourceCurrency: 'update-available',
                sourceTemplate: 'person-entity-view',
                sourceVersion: '1.0.0',
                generationProvenance: 'template',
              }),
            ])
          )
        : Promise.reject(new Error('unexpected'))
    );
    renderSurface();

    await seeText('entities:VIEW_BUILDER.LIST.CURRENCY_CHIP.UPDATE_AVAILABLE');
  });

  it('shows NO currency chip for a failed read, and does not call the view tenant-authored', async () => {
    // Two halves of one defect. A per-row "unknown" during a Templates outage is a column
    // of noise, and `blank` provenance renders as "tenant-authored" — a confident claim
    // about a view that may well have come from a template, printed in the same row that
    // says the currency could not be read.
    mockGet.mockImplementation((url: string) =>
      url === 'entity-views/overview'
        ? Promise.resolve(
            overview([item({ sourceCurrency: 'unknown', generationProvenance: 'blank' })])
          )
        : Promise.reject(new Error('unexpected'))
    );
    renderSurface();

    await seeText('entities:VIEW_BUILDER.LIST.SOURCE.UNKNOWN');
    expect(
      screen.queryByText('entities:VIEW_BUILDER.LIST.CURRENCY_CHIP.UNKNOWN')
    ).not.toBeInTheDocument();
    expect(screen.queryByText('entities:VIEW_BUILDER.LIST.SOURCE.BLANK')).not.toBeInTheDocument();
  });

  it('shows a DRAFT chip beside the published one, not instead of it', async () => {
    // Two lifecycle facts with two versions. The published one is the headline because it
    // answers "what governs readers right now".
    mockGet.mockImplementation((url: string) =>
      url === 'entity-views/overview'
        ? Promise.resolve(
            overview([
              item({ status: 'published', version: 6, hasDraft: true, draftNextVersion: 7 }),
            ])
          )
        : Promise.reject(new Error('unexpected'))
    );
    renderSurface();

    await seeText('entities:VIEW_BUILDER.LIST.STATUS.PUBLISHED:6');
    expect(
      screen.getByText('entities:VIEW_BUILDER.LIST.STATUS.DRAFT_IN_PROGRESS:7')
    ).toBeInTheDocument();
  });

  it('renders a flag chip with its count', async () => {
    mockGet.mockImplementation((url: string) =>
      url === 'entity-views/overview'
        ? Promise.resolve(
            overview([
              item({
                needsAttention: true,
                checkedAt: '2026-08-14T00:00:00Z',
                flags: [
                  {
                    kind: 'stale-bindings',
                    severity: 'attention',
                    message: 'two bindings no longer resolve',
                    count: 2,
                  },
                ],
              }),
            ])
          )
        : Promise.reject(new Error('unexpected'))
    );
    renderSurface();

    await seeText('entities:VIEW_BUILDER.LIST.FLAG.STALE_BINDINGS:2');
  });

  it('renders a NEVER-CHECKED view with no flags rather than as clean', async () => {
    // The most misleading cell the surface could have. "No conclusions" and "checked, no
    // problems" are different facts, and only the panel spells out which.
    renderSurface();
    await seeText('Person');
    expect(screen.queryByText(/VIEW_BUILDER\.LIST\.FLAG\./)).not.toBeInTheDocument();
  });

  it('explains an empty tenant rather than showing an empty table', async () => {
    mockGet.mockImplementation(() => Promise.resolve(overview([])));
    renderSurface();
    // No entity TYPES is a different state from no views, and it needs the Schema Builder.
    await seeText('entities:VIEW_BUILDER.LIST.EMPTY_TITLE');
  });
});

// Filters

describe('filters', () => {
  const rows = [
    item({ entityTypeId: 'person', displayName: 'Person', status: 'published' }),
    item({
      entityTypeId: 'topic',
      displayName: 'Topic',
      status: 'archived',
      version: null,
      versionCount: 1,
      consumersSee: 'platform-default',
    }),
    item({
      entityTypeId: 'permit',
      displayName: 'Permit',
      needsAttention: true,
      checkedAt: '2026-08-14T00:00:00Z',
      flags: [{ kind: 'workflow-missing', severity: 'attention', message: 'gone', count: 1 }],
    }),
  ];

  beforeEach(() => {
    mockGet.mockImplementation((url: string) =>
      url === 'entity-views/overview'
        ? Promise.resolve(overview(rows))
        : Promise.reject(new Error('unexpected'))
    );
  });

  it('counts every filter against the WHOLE set, not the visible page', async () => {
    // The read is unpaginated precisely so "2 need attention" is a fact about the tenant.
    renderSurface();
    await seeText('Person');

    const group = screen.getByRole('group', { name: 'entities:VIEW_BUILDER.LIST.FILTER_ARIA' });
    expect(within(group).getByText('3')).toBeInTheDocument(); // all
  });

  it('narrows the list when a filter is chosen', async () => {
    const user = userEvent.setup();
    renderSurface();
    await seeText('Person');

    await user.click(screen.getByText('entities:VIEW_BUILDER.LIST.FILTER.NEEDS_ATTENTION'));

    await waitFor(() => expect(screen.queryByText('Person')).not.toBeInTheDocument());
    expect(screen.getByText('Permit')).toBeInTheDocument();
    expect(screen.queryByText('Topic')).not.toBeInTheDocument();
  });

  it('offers a way back when a filter empties the list', async () => {
    // A filter that hides everything and says nothing looks like a failed load.
    const user = userEvent.setup();
    mockGet.mockImplementation(() => Promise.resolve(overview([item({ status: 'published' })])));
    renderSurface();
    await seeText('Person');

    await user.click(screen.getByText('entities:VIEW_BUILDER.LIST.FILTER.ARCHIVED'));
    expect(await screen.findByTestId('views-filter-empty')).toBeInTheDocument();

    await user.click(screen.getByText('entities:VIEW_BUILDER.LIST.FILTER_CLEAR'));
    await seeText('Person');
  });
});

// The side panel

describe('the side panel', () => {
  async function openPanel(user: ReturnType<typeof userEvent.setup>, name = 'Person') {
    renderSurface();
    await user.click(await seeText(name));
    return screen.findByTestId('views-detail-panel');
  }

  it('opens on the row that was clicked', async () => {
    const user = userEvent.setup();
    mockGet.mockImplementation((url: string) =>
      url === 'entity-views/overview'
        ? Promise.resolve(
            overview([
              item({ entityTypeId: 'person', displayName: 'Person' }),
              item({ entityTypeId: 'topic', displayName: 'Topic' }),
            ])
          )
        : Promise.resolve({ data: { entityTypeId: 'topic', count: 0, items: [] } })
    );
    renderSurface();
    await user.click(await seeText('Topic'));

    const panel = await screen.findByTestId('views-detail-panel');
    expect(within(panel).getByText('Topic')).toBeInTheDocument();
  });

  it('says a view has NEVER been checked rather than calling it clean', async () => {
    const user = userEvent.setup();
    const panel = await openPanel(user);
    expect(
      within(panel).getByText('entities:VIEW_BUILDER.LIST.PANEL.NEVER_CHECKED')
    ).toBeInTheDocument();
    expect(
      within(panel).queryByText('entities:VIEW_BUILDER.LIST.PANEL.CLEAN')
    ).not.toBeInTheDocument();
  });

  it('distinguishes a CHECKED clean view from a never-checked one', async () => {
    const user = userEvent.setup();
    mockGet.mockImplementation((url: string) =>
      url === 'entity-views/overview'
        ? Promise.resolve(overview([item({ checkedAt: '2026-08-14T00:00:00Z' })]))
        : Promise.resolve({ data: { entityTypeId: 'person', count: 0, items: [] } })
    );
    const panel = await openPanel(user);

    await waitFor(() =>
      expect(within(panel).getByText('entities:VIEW_BUILDER.LIST.PANEL.CLEAN')).toBeInTheDocument()
    );
    expect(
      within(panel).queryByText('entities:VIEW_BUILDER.LIST.PANEL.NEVER_CHECKED')
    ).not.toBeInTheDocument();
  });

  it('renders the drift section rather than the old "currency unavailable" line', async () => {
    // The panel once could only state that currency was unknowable. The currency read exists now,
    // so the panel delegates the whole upstream conversation — chip, diff, re-adopt — to
    // TemplateDriftSection (whose own states are covered in templateDrift.test.tsx). What
    // matters here is the WIRING: the section is mounted and asks for this row's type.
    const user = userEvent.setup();
    const panel = await openPanel(user);
    await waitFor(() => expect(within(panel).getByTestId('template-drift')).toBeInTheDocument());
    expect(mockGet).toHaveBeenCalledWith('entity-views/person/template-diff');
    expect(
      within(panel).queryByText('entities:VIEW_BUILDER.LIST.CURRENCY.UNAVAILABLE')
    ).not.toBeInTheDocument();
  });

  it('renders version history and marks the CURRENT version from the server', async () => {
    const user = userEvent.setup();
    const panel = await openPanel(user);

    await waitFor(() =>
      expect(
        within(panel).getByText('entities:VIEW_BUILDER.LIST.PANEL.CURRENT')
      ).toBeInTheDocument()
    );
    // v1 is not current, so it gets a rollback control.
    expect(
      within(panel).getByText('entities:VIEW_BUILDER.LIST.PANEL.ROLL_BACK')
    ).toBeInTheDocument();
  });

  it('does not ASK for history on a type that has none', async () => {
    const user = userEvent.setup();
    mockGet.mockImplementation((url: string) =>
      url === 'entity-views/overview'
        ? Promise.resolve(
            overview([item({ status: 'draft', version: null, versionCount: 0, hasDraft: true })])
          )
        : Promise.reject(new Error(`should not fetch ${url}`))
    );
    renderSurface();
    await user.click(await seeText('Person'));
    const panel = await screen.findByTestId('views-detail-panel');

    expect(
      within(panel).getByText('entities:VIEW_BUILDER.LIST.PANEL.NO_HISTORY')
    ).toBeInTheDocument();
    expect(mockGet).not.toHaveBeenCalledWith(expect.stringContaining('/versions'));
  });

  it('archives through the server and reports what changed for READERS', async () => {
    const user = userEvent.setup();
    mockPost.mockResolvedValue({ data: { entityTypeId: 'person' } });
    const panel = await openPanel(user);

    await user.click(within(panel).getByText('entities:VIEW_BUILDER.LIST.PANEL.ARCHIVE'));

    await waitFor(() => expect(mockPost).toHaveBeenCalledWith('entity-views/person/archive', {}));
    // The toast names the CONSEQUENCE (immediate re-resolution), not the verb.
    expect(mockToast.success).toHaveBeenCalledWith(
      'entities:VIEW_BUILDER.LIST.TOAST.ARCHIVED:Person'
    );
  });

  it('rolls back to the version the operator picked', async () => {
    const user = userEvent.setup();
    mockPost.mockResolvedValue({ data: { entityTypeId: 'person', version: 1 } });
    const panel = await openPanel(user);

    await waitFor(() =>
      expect(
        within(panel).getByText('entities:VIEW_BUILDER.LIST.PANEL.ROLL_BACK')
      ).toBeInTheDocument()
    );
    await user.click(within(panel).getByText('entities:VIEW_BUILDER.LIST.PANEL.ROLL_BACK'));

    await waitFor(() =>
      expect(mockPost).toHaveBeenCalledWith('entity-views/person/rollback', { version: 1 })
    );
  });

  it('disables archive WITH ITS REASON when nothing is published', async () => {
    // A disabled control that does not say why reads as broken. This feature has shipped
    // that six times.
    const user = userEvent.setup();
    mockGet.mockImplementation((url: string) =>
      url === 'entity-views/overview'
        ? Promise.resolve(
            overview([item({ status: 'draft', version: null, versionCount: 0, hasDraft: true })])
          )
        : Promise.resolve({ data: { entityTypeId: 'person', count: 0, items: [] } })
    );
    renderSurface();
    await user.click(await seeText('Person'));
    const panel = await screen.findByTestId('views-detail-panel');

    const archive = within(panel).getByRole('button', {
      name: 'entities:VIEW_BUILDER.LIST.PANEL.ARCHIVE',
    });
    expect(archive).toBeDisabled();
    expect(
      within(panel).getByText('entities:VIEW_BUILDER.LIST.DISABLED.NOTHING_PUBLISHED')
    ).toBeInTheDocument();
  });

  it('states the delete rule rather than offering a control that would fail', async () => {
    // There is no hard-delete route for a view. A published row explains that history and
    // lineage are kept instead of showing a button with nowhere to go.
    const user = userEvent.setup();
    const panel = await openPanel(user);
    expect(
      within(panel).getByText('entities:VIEW_BUILDER.LIST.DISABLED.PUBLISHED_NOT_DELETABLE')
    ).toBeInTheDocument();
  });

  it('routes edit through the ROUTE rather than navigating itself', async () => {
    const user = userEvent.setup();
    const panel = await openPanel(user);
    await user.click(within(panel).getByText('entities:VIEW_BUILDER.LIST.PANEL.EDIT'));
    expect(onEditView).toHaveBeenCalledWith('person');
  });

  it('explains a DRAFT sitting over a platform default', async () => {
    // Three ways to land on `platform-default` — never had one, archived one, drafting one —
    // and each is a different thing to tell an admin. The drafting case was missing and
    // printed "this tenant has no view of its own" on a type that had an unpublished draft.
    // Observed on a live account.
    const user = userEvent.setup();
    mockGet.mockImplementation((url: string) =>
      url === 'entity-views/overview'
        ? Promise.resolve(
            overview([
              item({
                status: 'draft',
                version: null,
                draftNextVersion: 1,
                hasDraft: true,
                versionCount: 0,
                platformVersion: 1,
                consumersSee: 'platform-default',
              }),
            ])
          )
        : Promise.resolve({ data: { entityTypeId: 'person', count: 0, items: [] } })
    );
    const panel = await openPanel(user);

    await waitFor(() =>
      expect(
        within(panel).getByText(
          'entities:VIEW_BUILDER.LIST.PANEL.RESOLUTION_NOTE.DRAFT_OVER_PLATFORM'
        )
      ).toBeInTheDocument()
    );
    expect(
      within(panel).queryByText('entities:VIEW_BUILDER.LIST.PANEL.RESOLUTION_NOTE.PLATFORM')
    ).not.toBeInTheDocument();
  });

  it('does not claim "only one published version" when there are NONE', async () => {
    const user = userEvent.setup();
    mockGet.mockImplementation((url: string) =>
      url === 'entity-views/overview'
        ? Promise.resolve(
            overview([item({ status: 'draft', version: null, hasDraft: true, versionCount: 0 })])
          )
        : Promise.resolve({ data: { entityTypeId: 'person', count: 0, items: [] } })
    );
    const panel = await openPanel(user);

    await waitFor(() =>
      expect(
        within(panel).getByText('entities:VIEW_BUILDER.LIST.PANEL.NO_HISTORY')
      ).toBeInTheDocument()
    );
    expect(
      within(panel).queryByText('entities:VIEW_BUILDER.LIST.DISABLED.NO_HISTORY')
    ).not.toBeInTheDocument();
  });

  it('explains an ARCHIVED view resolving to the platform default', async () => {
    // The pair, not either half: "archived" and "readers get the platform page" need one
    // sentence between them, which is the mismatch the two columns exist to show.
    const user = userEvent.setup();
    mockGet.mockImplementation((url: string) =>
      url === 'entity-views/overview'
        ? Promise.resolve(
            overview([
              item({
                status: 'archived',
                version: null,
                versionCount: 1,
                consumersSee: 'platform-default',
              }),
            ])
          )
        : Promise.resolve({ data: { entityTypeId: 'person', count: 1, items: [] } })
    );
    renderSurface();
    await user.click(await seeText('Person'));
    const panel = await screen.findByTestId('views-detail-panel');

    expect(
      within(panel).getByText(
        'entities:VIEW_BUILDER.LIST.PANEL.RESOLUTION_NOTE.ARCHIVED_TO_PLATFORM'
      )
    ).toBeInTheDocument();
  });
});

// The wizard's presence on this surface

describe('an in-progress wizard', () => {
  async function openPanelFor(
    user: ReturnType<typeof userEvent.setup>,
    overrides: Partial<ViewOverviewItem>
  ) {
    mockGet.mockImplementation((url: string) =>
      url === 'entity-views/overview'
        ? Promise.resolve(overview([item(overrides)]))
        : Promise.resolve({ data: { entityTypeId: 'person', count: 0, items: [] } })
    );
    renderSurface();
    await user.click(await seeText('Person'));
    return screen.findByTestId('views-detail-panel');
  }

  it('wears a chip in the flags cell when answers are saved', async () => {
    // A first-class boolean rather than a synthesized flag: `flags` carries the drift
    // plane's stored conclusions verbatim, and a second producer of that list is the exact
    // failure designed against.
    mockGet.mockImplementation((url: string) =>
      url === 'entity-views/overview'
        ? Promise.resolve(
            overview([
              item({
                status: 'none',
                version: null,
                versionCount: 0,
                wizardInProgress: true,
                wizardUpdatedBy: 'sam@example.com',
                wizardUpdatedAt: '2026-08-14T10:00:00Z',
              }),
            ])
          )
        : Promise.resolve({ data: { entityTypeId: 'person', count: 0, items: [] } })
    );
    renderSurface();
    expect(await seeText('entities:VIEW_BUILDER.LIST.FLAG.WIZARD_IN_PROGRESS')).toBeInTheDocument();
  });

  it('wears NO chip when there are no saved answers', async () => {
    renderSurface();
    await seeText('Person');
    expect(
      screen.queryByText('entities:VIEW_BUILDER.LIST.FLAG.WIZARD_IN_PROGRESS')
    ).not.toBeInTheDocument();
  });

  it('offers the wizard entry point on a type with no view of its own', async () => {
    const user = userEvent.setup();
    const panel = await openPanelFor(user, { status: 'none', version: null, versionCount: 0 });

    const start = within(panel).getByTestId('views-panel-start-wizard');
    expect(start).not.toBeDisabled();
    await user.click(start);
    expect(onStartWizard).toHaveBeenCalledWith('person');
  });

  it('explains rather than offers on a type that already has a view', async () => {
    // A disabled control owes a reason — this feature has shipped a live-looking dead
    // affordance six times, and the cure each time was the same.
    const user = userEvent.setup();
    const panel = await openPanelFor(user, { status: 'published', version: 2 });

    expect(within(panel).getByTestId('views-panel-start-wizard')).toBeDisabled();
    expect(
      within(panel).getByText('entities:VIEW_BUILDER.LIST.DISABLED.ALREADY_EXISTS')
    ).toBeInTheDocument();
  });

  it('offers resume and discard only when there are saved answers', async () => {
    const user = userEvent.setup();
    const withoutAnswers = await openPanelFor(user, {
      status: 'none',
      version: null,
      versionCount: 0,
    });
    expect(within(withoutAnswers).getByTestId('views-panel-resume-wizard')).toBeDisabled();
    expect(within(withoutAnswers).getByTestId('views-panel-discard-wizard')).toBeDisabled();
  });

  it('offers resume even on a type that already has a view', async () => {
    // `create` is disabled there and that is right for a fresh start, but saved answers are
    // work the author already did. Hiding resume would leave a row wearing the chip with
    // nothing to click.
    const user = userEvent.setup();
    const panel = await openPanelFor(user, {
      status: 'published',
      version: 2,
      wizardInProgress: true,
      wizardUpdatedBy: 'sam@example.com',
      wizardUpdatedAt: '2026-08-14T10:00:00Z',
    });

    expect(within(panel).getByTestId('views-panel-start-wizard')).toBeDisabled();
    const resume = within(panel).getByTestId('views-panel-resume-wizard');
    expect(resume).not.toBeDisabled();
    await user.click(resume);
    expect(onStartWizard).toHaveBeenCalledWith('person');
  });

  it('names who left the saved answers and when', async () => {
    const user = userEvent.setup();
    const panel = await openPanelFor(user, {
      status: 'none',
      version: null,
      versionCount: 0,
      wizardInProgress: true,
      wizardUpdatedBy: 'sam@example.com',
      wizardUpdatedAt: '2026-08-14T10:00:00Z',
    });
    expect(
      within(panel).getByText('entities:VIEW_BUILDER.LIST.PANEL.WIZARD_SAVED', { exact: false })
    ).toBeInTheDocument();
  });

  it('discards saved answers from the panel with only the create grant', async () => {
    // The server gates the DELETE on `entity-views:create` for the same reason: the WIZARD
    // row holds answers, so abandoning one destroys no view, no version and no draft.
    Object.assign(permissions, { canDelete: false, canCreate: true });
    const user = userEvent.setup();
    const panel = await openPanelFor(user, {
      status: 'none',
      version: null,
      versionCount: 0,
      wizardInProgress: true,
    });

    const discard = within(panel).getByTestId('views-panel-discard-wizard');
    expect(discard).not.toBeDisabled();
    await user.click(discard);
    await waitFor(() => expect(mockDelete).toHaveBeenCalledWith('entity-views/person/wizard'));
  });
});
