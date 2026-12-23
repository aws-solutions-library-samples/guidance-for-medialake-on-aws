/**
 * The import address (`/workflows/templates/{entryId}/import`).
 *
 * The assertions that matter:
 *
 * - **the variables form is built from the preview's declarations**, each input
 *   typed by its declared type: enum → Select, boolean → Switch,
 *   everything else an Input;
 * - **the missing set and `wouldPark` are the server's answers**,
 *   rendered verbatim, never recomputed;
 * - **unsupplied values are dropped on submit**, so server-side defaults keep
 *   applying;
 * - **the submit button is withheld — not disabled — on a blocked eligibility**;
 * - **a successful submit navigates to `?job=`**, and with `jobId` set this
 *   address renders the job itself.
 */
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const TRANSLATIONS: Record<string, string> = {
  'common:ACTIONS.CANCEL': 'Cancel',
  'templates:BREADCRUMBS.LABEL': 'Breadcrumb',
  'templates:BREADCRUMBS.WORKFLOWS': 'Workflows',
  'templates:CATALOG.TITLE': 'Templates',
  'templates:IMPORT_PAGE.CRUMB': 'Import',
  'templates:IMPORT_PAGE.TITLE': 'Import {{name}}',
  'templates:IMPORT_PAGE.SUBTITLE': 'Version',
  'templates:IMPORT_PAGE.PREVIEWING': 'Previewing…',
  'templates:IMPORT_PAGE.PREVIEW_FAILED': 'The preview could not be produced',
  'templates:IMPORT_PAGE.PREVIEW_FAILED_BODY': 'The server could not plan this import.',
  'templates:IMPORT_PAGE.VARIABLES': 'Variables',
  'templates:IMPORT_PAGE.MISSING_COUNT': '{{amount}} required value(s) still missing.',
  'templates:IMPORT_PAGE.MISSING': 'Required, not yet supplied',
  'templates:IMPORT_PAGE.PLAN': 'What will be created',
  'templates:IMPORT_PAGE.PLAN_HINT': 'The exact set this import will create.',
  'templates:IMPORT_PAGE.BINDINGS_TITLE': '{{amount}} integration binding(s)',
  'templates:IMPORT_PAGE.BINDINGS_BODY': 'Unresolved required bindings pause the import.',
  'templates:IMPORT_PAGE.BINDING_RESOLVED': '(resolved)',
  'templates:IMPORT_PAGE.WILL_PARK': 'Submitting now will pause at awaiting_bindings.',
  'templates:IMPORT_PAGE.SUBMIT': 'Import',
  'templates:IMPORT_PAGE.SUBMITTING': 'Submitting…',
  'templates:IMPORT_PAGE.SUBMIT_FAILED': 'The import could not be submitted.',
  'templates:IMPORT_PAGE.DEFAULT_PLACEHOLDER': 'Default: {{value}}',
  'templates:IMPORT_PAGE.INVALID_JSON': 'Invalid JSON',
  'templates:DETAIL.REQUIRED': 'Required',
  'templates:DETAIL.OPTIONAL': 'Optional',
  'templates:ELIGIBILITY.ELIGIBLE_TITLE': 'Eligible for import',
  'templates:ELIGIBILITY.ELIGIBLE_BODY': 'Nothing blocks an import.',
  'templates:ELIGIBILITY.BLOCKED_TITLE': 'Cannot be imported here — {{gate}}',
  'templates:ELIGIBILITY.GATE.REGION': 'Region',
  'templates:IMPORT_PAGE.MODELS_TITLE': 'Self-hosted models this import needs',
  'templates:IMPORT_PAGE.MODELS_NOTE': 'Missing models are installed with the import.',
  'templates:IMPORT_PAGE.MODEL_REQUIRED_BY': 'needed by {{resources}}',
  'templates:IMPORT_PAGE.MODEL_MET': 'installed at {{version}}',
  'templates:IMPORT_PAGE.MODEL_INSTALL': 'not installed, so {{version}} is installed',
  'templates:IMPORT_PAGE.MODEL_UPGRADE': 'upgraded to {{version}}',
  'templates:IMPORT_PAGE.MODEL_ADMIN_REQUIRED': 'only a platform administrator can install it',
  'templates:IMPORT_PAGE.MODELS_BLOCKED': 'This import cannot run',
  'templates:IMPORT_PAGE.MODEL_UNKNOWN': 'could not check',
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
  Link: ({ children }: { children: React.ReactNode }) => <a>{children}</a>,
}));

