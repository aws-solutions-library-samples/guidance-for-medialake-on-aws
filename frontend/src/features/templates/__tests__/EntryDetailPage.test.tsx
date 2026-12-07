/**
 * The entry detail surface.
 *
 * The assertions that matter are the ones a refactor can silently break:
 *
 * * **focus lands on the heading** — otherwise a keyboard user arrives
 *   at the top of the app shell with no idea what page they are on;
 * * **the eligibility block is rendered, not recomputed** — the test feeds
 *   a `blocked` decision whose *inputs* look eligible, so a client-side
 *   re-derivation would disagree and fail;
 * * **declared range and resolved version are both shown** — with only the
 *   resolved version a reader cannot tell a pin from a range.
 */
import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const TRANSLATIONS: Record<string, string> = {
  'common:STATUS.LOADING': 'Loading',
  'templates:BREADCRUMBS.LABEL': 'Breadcrumb',
  'templates:BREADCRUMBS.WORKFLOWS': 'Workflows',
  'templates:CATALOG.TITLE': 'Templates',
  'templates:CATALOG.DOC_TYPE.PACKAGE': 'Package',
  'templates:CATALOG.DOC_TYPE.RESOURCE': 'Resource',
  'templates:CATALOG.NONE': 'none',
  'templates:DETAIL.RELEASE_LABEL': 'Release',
  'templates:DETAIL.NO_RELEASES': 'This entry has no published release yet.',
  'templates:DETAIL.RESOURCES': 'What this creates',
  'templates:DETAIL.VARIABLES': 'Variables',
  'templates:DETAIL.BINDINGS': 'Required integrations',
  'templates:DETAIL.NO_VARIABLES': 'This entry declares no variables.',
  'templates:DETAIL.NO_BINDINGS': 'This entry needs no integration bindings.',
  'templates:DETAIL.SINGLE_RESOURCE': 'This entry creates a single resource.',
  'templates:DETAIL.REQUIRED': 'Required',
  'templates:DETAIL.OPTIONAL': 'Optional',
  'templates:DETAIL.REQUIRES': 'Requires',
  'templates:DETAIL.DEFAULT': 'Default:',
  'templates:DETAIL.PUBLISHED_AT': 'Published',
  'templates:DETAIL.SOURCE_COMMIT': 'Commit',
  'templates:DETAIL.CHECKSUM': 'Checksum',
  'templates:DETAIL.COLUMNS.RESOURCE': 'Resource',
  'templates:DETAIL.COLUMNS.KIND': 'Kind',
  'templates:DETAIL.COLUMNS.DECLARED_RANGE': 'Declared range',
  'templates:DETAIL.COLUMNS.RESOLVED_VERSION': 'Resolved version',
  'templates:DETAIL.RESOURCE_COUNT': '{{amount}} planned',
  'templates:DETAIL.VARIABLE_COUNT': '{{amount}} declared',
  'templates:ELIGIBILITY.ELIGIBLE_TITLE': 'Eligible for import',
  'templates:ELIGIBILITY.ELIGIBLE_BODY': 'Nothing blocks an import.',
  'templates:ELIGIBILITY.BLOCKED_TITLE': 'Cannot be imported here — {{gate}}',
  'templates:ELIGIBILITY.GATE.REGION': 'Region',
  'templates:DETAIL.IMPORTED.SUMMARY': 'You already run {{count}} resource(s) in {{destinations}}.',
  'templates:DETAIL.IMPORTED.VIEW_JOB': 'View the import that created them',
  'templates:DETAIL.IMPORTED.LAST_IMPORTED': 'Last imported',
  'templates:DETAIL.IMPORT_CTA': 'Import {{version}}',
};

const mockT = (key: string, options?: Record<string, unknown>) => {
  const raw = TRANSLATIONS[key] ?? (options?.defaultValue as string) ?? key;
  return raw.replace(/\{\{(\w+)\}\}/g, (_m, name: string) => String(options?.[name] ?? ''));
};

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
vi.mock('@/hooks/useI18n', () => ({
  useI18n: () => ({
    t: mockT,
    i18n: { language: 'en', dir: () => 'ltr', changeLanguage: vi.fn() },
    currentLanguage: 'en',
    changeLanguage: vi.fn(),
    isRTL: false,
    ready: true,
  }),
}));

