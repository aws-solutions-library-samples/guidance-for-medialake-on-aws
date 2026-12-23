/**
 * The job page, and the review's four fixes to it.
 *
 * The assertions that matter here are the ones a live deploy caught:
 *
 * - a `completed` job carrying `created_inactive` rows must NOT claim it
 *   "finished cleanly" — resolves a refused activation as
 *   `completed`, so that claim is false about the one thing the user came to
 *   check (found live: an inactive pipeline with a FORBIDDEN row read as clean);
 * - the page names WHAT was imported, friendly name first, then the exact ref;
 * - timestamps are localized, never raw ISO;
 * - the Imports crumb points at the imports view, not the catalog.
 */
import { render, screen } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const TRANSLATIONS: Record<string, string> = {
  'common:STATUS.LOADING': 'Loading',
  'templates:BREADCRUMBS.LABEL': 'Breadcrumb',
  'templates:JOB.BREADCRUMB_ROOT': 'Templates',
  'templates:JOB.BREADCRUMB_IMPORTS': 'Imports',
  'templates:JOB.HEADING': 'Import job',
  'templates:JOB.PROGRESS': '{{created}} of {{total}} created',
  'templates:JOB.FAILED_COUNT': '{{amount}} failed',
  'templates:JOB.STARTED_AT': 'Started {{time}}',
  'templates:JOB.UPDATED_AT': 'Updated {{time}}',
  'templates:JOB.BACK_TO_CATALOG': 'Back to the catalog',
  'templates:JOB.CONSEQUENCE.COMPLETED': 'Everything planned was created.',
  'templates:JOB.CONSEQUENCE.PARTIAL_FAILED': 'Some were created and one failed.',
  'templates:JOB.UNINSTALL_CONSEQUENCE.COMPLETED':
    'Every resource this installation used was released.',
  'templates:JOB.COMPLETED_WITH_INACTIVE':
    'Everything planned was created, but {{amount}} resource(s) were left inactive.',
  'templates:JOB.REUSED_EXISTING':
    '{{amount}} resource(s) were already running from this template, so this import reused them.',
  'templates:ROLLBACK.NO_UNINSTALL':
    'This import finished cleanly, so there is nothing to roll back.',
  'templates:JOB.COLUMNS.ORDINAL': '#',
  'templates:JOB.COLUMNS.RESOURCE': 'Resource',
  'templates:JOB.COLUMNS.STATUS': 'Status',
  'templates:JOB.COLUMNS.RUNTIME_ID': 'Created resource',
  'templates:JOB.RESOURCES_CAPTION': 'Resources this import created',
  'templates:JOB.NO_RUNTIME_ID': 'no resource id',
  'templates:JOB.ACTION.REACTIVATE': 'Activate inactive resources',
  'templates:JOB.ACTION.ROLLBACK': 'Roll back',
  'templates:JOB.ACTION.RETRY': 'Retry',
};

const mockT = (key: string, options?: Record<string, unknown>) => {
  const raw = TRANSLATIONS[key] ?? (options?.defaultValue as string) ?? key;
  return raw.replace(/\{\{(\w+)\}\}/g, (_m, name: string) => String(options?.[name] ?? ''));
};

const i18nStub = {
  t: mockT,
  i18n: { language: 'en', dir: () => 'ltr', changeLanguage: vi.fn() },
  currentLanguage: 'en',
  changeLanguage: vi.fn(),
  isRTL: false,
  ready: true,
};

vi.mock('@/i18n', () => ({ useI18n: () => i18nStub }));
vi.mock('@/hooks/useI18n', () => ({ useI18n: () => i18nStub }));

const navigateMock = vi.fn();
vi.mock('@tanstack/react-router', () => ({
  useNavigate: () => navigateMock,
  Link: ({
    children,
    to,
    params,
    search,
  }: {
    children: React.ReactNode;
    to: string;
    params?: Record<string, string>;
    search?: Record<string, string>;
  }) => {
    const path = Object.entries(params ?? {}).reduce(
      (acc, [key, value]) => acc.replace(`$${key}`, value),
      to
    );
    const query = new URLSearchParams(search ?? {}).toString();
    return <a href={query ? `${path}?${query}` : path}>{children}</a>;
  },
}));

vi.mock('@/shared/utils', () => ({
  formatDateTime: (value: unknown) => (value ? `fmt:${String(value)}` : ''),
}));