const entryQuery = vi.fn();
vi.mock('../api', () => ({
  useEntryDetail: () => entryQuery(),
}));

const previewQuery = vi.fn();
const submitMutation = vi.fn();
vi.mock('../api/imports', () => ({
  useImportPreview: (...args: unknown[]) => previewQuery(...args),
  useSubmitImport: () => submitMutation(),
}));

// The `?job=` branch renders the job page itself; a stub proves the handoff
// without dragging the job page's own polling machinery into this test.
vi.mock('../JobDetailPage', () => ({
  JobDetailPage: ({ jobId }: { jobId: string }) => <div data-testid="job-page">{jobId}</div>,
}));

// `monacoSetup` imports monaco-editor statically, and monaco cannot even be
// imported under jsdom (`document.queryCommandSupported` is absent) — so it is
// stubbed defensively should any transitive import reach it in this environment.
vi.mock('@/shared/components/editor/monacoSetup', () => ({ setupMonaco: vi.fn() }));

// Only MONACO is stubbed, not the JSON field. `JsonEditor`'s parse-and-commit
// semantics are the thing under test — a stub of the whole editor would assert the
// stub — and Monaco itself cannot mount in jsdom. A textarea is enough to type into.
vi.mock('@/shared/components/editor/CodeEditor', () => ({
  CodeEditor: ({
    value,
    onChange,
    ariaLabel,
  }: {
    value: string;
    onChange?: (next: string) => void;
    ariaLabel?: string;
  }) => (
    <textarea
      data-testid="code-editor"
      aria-label={ariaLabel}
      value={value}
      onChange={(e) => onChange?.(e.target.value)}
    />
  ),
}));

import { ImportRoutePage } from '../ImportRoutePage';
import type { ImportJob } from '../types';

function previewEnvelope(over: Partial<ImportJob> = {}): ImportJob {
  return {
    jobId: null,
    state: 'pending',
    settled: false,
    preview: true,
    plan: {
      variables: [
        { name: 'pipeline_name', type: 'string', required: true, supplied: false },
        {
          name: 'batch_size',
          type: 'number',
          required: false,
          hasDefault: true,
          default: 25,
          supplied: false,
        },
        { name: 'dry_run', type: 'boolean', required: false, supplied: false },
        {
          name: 'quality',
          type: 'string',
          required: false,
          enum: ['draft', 'final'],
          supplied: false,
        },
      ],
      missingVariables: ['pipeline_name'],
      unresolvedBindings: [],
      wouldPark: true,
      warnings: [],
    },
    resourceStates: [
      {
        resourceLogicalId: 'prompt.review.system',
        status: 'pending',
        createStatus: 'pending',
        rollbackStatus: 'none',
      },
    ],
    counts: {
      total: 1,
      pending: 1,
      created: 0,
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
    },
    eligibility: { importable: true, outcome: 'allow', gate: null, reason: '' },
    availableActions: [],
    bindingRequirements: [],
    rollbackCandidates: [],
    version: 0,
    activeAction: 'none',
    inFlightTasks: 0,
    warnings: [],
    performedBy: '',
    createdAt: '',
    updatedAt: '',
    ...over,
  };
}