// The breadcrumb uses a router Link; the page under test is not mounted in a
// router, so the link renders as a plain anchor.
const navigateMock = vi.fn();
vi.mock('@tanstack/react-router', () => ({
  useNavigate: () => navigateMock,
  Link: ({
    children,
    to,
    params,
  }: {
    children: React.ReactNode;
    to: string;
    params?: Record<string, string>;
  }) => {
    // Interpolate `params` the way the router would, so a test can assert *where* a
    // link points rather than only that one exists.
    const href = Object.entries(params ?? {}).reduce(
      (path, [key, value]) => path.replace(`$${key}`, value),
      to
    );
    return <a href={href}>{children}</a>;
  },
}));

// Deterministic date formatting: the page must route timestamps through the
// locale-aware helper, and the marker proves which strings did.
vi.mock('@/shared/utils', () => ({
  formatDateTime: (value: unknown) => (value ? `fmt:${String(value)}` : ''),
  formatReleaseDate: (value: unknown) => (value ? `day:${String(value)}` : ''),
}));

const entryQuery = vi.fn();
const releaseQuery = vi.fn();

beforeEach(() => {
  navigateMock.mockClear();
});

vi.mock('../api', () => ({
  useEntryDetail: () => entryQuery(),
  useReleaseDetail: () => releaseQuery(),
}));

import { EntryDetailPage } from '../EntryDetailPage';
import type { EntryDetail, ReleaseDetail } from '../types';

function entry(over: Partial<EntryDetail> = {}): EntryDetail {
  return {
    name: 'Sports Review Suite',
    description: 'Reviews sports assets.',
    packageId: 'sports-review-suite',
    latestReleaseVersion: '1.2.0',
    publicationState: 'published',
    availabilityState: 'active',
    eligibility: { importable: true, outcome: 'allow', gate: null, reason: '' },
    releases: [
      { version: '1.2.0', releasedAt: '2026-07-01T00:00:00Z', publicationState: 'published' },
      { version: '1.1.0', releasedAt: '2026-06-01T00:00:00Z', publicationState: 'published' },
    ],
    ...over,
  };
}

function release(over: Partial<ReleaseDetail> = {}): ReleaseDetail {
  return {
    packageId: 'sports-review-suite',
    packageReleaseVersion: '1.2.0',
    resolvedResources: [
      {
        resourceLogicalId: 'prompt.review.system',
        kind: 'prompt',
        standaloneResourceId: 'review-system-prompt',
        resourceVersion: '3.1.2',
        declaredVersionRange: '^3.1.0',
      },
    ],
    dependencyEdges: [
      { from: 'prompt.review.system', to: 'schema.review.output', type: 'references' },
    ],
    variables: [
      { name: 'pipeline_name', type: 'string', required: true, description: 'Name to create' },
    ],
    nodeRequirements: [
      {
        logicalNodeRef: 'pipeline.review.main:nodes.notify_slack',
        nodeType: 'slack-message',
        versionRange: '^2.4.1',
        integrationBindings: [
          { ref: 'slack.primary', provider: 'slack', requiredScopes: ['chat:write'] },
        ],
      },
    ],
    requiredIntegrations: ['slack'],
    sourceCommitSha: 'deadbeef',
    releasedAt: '2026-07-01T00:00:00Z',
    manifestChecksumSha256: 'abc123',
    eligibility: { importable: true, outcome: 'allow', gate: null, reason: '' },
    ...over,
  };
}

function mount(entryData = entry(), releaseData: ReleaseDetail | undefined = release()) {
  entryQuery.mockReturnValue({ data: entryData, isLoading: false, isError: false });
  releaseQuery.mockReturnValue({ data: releaseData, isLoading: false, isError: false });
  return render(<EntryDetailPage plane="package" entryId="sports-review-suite" />);
}

describe('arrival', () => {
  it('moves focus to the page heading', async () => {
    mount();
    const heading = screen.getByRole('heading', { level: 1, name: 'Sports Review Suite' });
    await waitFor(() => expect(heading).toHaveFocus());
  });

  it('keeps the heading out of the tab order while still focusable', () => {
    mount();
    expect(screen.getByRole('heading', { level: 1 })).toHaveAttribute('tabindex', '-1');
  });

  it('renders a labelled breadcrumb trail marking the current page', () => {
    mount();
    const trail = screen.getByRole('navigation', { name: 'Breadcrumb' });
    expect(within(trail).getByText('Sports Review Suite')).toHaveAttribute('aria-current', 'page');
  });
});