const jobQuery = vi.fn();
const entryQuery = vi.fn();
const actionMutate = vi.fn();
const previewUpdateMutate = vi.fn();
const submitUpdateMutate = vi.fn();
vi.mock('../api/jobs', () => ({
  useImportJob: () => jobQuery(),
  useJobAction: () => ({ mutate: actionMutate, isPending: false }),
  useSubmitBindings: () => ({ mutate: vi.fn(), isPending: false }),
  useJobAnnouncement: () => null,
}));
vi.mock('../api/updates', () => ({
  usePreviewUpdate: () => ({ mutate: previewUpdateMutate, isPending: false }),
  useSubmitUpdate: () => ({ mutate: submitUpdateMutate, isPending: false }),
  useResolveConflicts: () => ({ mutate: vi.fn(), isPending: false }),
}));
vi.mock('../api', () => ({
  useEntryDetail: () => entryQuery(),
}));

import { JobDetailPage } from '../JobDetailPage';
import type { ImportJob, JobCounts } from '../types';

function counts(over: Partial<JobCounts> = {}): JobCounts {
  return {
    total: 1,
    pending: 0,
    created: 1,
    createdInactive: 0,
    reused: 0,
    failed: 0,
    skipped: 0,
    deleted: 0,
    retainedModifiedSinceImport: 0,
    retainedShared: 0,
    refused: 0,
    notDeletedNeverCreated: 0,
    notDeletedNeverAttempted: 0,
    superseded: 0,
    updated: 0,
    added: 0,
    unchanged: 0,
    skippedKeptMine: 0,
    orphaned: 0,
    conflict: 0,
    removed: 0,
    adopted: 0,
    ...over,
  };
}

function job(over: Partial<ImportJob> = {}): ImportJob {
  return {
    jobId: 'job-42',
    state: 'completed',
    settled: true,
    plan: { entry: { plane: 'resource', entryId: 'default-video-pipeline', version: '1.2.2' } },
    resourceStates: [
      {
        resourceLogicalId: 'default-video-pipeline',
        status: 'created',
        createStatus: 'created',
        rollbackStatus: 'none',
        runtimeResourceId: 'rid-1',
      },
    ],
    counts: counts(),
    eligibility: null,
    availableActions: [],
    bindingRequirements: [],
    rollbackCandidates: [],
    version: 3,
    activeAction: 'none',
    inFlightTasks: 0,
    warnings: [],
    performedBy: 'user-789',
    createdAt: '2026-07-30T14:55:00Z',
    updatedAt: '2026-07-30T14:56:00Z',
    ...over,
  };
}

function mount(data: ImportJob = job(), entryName: string | undefined = 'Default Video Pipeline') {
  jobQuery.mockReturnValue({ data, isPending: false, isError: false });
  entryQuery.mockReturnValue({
    data: entryName ? { name: entryName } : undefined,
    isLoading: false,
    isError: false,
  });
  return render(<JobDetailPage jobId={data.jobId as string} />);
}

beforeEach(() => {
  navigateMock.mockClear();
  actionMutate.mockClear();
  previewUpdateMutate.mockClear();
  submitUpdateMutate.mockClear();
});

describe('what was imported', () => {
  it('names the entry, friendly name first, then the exact ref', () => {
    mount();
    expect(screen.getByText(/Default Video Pipeline/)).toBeInTheDocument();
    const link = screen.getByRole('link', { name: 'default-video-pipeline@1.2.2' });
    expect(link).toHaveAttribute(
      'href',
      '/workflows/templates/default-video-pipeline?plane=resource'
    );
  });

  it('still shows the exact ref when the entry name has not loaded', () => {
    mount(job(), undefined);
    expect(screen.getByText('default-video-pipeline@1.2.2')).toBeInTheDocument();
  });

  it('renders nothing extra for a job whose plan carries no entry', () => {
    mount(job({ plan: {} }));
    expect(screen.queryByText(/default-video-pipeline@/)).not.toBeInTheDocument();
  });
});

describe('timestamps', () => {
  it('localizes started and updated — never raw ISO', () => {
    const { container } = mount();
    // Rendered as one line across two elements; assert the composed text.
    const text = container.textContent ?? '';
    expect(text).toContain('Started fmt:2026-07-30T14:55:00Z');
    expect(text).toContain('Updated fmt:2026-07-30T14:56:00Z');
    // The marker proves the helper ran: no bare ISO reaches the page.
    expect(text).not.toMatch(/(?<!fmt:)2026-07-30T14:55:00Z/);
  });
});

describe('breadcrumbs', () => {
  it('points the Imports crumb at the imports view, not the catalog', () => {
    mount();
    expect(screen.getByRole('link', { name: 'Imports' })).toHaveAttribute(
      'href',
      '/workflows/templates?view=imports'
    );
  });
});