interface MountOptions {
  envelope?: ImportJob;
  jobId?: string;
  mutate?: ReturnType<typeof vi.fn>;
  isError?: boolean;
  isLoading?: boolean;
}

function mount({
  envelope = previewEnvelope(),
  jobId,
  mutate,
  isError,
  isLoading,
}: MountOptions = {}) {
  entryQuery.mockReturnValue({
    data: { name: 'Sports Review Suite', eligibility: envelope.eligibility, releases: [] },
    isLoading: false,
    isError: false,
  });
  previewQuery.mockReturnValue({
    data: isError || isLoading ? undefined : envelope,
    isLoading: Boolean(isLoading),
    isError: Boolean(isError),
  });
  submitMutation.mockReturnValue({
    mutate: mutate ?? vi.fn(),
    isPending: false,
    isError: false,
  });
  return render(
    <ImportRoutePage plane="package" entryId="sports-review-suite" version="1.2.0" jobId={jobId} />
  );
}

beforeEach(() => {
  navigateMock.mockClear();
  previewQuery.mockClear();
});

describe('the preview form', () => {
  it('renders one input per declared variable, typed by its declaration', () => {
    mount();
    // string → text input
    expect(screen.getByRole('textbox', { name: /pipeline_name/ })).toBeInTheDocument();
    // number with a default → placeholder carries the server's default
    const batch = screen.getByRole('textbox', { name: /batch_size/ });
    expect(batch).toHaveAttribute('placeholder', 'Default: 25');
    // boolean → switch, never free text
    expect(screen.getByRole('switch', { name: /dry_run/ })).toBeInTheDocument();
    // enum → select populated from the declaration, never free text
    expect(screen.getByRole('button', { name: /quality/ })).toBeInTheDocument();
  });

  it('renders the server’s missing count and wouldPark verbatim', () => {
    mount();
    expect(screen.getByText('1 required value(s) still missing.')).toBeInTheDocument();
    expect(screen.getByText('Submitting now will pause at awaiting_bindings.')).toBeInTheDocument();
  });

  it('renders the plan through the same resource table the job page uses', () => {
    mount();
    expect(screen.getByText('What will be created')).toBeInTheDocument();
    expect(screen.getByText('prompt.review.system')).toBeInTheDocument();
  });

  it('lists binding requirements read-only — resolution belongs to the parked job', () => {
    mount({
      envelope: previewEnvelope({
        bindingRequirements: [
          {
            logicalNodeRef: 'pipeline.main:nodes.notify',
            nodeType: 'slack-message',
            ref: 'slack.primary',
            provider: 'slack',
            authType: 'oauth',
            required: true,
            requiredScopes: [],
            source: 'unresolved',
            scopeGap: [],
            resolved: false,
            needsDecision: true,
            satisfiesActivation: false,
          },
        ],
      }),
    });
    expect(screen.getByText('1 integration binding(s)')).toBeInTheDocument();
    expect(screen.getByText('pipeline.main:nodes.notify')).toBeInTheDocument();
    // No picker here: the ONE resolution surface is the parked job's panel.
    expect(screen.queryByRole('listbox')).not.toBeInTheDocument();
  });

  it('shows the failure plainly when the preview cannot be produced', () => {
    mount({ isError: true });
    expect(screen.getByRole('alert')).toHaveTextContent('The preview could not be produced');
  });
});