describe('eligibility comes from the server', () => {
  it('renders a block the client could not have derived', () => {
    // Nothing in this entry's own fields says "blocked" — only the server's
    // decision does. A client-side re-derivation would contradict it.
    mount(
      entry({
        eligibility: {
          importable: false,
          outcome: 'blocked',
          gate: 'region',
          reason: "region 'us-east-1' is not in ['eu-west-1']",
        },
      }),
      release({
        eligibility: {
          importable: false,
          outcome: 'blocked',
          gate: 'region',
          reason: "region 'us-east-1' is not in ['eu-west-1']",
        },
      })
    );

    expect(screen.getByText('Cannot be imported here — Region')).toBeInTheDocument();
    // The server's specifics, verbatim — that is what makes it actionable.
    expect(screen.getByText("region 'us-east-1' is not in ['eu-west-1']")).toBeInTheDocument();
  });

  it('prefers the selected release’s decision over the entry’s', () => {
    // A newer release can require a newer platform than the entry as a whole.
    mount(
      entry(),
      release({
        eligibility: {
          importable: false,
          outcome: 'blocked',
          gate: 'region',
          reason: 'release-specific block',
        },
      })
    );
    expect(screen.getByText('release-specific block')).toBeInTheDocument();
  });

  it('says so plainly when nothing blocks', () => {
    mount();
    expect(screen.getByText('Eligible for import')).toBeInTheDocument();
  });
});

describe('what the entry creates', () => {
  it('shows the declared range beside the resolved version', () => {
    mount();
    expect(screen.getByText('^3.1.0')).toBeInTheDocument();
    expect(screen.getByText('3.1.2')).toBeInTheDocument();
  });

  it('attaches dependency relationships to the resource that declares them', () => {
    mount();
    expect(screen.getByText('schema.review.output')).toBeInTheDocument();
  });

  it('lists declared variables with their requiredness', () => {
    mount();
    expect(screen.getByText('pipeline_name')).toBeInTheDocument();
    expect(screen.getByText('Required')).toBeInTheDocument();
  });

  it('lists binding requirements per node', () => {
    mount();
    expect(screen.getByText('pipeline.review.main:nodes.notify_slack')).toBeInTheDocument();
    expect(screen.getByText('slack.primary', { exact: false })).toBeInTheDocument();
  });

  it('shows the full provenance triple, with the date localized', () => {
    mount();
    expect(screen.getByText('deadbeef')).toBeInTheDocument();
    // Localized through the shared helper, never raw ISO.
    expect(screen.getByText('day:2026-07-01T00:00:00Z')).toBeInTheDocument();
    expect(screen.queryByText('2026-07-01T00:00:00Z')).not.toBeInTheDocument();
    expect(screen.getByText('abc123')).toBeInTheDocument();
  });
});

describe('mono discipline', () => {
  it('sets identifiers, versions and variable names in mono', () => {
    const { container } = mount();
    const mono = [...container.querySelectorAll('.font-mono')].map((el) => el.textContent);
    expect(mono).toContain('prompt.review.system');
    expect(mono).toContain('^3.1.0');
    expect(mono).toContain('3.1.2');
    expect(mono).toContain('pipeline_name');
    expect(mono).toContain('deadbeef');
  });

  it('does not set the entry name or its description in mono', () => {
    const { container } = mount();
    const mono = [...container.querySelectorAll('.font-mono')].map((el) => el.textContent);
    expect(mono).not.toContain('Sports Review Suite');
    expect(mono).not.toContain('Reviews sports assets.');
  });
});

describe('entries with nothing to show', () => {
  it('states the single-resource case rather than an empty table', () => {
    mount(entry(), release({ resolvedResources: [] }));
    expect(screen.getByText('This entry creates a single resource.')).toBeInTheDocument();
  });

  it('says an entry declares no variables and needs no bindings', () => {
    mount(entry(), release({ variables: [], nodeRequirements: [], requiredIntegrations: [] }));
    expect(screen.getByText('This entry declares no variables.')).toBeInTheDocument();
    expect(screen.getByText('This entry needs no integration bindings.')).toBeInTheDocument();
  });

  it('says an entry has no published release', () => {
    mount(entry({ releases: [] }), undefined);
    expect(screen.getByText('This entry has no published release yet.')).toBeInTheDocument();
  });
});