describe('a completed job that is not actually clean', () => {
  it('does not claim it finished cleanly when a resource was left inactive', () => {
    // A refused activation records `created_inactive` and the job
    // still resolves `completed`. Found live — an inactive pipeline carrying a
    // FORBIDDEN row read as "finished cleanly, nothing to roll back".
    mount(
      job({
        counts: counts({ created: 0, createdInactive: 1 }),
        resourceStates: [
          {
            resourceLogicalId: 'default-video-pipeline',
            status: 'created_inactive',
            createStatus: 'created_inactive',
            rollbackStatus: 'none',
            runtimeResourceId: 'rid-1',
            errorMessage: "Access denied: no grant for pipelines action 'deploy'",
          },
        ],
      })
    );
    expect(screen.queryByText(/finished cleanly/)).not.toBeInTheDocument();
    expect(
      screen.getByText('Everything planned was created, but 1 resource(s) were left inactive.')
    ).toBeInTheDocument();
  });

  it('still says there is no uninstall on a genuinely clean completion', () => {
    mount();
    expect(
      screen.getByText('This import finished cleanly, so there is nothing to roll back.')
    ).toBeInTheDocument();
  });

  it('renders exactly the actions the server offered — none here', () => {
    mount();
    // A terminal job lacks what it cannot do; nothing is disabled.
    expect(screen.queryByRole('button', { name: /Roll back/ })).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Back to the catalog' })).toBeInTheDocument();
  });
});

describe('an import that adopted what was already there', () => {
  it('says resources were reused rather than reporting nothing happened', () => {
    // Import is idempotent per (tenant, entry, logical id). A page that only reports what
    // was *created* leaves a wholly-adopted import reading as though nothing happened, or
    // as though it failed.
    mount(
      job({
        counts: counts({ total: 2, created: 0, reused: 2 }),
        resourceStates: [
          {
            resourceLogicalId: 'prompt.review.system',
            status: 'reused',
            createStatus: 'reused',
            rollbackStatus: 'none',
            runtimeResourceId: 'rid-prompt',
          },
        ],
      })
    );
    expect(
      screen.getByText(
        '2 resource(s) were already running from this template, so this import reused them.'
      )
    ).toBeInTheDocument();
  });

  it('says nothing about reuse when everything was created fresh', () => {
    mount();
    expect(screen.queryByText(/already running from this template/)).not.toBeInTheDocument();
  });

  it('mentions a partial adoption too, so the counts add up to the plan', () => {
    // "3 created, 1 reused" is where a silent reuse is most confusing.
    mount(job({ counts: counts({ total: 4, created: 3, reused: 1 }) }));
    expect(screen.getByText(/1 resource\(s\) were already running/)).toBeInTheDocument();
  });
});

describe('recovering an inactive resource', () => {
  const inactive = () =>
    job({
      counts: counts({ created: 0, createdInactive: 1 }),
      availableActions: ['reactivate'],
      resourceStates: [
        {
          resourceLogicalId: 'default-video-pipeline',
          status: 'created_inactive',
          createStatus: 'created_inactive',
          rollbackStatus: 'none',
          runtimeResourceId: 'rid-1',
          errorCode: 'TEMPLATE-014',
          errorMessage: "Access denied: no grant for pipelines action 'deploy'",
        },
      ],
    });

  it('offers the action the server named, on a job that is already completed', () => {
    // The defect this closes: a `completed` job carrying a live-but-unusable resource
    // rendered no action at all, because retry is not offered on `completed` and
    // rollback is excluded from it by policy.
    mount(inactive());
    expect(screen.getByRole('button', { name: 'Activate inactive resources' })).toBeInTheDocument();
  });

  it('fires immediately rather than opening the rollback confirmation', async () => {
    // Reactivation removes nothing — it finishes work the user already authorized — so
    // gating it behind a blast-radius dialog would be borrowing rollback's ceremony for
    // an action that has none of its consequences.
    const { default: userEvent } = await import('@testing-library/user-event');
    mount(inactive());
    await userEvent.click(screen.getByRole('button', { name: 'Activate inactive resources' }));
    expect(actionMutate).toHaveBeenCalledWith('reactivate', expect.anything());
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  });

  it('is not styled as a destructive action', () => {
    // Only rollback gets the danger variant; a recovery button that looks dangerous
    // reads as the thing the user is trying to avoid.
    mount(inactive());
    const reactivate = screen.getByRole('button', { name: 'Activate inactive resources' });
    expect(reactivate.className).not.toContain('danger');
  });
});