describe('submit', () => {
  it('submits only supplied values — empties are dropped so defaults apply', async () => {
    const mutate = vi.fn();
    mount({ mutate });
    await userEvent.type(screen.getByRole('textbox', { name: /pipeline_name/ }), 'My Pipeline');
    await userEvent.click(screen.getByRole('button', { name: 'Import' }));
    expect(mutate).toHaveBeenCalledWith(
      { pipeline_name: 'My Pipeline' },
      expect.objectContaining({ onSuccess: expect.any(Function) })
    );
  });

  it('navigates to ?job= when the submission returns the durable job', async () => {
    const mutate = vi.fn((_vars, options?: { onSuccess?: (job: ImportJob) => void }) => {
      options?.onSuccess?.(previewEnvelope({ jobId: 'job-42', preview: false }));
    });
    mount({ mutate });
    await userEvent.click(screen.getByRole('button', { name: 'Import' }));
    expect(navigateMock).toHaveBeenCalledWith(
      expect.objectContaining({
        to: '/workflows/templates/$entryId/import',
        params: { entryId: 'sports-review-suite' },
        search: { plane: 'package', version: '1.2.0', job: 'job-42' },
        replace: true,
      })
    );
  });

  it('withholds the submit button when the server said not importable — no disabled button', () => {
    mount({
      envelope: previewEnvelope({
        eligibility: {
          importable: false,
          outcome: 'blocked',
          gate: 'region',
          reason: "region 'us-east-1' is not in ['eu-west-1']",
        },
      }),
    });
    // The banner explains; the button is absent, not greyed.
    expect(screen.getByText('Cannot be imported here — Region')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Import' })).not.toBeInTheDocument();
    // Cancel still offers the way out.
    expect(screen.getByRole('button', { name: 'Cancel' })).toBeInTheDocument();
  });

  it('cancel returns to the entry, carrying its plane', async () => {
    mount();
    await userEvent.click(screen.getByRole('button', { name: 'Cancel' }));
    expect(navigateMock).toHaveBeenCalledWith(
      expect.objectContaining({
        to: '/workflows/templates/$entryId',
        params: { entryId: 'sports-review-suite' },
        search: { plane: 'package' },
      })
    );
  });
});

describe('after submission (?job=)', () => {
  it('renders the job itself — two addresses deliberately show one job', () => {
    mount({ jobId: 'job-42' });
    expect(screen.getByTestId('job-page')).toHaveTextContent('job-42');
    // The preview form is gone; the job document is the page now.
    expect(screen.queryByText('What will be created')).not.toBeInTheDocument();
  });

  it('does not preview when showing a job', () => {
    mount({ jobId: 'job-42' });
    // The version argument is null — the preview query is disabled.
    expect(previewQuery).toHaveBeenCalledWith(
      'package',
      'sports-review-suite',
      null,
      expect.anything()
    );
  });
});

describe('a structurally-typed variable is edited as JSON and supplied PARSED', () => {
  /**
   * The defect this covers: before the `json` branch existed such a variable fell
   * through to the plain text field and was submitted as a **string**. Substitution
   * preserves the supplied type, so a whole-value reference like
   * `"input_template": "${external_input_template}"` landed a string in a resource
   * body whose destination declares an object — and the failure surfaced at the
   * destination, far from the field that caused it.
   *
   * The real `JsonEditor` runs here; only Monaco is stubbed (see the top-level mock),
   * so the parse-and-commit semantics under test are the shipped ones.
   */
  function jsonEnvelope() {
    return previewEnvelope({
      plan: {
        variables: [
          {
            name: 'external_input_template',
            type: 'json',
            required: false,
            hasDefault: true,
            default: { input: { s3uri: '{{uri}}' } },
            supplied: false,
          },
        ],
        missingVariables: [],
        unresolvedBindings: [],
        wouldPark: false,
        warnings: [],
      },
    });
  }

  it('renders an editor rather than a single-line text input', () => {
    mount({ envelope: jsonEnvelope() });
    expect(screen.getByTestId('code-editor')).toBeInTheDocument();
  });

  it('seeds the editor with the declared default, pretty-printed', () => {
    // A blank box is a poor starting point for a JSON document, unlike a scalar
    // field where the default shows as a placeholder.
    mount({ envelope: jsonEnvelope() });
    expect(screen.getByTestId('code-editor')).toHaveValue(
      JSON.stringify({ input: { s3uri: '{{uri}}' } }, null, 2)
    );
  });

  it('seeding does NOT supply the variable — the server still applies the default', async () => {
    // Otherwise the client would start deciding values the manifest owns, and a
    // republished default would stop reaching anyone who had opened the form.
    const mutate = vi.fn();
    mount({ envelope: jsonEnvelope(), mutate });
    await userEvent.click(screen.getByRole('button', { name: 'Import' }));
    expect(mutate).toHaveBeenCalledWith({}, expect.anything());
  });

  it('submits an OBJECT, not the raw text', async () => {
    const mutate = vi.fn();
    mount({ envelope: jsonEnvelope(), mutate });

    const editor = screen.getByTestId('code-editor');
    await userEvent.clear(editor);
    await userEvent.type(editor, '{{"a":1}');

    await userEvent.click(screen.getByRole('button', { name: 'Import' }));
    expect(mutate).toHaveBeenCalledWith(
      { external_input_template: { a: 1 } },
      expect.objectContaining({ onSuccess: expect.any(Function) })
    );
  });

  it('does not commit while the text is unparseable, and says so', async () => {
    const mutate = vi.fn();
    mount({ envelope: jsonEnvelope(), mutate });

    const editor = screen.getByTestId('code-editor');
    await userEvent.clear(editor);
    await userEvent.type(editor, '{{"a":');

    expect(screen.getByText(/Invalid JSON/)).toBeInTheDocument();

    await userEvent.click(screen.getByRole('button', { name: 'Import' }));
    // Nothing was supplied: the half-typed string must never reach the server, and
    // the manifest default must keep applying.
    expect(mutate).toHaveBeenCalledWith({}, expect.anything());
  });

  it('an emptied editor supplies nothing, so the manifest default still applies', async () => {
    const mutate = vi.fn();
    mount({ envelope: jsonEnvelope(), mutate });

    await userEvent.clear(screen.getByTestId('code-editor'));
    await userEvent.click(screen.getByRole('button', { name: 'Import' }));
    expect(mutate).toHaveBeenCalledWith({}, expect.anything());
  });

  it.each(['object', 'array'])(
    'treats a declared %s type as JSON too — manifests are hand-authored',
    (declaredType) => {
      mount({
        envelope: previewEnvelope({
          plan: {
            variables: [{ name: 'v', type: declaredType, required: false, supplied: false }],
            missingVariables: [],
            unresolvedBindings: [],
            wouldPark: false,
            warnings: [],
          },
        }),
      });
      expect(screen.getByTestId('code-editor')).toBeInTheDocument();
    }
  );
});

describe('a boolean variable shows the value the import will actually use', () => {
  /**
   * The defect this covers: the switch read only the supplied value, so an
   * untouched `default: true` variable rendered OFF while the server applied the
   * default and imported it ON. The page must show the declared default, and an
   * explicit OFF must be supplied as `false`.
   */
  function booleanEnvelope(defaultValue: boolean | undefined) {
    return previewEnvelope({
      plan: {
        variables: [
          {
            name: 'enable_naming',
            type: 'boolean',
            required: false,
            hasDefault: defaultValue !== undefined,
            default: defaultValue,
            supplied: false,
          },
        ],
        missingVariables: [],
        unresolvedBindings: [],
        wouldPark: false,
        warnings: [],
      },
    });
  }

  it('renders an untouched default-true switch as on', () => {
    mount({ envelope: booleanEnvelope(true) });
    expect(screen.getByRole('switch', { name: /enable_naming/ })).toBeChecked();
  });

  it.each([false, undefined])('renders an untouched default-%s switch as off', (defaultValue) => {
    mount({ envelope: booleanEnvelope(defaultValue) });
    expect(screen.getByRole('switch', { name: /enable_naming/ })).not.toBeChecked();
  });

  it('an untouched switch supplies nothing, so the server applies the default', async () => {
    const mutate = vi.fn();
    mount({ envelope: booleanEnvelope(true), mutate });
    await userEvent.click(screen.getByRole('button', { name: 'Import' }));
    expect(mutate).toHaveBeenCalledWith({}, expect.anything());
  });

  it('turning a default-true switch off supplies false', async () => {
    const mutate = vi.fn();
    mount({ envelope: booleanEnvelope(true), mutate });
    const toggle = screen.getByRole('switch', { name: /enable_naming/ });
    await userEvent.click(toggle);
    expect(toggle).not.toBeChecked();
    await userEvent.click(screen.getByRole('button', { name: 'Import' }));
    expect(mutate).toHaveBeenCalledWith({ enable_naming: false }, expect.anything());
  });
});

describe('model requirements (runtime-models 3.3)', () => {
  it('lists each declared model with its status, and does not park on an unmet one', () => {
    const base = previewEnvelope();
    mount({
      envelope: previewEnvelope({
        plan: {
          ...base.plan,
          missingVariables: [],
          wouldPark: false,
          modelRequirements: [
            {
              modelId: 'moss-transcribe-diarize-0-9b',
              versionRange: '>=1.0.0 <2.0.0',
              status: 'install',
              installedVersion: '1.0.0',
              requiredBy: ['pipeline.diarization.moss'],
              message: '',
            },
            {
              modelId: 'other-model',
              versionRange: '^2.0.0',
              status: 'upgrade',
              installedVersion: '2.0.0',
              message: '',
            },
          ],
          unmetModelRequirements: ['moss-transcribe-diarize-0-9b', 'other-model'],
        },
      }),
    });
    const section = screen.getByTestId('import-plan-models');
    expect(section).toHaveTextContent('Self-hosted models this import needs');
    expect(section).toHaveTextContent('needed by pipeline.diarization.moss');
    expect(section).toHaveTextContent(
      'moss-transcribe-diarize-0-9b >=1.0.0 <2.0.0: not installed, so 1.0.0 is installed'
    );
    expect(section).toHaveTextContent('upgraded to 2.0.0');
    expect(screen.queryByTestId('import-plan-models-blocked')).toBeNull();
    expect(screen.queryByText('Submitting now will pause at awaiting_bindings.')).toBeNull();
  });

  it('says the import cannot run when a model cannot be installed', () => {
    const base = previewEnvelope();
    mount({
      envelope: previewEnvelope({
        plan: {
          ...base.plan,
          missingVariables: [],
          wouldPark: false,
          modelRequirements: [
            {
              modelId: 'allin1-structure',
              versionRange: '>=1.0.0 <2.0.0',
              status: 'admin_required',
              installedVersion: '1.0.0',
              requiredBy: ['pipeline.lyrics'],
              message: '',
            },
          ],
          modelBlockers: [
            { modelId: 'allin1-structure', reason: 'admin_required', message: 'needs an admin' },
          ],
        },
      }),
    });
    expect(screen.getByTestId('import-plan-models-blocked')).toHaveTextContent(
      'This import cannot run'
    );
    expect(screen.getByTestId('import-plan-models')).toHaveTextContent(
      'only a platform administrator can install it'
    );
    // The banner must not say "nothing blocks" above a panel that says it cannot run.
    const banner = screen.getByRole('status');
    expect(banner).toHaveAttribute('data-eligibility', 'held');
    expect(banner).not.toHaveTextContent('Nothing blocks');
  });

  it('says the import cannot run yet when the install is blocked', () => {
    mount({
      envelope: previewEnvelope({
        installation: {
          installation: 'resource:prompt.review',
          intent: 'install',
          executable: false,
          resolution: { resources: [] },
          blockers: [],
          installedVersion: null,
        },
      }),
    });
    expect(screen.getByRole('status')).toHaveAttribute('data-eligibility', 'held');
  });

  it('renders nothing when the package declares no models', () => {
    mount();
    expect(screen.queryByTestId('import-plan-models')).toBeNull();
  });
});