describe('the path to already-imported resources', () => {
  const imported = {
    imported: true,
    liveResourceCount: 2,
    destinations: ['pipelines'],
    lastJobId: 'job-42',
    lastVersion: '1.2.0',
    lastImportedAt: '2026-07-20T00:00:00Z',
    firstImportedAt: '2026-07-01T00:00:00Z',
  };

  it('links to the import job rather than to a synthesized destination url', () => {
    // The job page enumerates every resource it created *and* stays right when one is
    // deleted. A link built here from a runtime id would 404 silently once the tenant
    // removed the pipeline — precisely the state this section exists to explain.
    mount(entry({ importedEntry: imported }));
    const link = screen.getByRole('link', { name: 'View the import that created them' });
    expect(link).toHaveAttribute('href', '/workflows/templates/imports/job-42');
  });

  it('names how many resources are live and where they live', () => {
    mount(entry({ importedEntry: imported }));
    expect(screen.getByText('You already run 2 resource(s) in pipelines.')).toBeInTheDocument();
  });

  it('offers no path when the record exists but nothing is live', () => {
    // The resources were deleted in their destination. Offering a path to
    // nothing is worse than offering none.
    mount(entry({ importedEntry: { ...imported, imported: false, liveResourceCount: 0 } }));
    expect(
      screen.queryByRole('link', { name: 'View the import that created them' })
    ).not.toBeInTheDocument();
  });

  it('renders nothing at all for an entry the tenant never imported', () => {
    mount(entry());
    expect(screen.queryByText(/You already run/)).not.toBeInTheDocument();
  });

  it('localizes the import timestamp — a date is prose, not an identifier', () => {
    const { container } = mount(entry({ importedEntry: imported }));
    expect(screen.getByText('fmt:2026-07-20T00:00:00Z')).toBeInTheDocument();
    // Not mono: dates read as prose in the user's locale.
    const mono = [...container.querySelectorAll('.font-mono')].map((el) => el.textContent);
    expect(mono).not.toContain('2026-07-20T00:00:00Z');
    expect(mono).not.toContain('fmt:2026-07-20T00:00:00Z');
  });
});

describe('the path into an import', () => {
  it('offers the import CTA for the selected release when eligible', () => {
    mount();
    const cta = screen.getByRole('button', { name: 'Import 1.2.0' });
    expect(cta).toBeInTheDocument();
  });

  it('navigates to the import address carrying plane and version', async () => {
    mount();
    await userEvent.click(screen.getByRole('button', { name: 'Import 1.2.0' }));
    expect(navigateMock).toHaveBeenCalledWith(
      expect.objectContaining({
        to: '/workflows/templates/$entryId/import',
        params: { entryId: 'sports-review-suite' },
        search: { plane: 'package', version: '1.2.0' },
      })
    );
  });

  it('withholds the CTA when the server said not importable — no disabled button', () => {
    // The banner explains why; a greyed button would be a second, mute copy.
    mount(
      entry({
        eligibility: { importable: false, outcome: 'blocked', gate: 'region', reason: 'blocked' },
      }),
      release({
        eligibility: { importable: false, outcome: 'blocked', gate: 'region', reason: 'blocked' },
      })
    );
    expect(screen.queryByRole('button', { name: /Import/ })).not.toBeInTheDocument();
  });
});

describe('the artifact README', () => {
  it('renders the README as markdown under About when the entry carries one', () => {
    mount(entry({ readmeMarkdown: '# Suite\n\nReviews **sports** footage.' }));
    expect(screen.getByText('sports')).toBeInTheDocument();
    expect(screen.getByText('templates:DETAIL.ABOUT')).toBeInTheDocument();
  });

  it('shows no About card when there is no README', () => {
    mount(entry({ readmeMarkdown: '' }));
    expect(screen.queryByText('templates:DETAIL.ABOUT')).toBeNull();
  });
});