describe('offering an update', () => {
  it('offers it on a settled import that produced something', () => {
    mount();
    expect(screen.getByText('templates:UPDATE.HEADING')).toBeInTheDocument();
  });

  it('withholds it while the job is still moving', () => {
    // A reconcile against resources that are still being created would diff against a
    // half-built tenant.
    mount(job({ state: 'in_progress', settled: false }));
    expect(screen.queryByText('templates:UPDATE.HEADING')).not.toBeInTheDocument();
  });

  it('withholds it on an update job', () => {
    // Updating an update would need the ORIGINAL import's variables, which an update
    // job inherits rather than owns — the server refuses it, so the surface must not
    // offer it.
    mount(job({ kind: 'update' }));
    expect(screen.queryByText('templates:UPDATE.HEADING')).not.toBeInTheDocument();
  });

  it('withholds it on a rolled-back import, which left nothing to update', () => {
    mount(job({ state: 'rolled_back', counts: counts({ created: 0, deleted: 1 }) }));
    expect(screen.queryByText('templates:UPDATE.HEADING')).not.toBeInTheDocument();
  });

  it('withholds it on a job that produced nothing', () => {
    mount(job({ counts: counts({ total: 0, created: 0 }) }));
    expect(screen.queryByText('templates:UPDATE.HEADING')).not.toBeInTheDocument();
  });

  it('previews only when asked', async () => {
    const { default: userEvent } = await import('@testing-library/user-event');
    mount();
    expect(previewUpdateMutate).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole('button', { name: 'templates:UPDATE.PREVIEW_CTA' }));
    expect(previewUpdateMutate).toHaveBeenCalledOnce();
  });

  it('renders a parked update against its own frozen plan', () => {
    // An answer given now has to be judged against the diff the person actually saw, so
    // the plan comes off the job rather than from a fresh preview.
    mount(
      job({
        kind: 'update',
        state: 'awaiting_conflict_resolution',
        settled: false,
        update: {
          sourceJobId: 'job-1',
          fromVersion: '1.0.0',
          toVersion: '2.0.0',
          choices: {},
          preUpdateSnapshots: {},
          plan: {
            fromEntry: { plane: 'package', entryId: 'pkg-1', version: '1.0.0' },
            toVersion: '2.0.0',
            sourceJobId: 'job-1',
            resources: [
              {
                resourceLogicalId: 'prompt.system',
                kind: 'prompt',
                destination: 'prompts',
                disposition: 'conflict',
                displayName: 'Review System Prompt',
                converged: [],
                runtimeResourceId: 'prm-1',
                variant: null,
                fromVersion: '1.0.0',
                toVersion: '2.0.0',
                sourceResourceId: 'res-prompt',
                updateVerb: 'none',
                reversible: true,
                templateChanges: [],
                tenantDrift: [],
                conflicts: [{ path: 'content' }],
                unobservable: [],
                precondition: {},
                availableChoices: ['keep_mine'],
                reason: '',
                level: 0,
                dependsOn: [],
              },
            ],
            levels: [['prompt.system']],
            conflicted: ['prompt.system'],
            refused: [],
            orphaned: [],
            irreversible: [],
            blocked: true,
            isNoop: false,
            warnings: [],
          },
        },
      })
    );
    expect(screen.getByText('prompt.system')).toBeInTheDocument();
    expect(screen.getByText('content')).toBeInTheDocument();
  });
});

describe('an uninstall job', () => {
  // Found on a live deploy: the uninstall page was headed "Update", read "from 1.0.0 to
  // 1.0.0", said "Everything planned was created", and ended by saying removing a
  // healthy import is not available — on the page of the removal itself.
  const uninstall = () =>
    job({
      kind: 'uninstall',
      update: { fromVersion: '1.0.0', toVersion: '1.0.0' } as ImportJob['update'],
      counts: counts({ created: 0, orphaned: 1 }),
    });

  it('is headed as an uninstall, not an update or an import', () => {
    mount(uninstall());
    expect(
      screen.getByRole('heading', { level: 1, name: 'templates:JOB.HEADING_UNINSTALL' })
    ).toBeInTheDocument();
  });

  it('does not show a version transition', () => {
    mount(uninstall());
    expect(screen.queryByText('templates:JOB.UPDATE_FROM_TO')).not.toBeInTheDocument();
  });

  it('says what an uninstall did, not that everything was created', () => {
    mount(uninstall());
    expect(
      screen.getByText('Every resource this installation used was released.')
    ).toBeInTheDocument();
    expect(screen.queryByText('Everything planned was created.')).not.toBeInTheDocument();
  });

  it('does not say removal is unavailable', () => {
    mount(uninstall());
    expect(
      screen.queryByText('This import finished cleanly, so there is nothing to roll back.')
    ).not.toBeInTheDocument();
  });
});
