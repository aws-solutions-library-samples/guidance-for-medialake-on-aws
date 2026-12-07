/**
 * The wizard surface, over the real components with the api client mocked.
 *
 * Assertions are on namespaced i18n KEYS, matching the sibling suites: asserting English
 * would make a wording change look like a regression, and asserting a key proves the surface
 * reached for the right vocabulary — the only thing it can get wrong that a user would feel.
 *
 * What is worth pinning here, and why each one is a place this surface could quietly lie:
 *
 * * the CTA sends ANSWERS and the toggle state — never a composed definition, because the
 *   determinism the review step promises is only true if the server composes;
 * * the recommendation card names the ENGINE's conclusion whenever the author overrode it;
 * * the count beside the CTA is the visible-included count, not the number of plan rows;
 * * "Save & finish later" writes the answers row and does NOT create a draft;
 * * resume offers open-existing / discard-and-recreate only when a draft actually exists,
 *   and opening the existing draft must not delete anything;
 * * the gate refuses on `create` specifically, and the AI path is offered only where the
 *   deployment configured a model;
 * * on the AI path the CTA GENERATES, the plan on screen is labelled as the FALLBACK, and a
 *   fallback outcome is reported as a fallback rather than as a failure.
 */

import { beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';

const mockGet = vi.fn();
const mockPost = vi.fn();
const mockPut = vi.fn();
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
      get: (url: string) => mockGet(url),
      post: (url: string, body?: unknown) => mockPost(url, body),
      put: (url: string, body?: unknown) => mockPut(url, body),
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

import type { WizardPlan, WizardPlanSection, WizardProgress } from '../../api/wizard';
import { WizardRoute } from '../WizardRoute';

function section(overrides: Partial<WizardPlanSection> = {}): WizardPlanSection {
  return {
    sectionId: 'schedule',
    component: 'timeline',
    signal: 'interval-fields',
    hidden: false,
    excludedByAnswer: false,
    includedByDefault: true,
    isContent: true,
    ...overrides,
  };
}

function plan(overrides: Partial<WizardPlan> = {}): WizardPlan {
  return {
    entityTypeId: 'sports_game',
    recommendation: {
      archetype: 'event',
      baseTemplate: 'entity-view-archetype-event',
      decidingSignals: ['interval-fields', 'participant-relationships'],
      rejected: [{ archetype: 'hierarchy', reason: 'noHierarchyContract' }],
    },
    chosen: {
      archetype: 'event',
      baseTemplate: 'entity-view-archetype-event',
      entryId: 'entity-view-archetype-event',
      version: '1.0.0',
      override: false,
    },
    detectedSignals: ['interval-fields', 'geo-field'],
    sections: [
      section({ sectionId: 'schedule' }),
      section({ sectionId: 'assets', component: 'asset-gallery', signal: 'asset-plane' }),
      section({
        sectionId: 'venue',
        component: 'map',
        signal: 'geo-field',
        hidden: true,
        hiddenReason: 'noGeoField',
        includedByDefault: false,
      }),
    ],
    relationshipProfiles: { participants: 'hasParticipant' },
    graphDefault: { enabled: true, defaultDepth: 2 },
    headerDefault: { titleBinding: 'name', keyArt: false },
    unresolvedPlaceholders: [],
    stalePriorities: [],
    cannotBind: [{ sectionId: 'venue', component: 'map', reason: 'noGeoField', outcome: 'hidden' }],
    explanation: 'Recommended the event archetype because it declares a time interval.',
    instantiable: true,
    includedSectionCount: 2,
    hasDraft: false,
    ...overrides,
  };
}

function progress(overrides: Partial<WizardProgress> = {}): WizardProgress {
  return {
    entityTypeId: 'sports_game',
    revision: 2,
    answers: {
      startingPoint: 'template',
      kind: 'event',
      priorities: ['assets'],
      graph: true,
      scanning: true,
    },
    step: 'review',
    updatedAt: '2026-08-14T10:00:00Z',
    updatedBy: 'sam@example.com',
    hasDraft: false,
    ...overrides,
  };
}

const onOpenEditor = vi.fn();
const onExit = vi.fn();

/** The 404 shape the progress reader maps to "nothing saved". */
function notFound() {
  return Promise.reject({ status: 404 });
}

/** A generate response: the draft plus the provenance record. */
function generated(outcome: string, usedModel: boolean) {
  return {
    data: {
      draft: { entityTypeId: 'sports_game', revision: 1, definition: {} },
      generation: {
        outcome,
        usedModel,
        modelId: 'anthropic.claude-x',
        restarts: 0,
        detectedSignals: ['interval-fields'],
        exemplarCount: 3,
        attempts: [{ kind: 'initial', parsed: true, findingCount: 0 }],
        residualFindings: [],
      },
    },
  };
}

/** Serve a plan that says the deployment HAS a model, and walk to the AI review step. */
async function goToAiReview(user: ReturnType<typeof userEvent.setup>) {
  await screen.findByTestId('wizard-step-start');
  // Enabled only once the plan has landed and said the seam is configured.
  const ai = await screen.findByRole('radio', { name: /PATH\.AI/ });
  await waitFor(() => expect(ai).not.toBeDisabled());
  await user.click(ai);
  for (let i = 0; i < 4; i += 1) {
    await user.click(await screen.findByTestId('wizard-next'));
  }
  return screen.findByTestId('wizard-review');
}

function renderWizard(props: { handoff?: 'schema-builder' } = {}) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  return render(
    <QueryClientProvider client={client}>
      <WizardRoute
        entityTypeId="sports_game"
        displayName="Sports Game"
        onOpenEditor={onOpenEditor}
        onExit={onExit}
        {...props}
      />
    </QueryClientProvider>
  );
}

/** Walk to the review step through the four answer steps. */
async function goToReview(user: ReturnType<typeof userEvent.setup>) {
  for (let i = 0; i < 4; i += 1) {
    await user.click(await screen.findByTestId('wizard-next'));
  }
  return screen.findByTestId('wizard-review');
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
  mockGet.mockImplementation((url: string) => {
    if (url.endsWith('/wizard')) return notFound();
    return Promise.resolve({ data: {} });
  });
  mockPost.mockImplementation((url: string) => {
    if (url === 'entity-views/wizard/plan') return Promise.resolve({ data: plan() });
    if (url === 'entity-views/wizard/draft') {
      return Promise.resolve({
        data: { entityTypeId: 'sports_game', revision: 1, definition: {} },
      });
    }
    return Promise.resolve({ data: {} });
  });
  mockPut.mockResolvedValue({ data: progress({ revision: 1 }) });
  mockDelete.mockResolvedValue({ data: null });
});

// The gate

describe('the gate', () => {
  it('refuses on `create` specifically, not on any authoring grant', async () => {
    // An editor who may update and publish has no business in a surface whose only outcome
    // is a NEW document, and the server agrees: all five wizard routes gate on create.
    Object.assign(permissions, { canCreate: false, canAuthor: true });
    renderWizard();
    expect(
      await screen.findByText('entities:VIEW_BUILDER.WIZARD.GATE.FORBIDDEN_TITLE')
    ).toBeInTheDocument();
    expect(mockPost).not.toHaveBeenCalled();
  });
});

// The steps

describe('the stepper', () => {
  it('shows the five steps with editable answer summaries', async () => {
    const user = userEvent.setup();
    renderWizard();
    const stepper = await screen.findByTestId('wizard-stepper');
    expect(stepper).toBeInTheDocument();
    for (const step of ['START', 'KIND', 'PRIORITIES', 'USAGE', 'REVIEW']) {
      expect(screen.getByText(`entities:VIEW_BUILDER.WIZARD.STEP.${step}`)).toBeInTheDocument();
    }
    // Nothing is behind the cursor yet, so nothing is editable — Change on a step AHEAD let
    // an author jump past questions they had not answered and review a plan built from
    // defaults they never saw.
    expect(screen.queryByTestId('wizard-change-kind')).not.toBeInTheDocument();

    await user.click(screen.getByTestId('wizard-next'));
    await user.click(screen.getByTestId('wizard-next'));
    // Every ANSWERED step is reachable — a wizard that made an author walk back three
    // screens to fix one answer is what the Change affordance exists to prevent.
    expect(await screen.findByTestId('wizard-change-start')).toBeInTheDocument();
    expect(screen.getByTestId('wizard-change-kind')).toBeInTheDocument();
    expect(screen.queryByTestId('wizard-change-usage')).not.toBeInTheDocument();
  });

  it('offers all three starting paths, with AI disabled where no model is configured', async () => {
    // There are three. Hiding the third would make the wizard look like it has two.
    // The third is LIVE where a model alias is configured, and the plan is what
    // says so — this fixture's plan does not set `aiGenerationAvailable`, so it reads as
    // unconfigured and the tag says so rather than claiming a roadmap phase.
    renderWizard();
    expect(await screen.findByTestId('wizard-step-start')).toBeInTheDocument();
    expect(screen.getByText('entities:VIEW_BUILDER.WIZARD.PATH.AI')).toBeInTheDocument();
    expect(
      await screen.findByText('entities:VIEW_BUILDER.WIZARD.PATH.UNCONFIGURED_TAG')
    ).toBeInTheDocument();
  });

  it('shows the hand-off provenance only when there is one', async () => {
    renderWizard();
    await screen.findByTestId('wizard');
    expect(screen.queryByTestId('wizard-handoff')).not.toBeInTheDocument();

    renderWizard({ handoff: 'schema-builder' });
    expect(await screen.findByTestId('wizard-handoff')).toBeInTheDocument();
  });

  it('asks the server to plan on OPEN, so step 1 knows whether AI can be offered', async () => {
    const user = userEvent.setup();
    renderWizard();
    await screen.findByTestId('wizard-step-start');
    // `aiGenerationAvailable` rides on the plan, and step 1 has to know before
    // the author picks a path. So the wizard plans on open — one request, which also warms
    // the server's archetype-body memo that step 3 would otherwise pay for. It used to plan
    // only from step 3, which left step 1 unable to tell a configured deployment from an
    // unconfigured one and therefore unable to offer the AI path at all.
    expect(mockPost).toHaveBeenCalledWith(
      'entity-views/wizard/plan',
      expect.objectContaining({ entityTypeId: 'sports_game' })
    );

    mockPost.mockClear();
    await user.click(screen.getByTestId('wizard-next'));
    await user.click(screen.getByTestId('wizard-next'));
    await screen.findByTestId('wizard-step-priorities');
    // And it does NOT re-ask for an identical plan: the answers have not changed, so the
    // signature the planner keys on has not either.
    expect(mockPost).not.toHaveBeenCalledWith(
      'entity-views/wizard/plan',
      expect.objectContaining({ entityTypeId: 'sports_game' })
    );
  });
});

// The review step

describe('the review step', () => {
  it('names the deciding signals and the precedence that ranked the rest below', async () => {
    const user = userEvent.setup();
    renderWizard();
    await goToReview(user);

    // Scoped to the recommendation card: the same signal also chips the section it justified,
    // and a document-wide query would pass on either one.
    const card = screen.getByTestId('wizard-recommendation');
    expect(card).toHaveTextContent('entities:VIEW_BUILDER.WIZARD.SIGNAL.INTERVAL_FIELDS');
    expect(card).toHaveTextContent('entities:VIEW_BUILDER.WIZARD.SIGNAL.PARTICIPANT_RELATIONSHIPS');
    expect(card).toHaveTextContent('entities:VIEW_BUILDER.WIZARD.REVIEW.PRECEDENCE:hierarchy');
  });

  it('says when the author overrode the engine, and what the engine said', async () => {
    mockPost.mockImplementation((url: string) => {
      if (url === 'entity-views/wizard/plan') {
        return Promise.resolve({
          data: plan({
            chosen: {
              archetype: 'media',
              baseTemplate: 'entity-view-archetype-media',
              entryId: 'entity-view-archetype-media',
              version: '1.0.0',
              override: true,
            },
          }),
        });
      }
      return Promise.resolve({ data: {} });
    });
    const user = userEvent.setup();
    renderWizard();
    await goToReview(user);

    // The recommendation card must not present the author's own choice back to them as the
    // platform's recommendation.
    expect(
      screen.getByText(
        'entities:VIEW_BUILDER.WIZARD.REVIEW.OVERRIDE:entities:VIEW_BUILDER.WIZARD.ARCHETYPE.EVENT'
      )
    ).toBeInTheDocument();
  });

  it('renders one row per planned section, each with its chip', async () => {
    const user = userEvent.setup();
    renderWizard();
    await goToReview(user);

    expect(screen.getByTestId('wizard-section-schedule')).toBeInTheDocument();
    expect(screen.getByTestId('wizard-section-assets')).toBeInTheDocument();
    // A hidden row wears its hidden REASON, not the signal it lacks.
    expect(
      screen.getByText('entities:VIEW_BUILDER.WIZARD.HIDDEN_REASON.NO_GEO_FIELD')
    ).toBeInTheDocument();
  });

  it('always renders the header row, which cannot be toggled', async () => {
    // The header is a TOP-LEVEL block, not a section. Leaving it out of a list the author
    // reads as "what my page will contain" would understate the draft.
    const user = userEvent.setup();
    renderWizard();
    await goToReview(user);
    expect(screen.getByText('entities:VIEW_BUILDER.WIZARD.REVIEW.HEADER_ROW')).toBeInTheDocument();
    expect(screen.getByText('entities:VIEW_BUILDER.WIZARD.REVIEW.ALWAYS')).toBeInTheDocument();
  });

  it('counts the VISIBLE INCLUDED sections beside the CTA, not the plan rows', async () => {
    // The mockup says "8 sections" beside a plan whose eighth row is hidden and off. The
    // spine's visible-section count wins — a hidden row is not on the page.
    const user = userEvent.setup();
    renderWizard();
    await goToReview(user);
    expect(screen.getByTestId('wizard-cta-note')).toHaveTextContent(
      'entities:VIEW_BUILDER.WIZARD.CTA.NOTE:2'
    );
  });

  it('renders the also-configured cards and the server explanation verbatim', async () => {
    const user = userEvent.setup();
    renderWizard();
    await goToReview(user);

    expect(screen.getByTestId('wizard-also-configured')).toBeInTheDocument();
    expect(screen.getByText('hasParticipant', { exact: false })).toBeInTheDocument();
    // Not paraphrased: a client that re-worded it would be a second author of the
    // explanation, free to describe a plan it did not compute.
    expect(
      screen.getByText('Recommended the event archetype because it declares a time interval.', {
        exact: false,
      })
    ).toBeInTheDocument();
  });

  it('shows the honest can not-bind note when the type cannot support something', async () => {
    const user = userEvent.setup();
    renderWizard();
    await goToReview(user);
    expect(screen.getByTestId('wizard-cannot-bind')).toBeInTheDocument();
  });

  it('shows NO can not-bind note when everything binds', async () => {
    // The note must not manufacture a worry.
    mockPost.mockImplementation((url: string) =>
      url === 'entity-views/wizard/plan'
        ? Promise.resolve({ data: plan({ cannotBind: [], sections: [section()] }) })
        : Promise.resolve({ data: {} })
    );
    const user = userEvent.setup();
    renderWizard();
    await goToReview(user);
    expect(screen.queryByTestId('wizard-cannot-bind')).not.toBeInTheDocument();
  });

  it('refuses the CTA when the plan needs values only a person can supply', async () => {
    mockPost.mockImplementation((url: string) =>
      url === 'entity-views/wizard/plan'
        ? Promise.resolve({
            data: plan({ instantiable: false, unresolvedPlaceholders: ['title_field'] }),
          })
        : Promise.resolve({ data: {} })
    );
    const user = userEvent.setup();
    renderWizard();
    await goToReview(user);

    expect(screen.getByTestId('wizard-create')).toBeDisabled();
    expect(
      screen.getByText('entities:VIEW_BUILDER.WIZARD.CTA.NOT_INSTANTIABLE')
    ).toBeInTheDocument();
  });
});

// Creating the draft

describe('the CTA', () => {
  it('sends ANSWERS and the toggle state — never a composed definition', async () => {
    const user = userEvent.setup();
    renderWizard();
    await goToReview(user);
    await user.click(screen.getByTestId('wizard-create'));

    await waitFor(() =>
      expect(mockPost.mock.calls.some(([url]) => url === 'entity-views/wizard/draft')).toBe(true)
    );
    const [, body] = mockPost.mock.calls.find(([url]) => url === 'entity-views/wizard/draft') as [
      string,
      Record<string, unknown>,
    ];

    expect(body.entityTypeId).toBe('sports_game');
    expect(body.answers).toMatchObject({ startingPoint: 'template' });
    // The plan's HIDDEN section (`venue`) must not travel as an author exclusion: it ships
    // inert so it can switch itself on later. Sending it would delete it from the draft.
    expect(body.excludeSections).toEqual([]);
    expect(body).not.toHaveProperty('definition');
    expect(body).not.toHaveProperty('sections');
  });

  it('sends a section the author actually turned off', async () => {
    const user = userEvent.setup();
    renderWizard();
    await goToReview(user);
    await user.click(
      screen.getByLabelText('entities:VIEW_BUILDER.WIZARD.REVIEW.INCLUDE_ARIA:assets')
    );
    await user.click(screen.getByTestId('wizard-create'));

    await waitFor(() =>
      expect(mockPost.mock.calls.some(([url]) => url === 'entity-views/wizard/draft')).toBe(true)
    );
    const [, body] = mockPost.mock.calls.find(([url]) => url === 'entity-views/wizard/draft') as [
      string,
      Record<string, unknown>,
    ];
    expect(body.excludeSections).toEqual(['assets']);
  });

  it('lands the author in the editor on the draft it created', async () => {
    const user = userEvent.setup();
    renderWizard();
    await goToReview(user);
    await user.click(screen.getByTestId('wizard-create'));

    await waitFor(() => expect(onOpenEditor).toHaveBeenCalledWith('sports_game'));
    expect(mockToast.success).toHaveBeenCalledWith('entities:VIEW_BUILDER.WIZARD.TOAST.CREATED');
  });

  it('reports a refused create and does NOT navigate', async () => {
    mockPost.mockImplementation((url: string) => {
      if (url === 'entity-views/wizard/plan') return Promise.resolve({ data: plan() });
      return Promise.reject(new Error('ENTITYVIEW-004'));
    });
    const user = userEvent.setup();
    renderWizard();
    await goToReview(user);
    await user.click(screen.getByTestId('wizard-create'));

    await waitFor(() =>
      expect(mockToast.error).toHaveBeenCalledWith(
        'entities:VIEW_BUILDER.WIZARD.TOAST.CREATE_FAILED'
      )
    );
    expect(onOpenEditor).not.toHaveBeenCalled();
  });
});

// Save & finish later, and resume

describe('save and finish later', () => {
  it('writes the answers row and creates NO draft', async () => {
    // The whole point of the step is to leave WITHOUT creating one — minting a draft to
    // hold answers is the empty-canvas outcome the wizard exists to prevent.
    const user = userEvent.setup();
    renderWizard();
    await screen.findByTestId('wizard');
    await user.click(screen.getByTestId('wizard-save-later'));

    await waitFor(() =>
      expect(mockPut).toHaveBeenCalledWith(
        'entity-views/sports_game/wizard',
        expect.objectContaining({ answers: expect.any(Object), step: 'start' })
      )
    );
    expect(mockPost).not.toHaveBeenCalledWith('entity-views/wizard/draft', expect.anything());
    expect(onExit).toHaveBeenCalled();
  });

  it('presents no revision on the first save and the returned one afterwards', async () => {
    // The occ token has to come from the server's own answer; inventing one would make the
    // second save a conflict the author cannot explain.
    const user = userEvent.setup();
    renderWizard();
    await screen.findByTestId('wizard');
    await user.click(screen.getByTestId('wizard-save-later'));
    await waitFor(() => expect(mockPut).toHaveBeenCalled());
    expect(mockPut.mock.calls[0][1]).toMatchObject({ revision: null });
  });

  it('reports a failed save and stays put', async () => {
    mockPut.mockRejectedValue(new Error('ENTITYVIEW-029'));
    const user = userEvent.setup();
    renderWizard();
    await screen.findByTestId('wizard');
    await user.click(screen.getByTestId('wizard-save-later'));

    await waitFor(() =>
      expect(mockToast.error).toHaveBeenCalledWith('entities:VIEW_BUILDER.WIZARD.TOAST.SAVE_FAILED')
    );
    expect(onExit).not.toHaveBeenCalled();
  });
});

describe('resume', () => {
  it('offers to pick up saved answers, and lands on the saved step', async () => {
    mockGet.mockImplementation((url: string) =>
      url.endsWith('/wizard')
        ? Promise.resolve({ data: progress() })
        : Promise.resolve({ data: {} })
    );
    const user = userEvent.setup();
    renderWizard();

    expect(await screen.findByTestId('wizard-resume')).toBeInTheDocument();
    expect(screen.getByText('entities:VIEW_BUILDER.WIZARD.RESUME.TITLE')).toBeInTheDocument();
    // No draft exists, so open-existing is not offered — an option that cannot work is
    // worse than one that is absent.
    expect(screen.queryByTestId('wizard-resume-open-existing-draft')).not.toBeInTheDocument();

    await user.click(screen.getByTestId('wizard-resume-continue'));
    expect(await screen.findByTestId('wizard-review')).toBeInTheDocument();
  });

  it('offers open-existing and discard-and-recreate once a draft exists', async () => {
    mockGet.mockImplementation((url: string) =>
      url.endsWith('/wizard')
        ? Promise.resolve({
            data: progress({ hasDraft: true, draftGenerationProvenance: 'wizard' }),
          })
        : Promise.resolve({ data: {} })
    );
    renderWizard();

    expect(await screen.findByTestId('wizard-resume-open-existing-draft')).toBeInTheDocument();
    expect(screen.getByTestId('wizard-resume-discard-and-recreate')).toBeInTheDocument();
    expect(
      screen.getByText('entities:VIEW_BUILDER.WIZARD.RESUME.DRAFT_FROM_WIZARD_BODY:sam@example.com')
    ).toBeInTheDocument();
  });

  it('opening the existing draft navigates and deletes NOTHING', async () => {
    mockGet.mockImplementation((url: string) =>
      url.endsWith('/wizard')
        ? Promise.resolve({ data: progress({ hasDraft: true }) })
        : Promise.resolve({ data: {} })
    );
    const user = userEvent.setup();
    renderWizard();
    await user.click(await screen.findByTestId('wizard-resume-open-existing-draft'));

    expect(onOpenEditor).toHaveBeenCalledWith('sports_game');
    expect(mockDelete).not.toHaveBeenCalled();
  });

  it('discard-and-recreate does not delete the draft before the plan is approved', async () => {
    // The existing draft has to go before a new one can exist, and that is the server's 409
    // to report at the CTA. Deleting here would destroy the author's work in exchange for a
    // plan they have not seen yet.
    mockGet.mockImplementation((url: string) =>
      url.endsWith('/wizard')
        ? Promise.resolve({ data: progress({ hasDraft: true }) })
        : Promise.resolve({ data: {} })
    );
    const user = userEvent.setup();
    renderWizard();
    await user.click(await screen.findByTestId('wizard-resume-discard-and-recreate'));

    expect(mockDelete).not.toHaveBeenCalled();
    expect(onOpenEditor).not.toHaveBeenCalled();
    expect(await screen.findByTestId('wizard-review')).toBeInTheDocument();
  });

  it('discards the saved answers on request and leaves', async () => {
    mockGet.mockImplementation((url: string) =>
      url.endsWith('/wizard')
        ? Promise.resolve({ data: progress() })
        : Promise.resolve({ data: {} })
    );
    const user = userEvent.setup();
    renderWizard();
    await user.click(await screen.findByTestId('wizard-resume-discard'));

    await waitFor(() => expect(mockDelete).toHaveBeenCalledWith('entity-views/sports_game/wizard'));
    expect(onExit).toHaveBeenCalled();
  });

  it('does not prompt at all when there is nothing saved', async () => {
    renderWizard();
    await screen.findByTestId('wizard-step-start');
    expect(screen.queryByTestId('wizard-resume')).not.toBeInTheDocument();
  });
});

// The defects the adversarial review found

describe('the affordances that used to lie', () => {
  it('locks the toggle on a rule-hidden row and says why', async () => {
    // It filtered out of `excludedSectionIds` and never counted, so the switch moved and the
    // draft ignored it — in BOTH directions. Turning a hidden row on would also have shipped
    // an invisible section with a broken binding.
    const user = userEvent.setup();
    renderWizard();
    await goToReview(user);

    const venue = screen.getByTestId('wizard-section-venue');
    expect(
      within(venue).getByLabelText('entities:VIEW_BUILDER.WIZARD.REVIEW.INCLUDE_ARIA:venue')
    ).toBeDisabled();
    expect(venue).toHaveTextContent('entities:VIEW_BUILDER.WIZARD.REVIEW.HIDDEN_LOCKED');
  });

  it('locks the toggle on an answer-excluded row and points at the step that owns it', async () => {
    mockPost.mockImplementation((url: string) =>
      url === 'entity-views/wizard/plan'
        ? Promise.resolve({
            data: plan({
              sections: [
                section({ sectionId: 'schedule' }),
                section({
                  sectionId: 'graph',
                  component: 'graph-launcher',
                  isContent: false,
                  excludedByAnswer: true,
                  excludedReason: 'graphExplorationNotWanted',
                  includedByDefault: false,
                }),
              ],
            }),
          })
        : Promise.resolve({ data: {} })
    );
    const user = userEvent.setup();
    renderWizard();
    await goToReview(user);

    const graph = screen.getByTestId('wizard-section-graph');
    expect(
      within(graph).getByLabelText('entities:VIEW_BUILDER.WIZARD.REVIEW.INCLUDE_ARIA:graph')
    ).toBeDisabled();
    expect(graph).toHaveTextContent('entities:VIEW_BUILDER.WIZARD.REVIEW.EXCLUDED_LOCKED');
  });

  it('refuses the CTA while the plan is being rebuilt for newer answers', async () => {
    // Changing the base and pressing Create sent NEW answers with the OLD plan's
    // exclusions, which the server refuses.
    const user = userEvent.setup();
    renderWizard();
    await goToReview(user);
    expect(screen.getByTestId('wizard-create')).not.toBeDisabled();

    // A plan that never resolves leaves the wizard holding a stale one.
    mockPost.mockImplementation((url: string) =>
      url === 'entity-views/wizard/plan' ? new Promise(() => {}) : Promise.resolve({ data: {} })
    );
    await user.click(screen.getByTestId('wizard-change-usage'));
    await user.click(await screen.findByLabelText(/GRAPH_LABEL/));
    await user.click(screen.getByTestId('wizard-next'));

    await waitFor(() => expect(screen.getByTestId('wizard-create')).toBeDisabled());
    expect(screen.getByText('entities:VIEW_BUILDER.WIZARD.CTA.PLAN_STALE')).toBeInTheDocument();
  });

  it('refuses the CTA when a draft already exists, and names the remedy', async () => {
    // The plan route computes `hasDraft` for exactly this; the CTA used to ignore it and
    // 409 instead.
    mockPost.mockImplementation((url: string) =>
      url === 'entity-views/wizard/plan'
        ? Promise.resolve({ data: plan({ hasDraft: true }) })
        : Promise.resolve({ data: {} })
    );
    const user = userEvent.setup();
    renderWizard();
    await goToReview(user);

    expect(screen.getByTestId('wizard-create')).toBeDisabled();
    expect(screen.getByText('entities:VIEW_BUILDER.WIZARD.CTA.DRAFT_EXISTS')).toBeInTheDocument();
  });

  it('discard-and-recreate deletes the draft AT THE CTA, then creates', async () => {
    // Deleting on the resume click would take the author's work in exchange for a plan they
    // had not seen; never deleting at all made the option a generic 409.
    mockGet.mockImplementation((url: string) =>
      url.endsWith('/wizard')
        ? Promise.resolve({ data: progress({ hasDraft: true }) })
        : Promise.resolve({ data: {} })
    );
    mockPost.mockImplementation((url: string) => {
      if (url === 'entity-views/wizard/plan') {
        return Promise.resolve({ data: plan({ hasDraft: true }) });
      }
      return Promise.resolve({
        data: { entityTypeId: 'sports_game', revision: 1, definition: {} },
      });
    });
    const user = userEvent.setup();
    renderWizard();

    await user.click(await screen.findByTestId('wizard-resume-discard-and-recreate'));
    const review = await screen.findByTestId('wizard-review');
    expect(review).toBeInTheDocument();
    // Nothing deleted YET — the author has only chosen; they have not approved the plan.
    expect(mockDelete).not.toHaveBeenCalled();
    // And the CTA is offered despite `hasDraft`, because replacing it is the choice made.
    expect(screen.getByTestId('wizard-create')).not.toBeDisabled();

    await user.click(screen.getByTestId('wizard-create'));
    await waitFor(() => {
      const created = mockPost.mock.calls.find(([url]) => url === 'entity-views/wizard/draft');
      expect(created?.[1]).toMatchObject({ replaceExistingDraft: true });
    });
    // No client-side delete at all: ONE request, gated by the server's own validation. A
    // delete issued from here would leave the author with neither draft the moment the definition
    // gate refused the create.
    expect(mockDelete).not.toHaveBeenCalledWith('entity-views/sports_game/draft');
    expect(onOpenEditor).toHaveBeenCalledWith('sports_game');
  });

  it('a plain create never asks for a replace', async () => {
    const user = userEvent.setup();
    renderWizard();
    await goToReview(user);
    await user.click(screen.getByTestId('wizard-create'));

    await waitFor(() => {
      const created = mockPost.mock.calls.find(([url]) => url === 'entity-views/wizard/draft');
      expect(created?.[1]).toMatchObject({ replaceExistingDraft: false });
    });
  });

  it('the graph card follows the include toggle, not just the plan', async () => {
    // The card read `graphDefault.enabled` alone, so turning the launcher off left it saying
    // "enabled, depth 2" beside a draft the composer was about to ship with the block off.
    mockPost.mockImplementation((url: string) =>
      url === 'entity-views/wizard/plan'
        ? Promise.resolve({
            data: plan({
              sections: [
                section({ sectionId: 'schedule' }),
                section({ sectionId: 'graph', component: 'graph-launcher', isContent: false }),
              ],
            }),
          })
        : Promise.resolve({ data: {} })
    );
    const user = userEvent.setup();
    renderWizard();
    await goToReview(user);
    expect(screen.getByTestId('wizard-graph-card')).toHaveTextContent(
      'entities:VIEW_BUILDER.WIZARD.REVIEW.GRAPH_ON'
    );

    await user.click(
      screen.getByLabelText('entities:VIEW_BUILDER.WIZARD.REVIEW.INCLUDE_ARIA:graph')
    );
    expect(screen.getByTestId('wizard-graph-card')).toHaveTextContent(
      'entities:VIEW_BUILDER.WIZARD.REVIEW.GRAPH_OFF'
    );
  });

  it('withholds discard-and-recreate from an author who cannot delete the draft', async () => {
    Object.assign(permissions, { canDelete: false });
    mockGet.mockImplementation((url: string) =>
      url.endsWith('/wizard')
        ? Promise.resolve({ data: progress({ hasDraft: true }) })
        : Promise.resolve({ data: {} })
    );
    renderWizard();

    expect(await screen.findByTestId('wizard-resume-open-existing-draft')).toBeInTheDocument();
    expect(screen.queryByTestId('wizard-resume-discard-and-recreate')).not.toBeInTheDocument();
  });

  it('names the server rule when the gate refuses the create', async () => {
    mockPost.mockImplementation((url: string) => {
      if (url === 'entity-views/wizard/plan') return Promise.resolve({ data: plan() });
      // The shape `ApiError` ACTUALLY has: the client flattens the envelope onto the error,
      // so `code` / `message` / `details` sit at the top level — which is how the sibling
      // `ViewBuilderRoute` reads `error.details`. This test first invented
      // `error.response.data.error`, a shape the client never produces, so the reader
      // returned `null` for every real refusal while the suite stayed green.
      return Promise.reject(
        Object.assign(new Error('Unprocessable entity'), {
          status: 422,
          code: 'ENTITYVIEW-010',
          details: {
            errors: [{ code: 'ENTITYVIEW-019', message: 'relationship type unknown' }],
          },
        })
      );
    });
    const user = userEvent.setup();
    renderWizard();
    await goToReview(user);
    await user.click(screen.getByTestId('wizard-create'));

    await waitFor(() =>
      expect(mockToast.error).toHaveBeenCalledWith(
        'entities:VIEW_BUILDER.WIZARD.TOAST.CREATE_REFUSED:ENTITYVIEW-019 — relationship type unknown'
      )
    );
  });

  it('refuses rather than presenting a fresh wizard when the progress read fails', async () => {
    // The reader maps 404 to `null` precisely so a transport failure and "nothing saved"
    // stay apart. Starting fresh on a 403 hides the author's work and then overwrites it.
    mockGet.mockImplementation((url: string) =>
      url.endsWith('/wizard') ? Promise.reject({ status: 403 }) : Promise.resolve({ data: {} })
    );
    renderWizard();

    expect(await screen.findByTestId('wizard-progress-error')).toBeInTheDocument();
    expect(screen.queryByTestId('wizard-step-start')).not.toBeInTheDocument();
  });

  it('cannot save progress before the revision has been read', async () => {
    // Saving first presents `revision: null`, which the server treats as create-on-absence
    // and refuses — reported to the author as "your work was not saved".
    let resolveRead: (value: unknown) => void = () => {};
    mockGet.mockImplementation((url: string) =>
      url.endsWith('/wizard')
        ? new Promise((resolve) => {
            resolveRead = resolve;
          })
        : Promise.resolve({ data: {} })
    );
    renderWizard();

    const save = await screen.findByTestId('wizard-save-later');
    expect(save).toBeDisabled();

    resolveRead({ data: progress() });
    await waitFor(() => expect(screen.getByTestId('wizard-save-later')).not.toBeDisabled());
  });

  it('saves the review step include toggles and restores them on resume', async () => {
    const user = userEvent.setup();
    renderWizard();
    await goToReview(user);
    await user.click(
      screen.getByLabelText('entities:VIEW_BUILDER.WIZARD.REVIEW.INCLUDE_ARIA:assets')
    );
    await user.click(screen.getByTestId('wizard-save-later'));

    await waitFor(() =>
      expect(mockPut).toHaveBeenCalledWith(
        'entity-views/sports_game/wizard',
        expect.objectContaining({ excludeSections: ['assets'] })
      )
    );
  });

  it('the base selector also sets the starting point, so it is never a no-op', async () => {
    // `base_for_answers` reads `startingPoint` FIRST and returns the custom archetype for a
    // `blank` start, before `kind` is consulted. So on a blank start the selector set an
    // answer the server ignored — while the card still said "you chose this base" beside an
    // archetype the author had not picked. Starting from BLANK is what makes this test see
    // it: from `template` the starting point is already right and the assertion is vacuous.
    const user = userEvent.setup();
    renderWizard();
    await user.click(await screen.findByRole('radio', { name: /PATH\.BLANK/ }));
    await goToReview(user);

    await user.click(screen.getByRole('button', { name: /BASE_SELECT_ARIA/ }));
    await user.click(await screen.findByRole('option', { name: /ARCHETYPE\.MEDIA/ }));

    await waitFor(() => {
      const planned = mockPost.mock.calls.filter(([url]) => url === 'entity-views/wizard/plan');
      const last = planned[planned.length - 1][1] as { answers: Record<string, unknown> };
      expect(last.answers.kind).toBe('media');
      expect(last.answers.startingPoint).toBe('template');
    });
  });

  it('warns about the publish gate when everything included is chrome', async () => {
    // Rules 024/025 are publish-only, so the draft IS created and can never be published.
    mockPost.mockImplementation((url: string) =>
      url === 'entity-views/wizard/plan'
        ? Promise.resolve({
            data: plan({
              sections: [
                section({ sectionId: 'graph', component: 'graph-launcher', isContent: false }),
              ],
              cannotBind: [],
            }),
          })
        : Promise.resolve({ data: {} })
    );
    const user = userEvent.setup();
    renderWizard();
    await goToReview(user);

    expect(screen.getByTestId('wizard-publish-prerequisite')).toHaveTextContent(
      'entities:VIEW_BUILDER.WIZARD.CTA.NO_CONTENT_SECTION'
    );
  });

  it('confesses a header title the type does not declare', async () => {
    mockPost.mockImplementation((url: string) =>
      url === 'entity-views/wizard/plan'
        ? Promise.resolve({ data: plan({ headerUnbindable: 'gameTitle' }) })
        : Promise.resolve({ data: {} })
    );
    const user = userEvent.setup();
    renderWizard();
    await goToReview(user);

    expect(screen.getByTestId('wizard-header-unbindable')).toBeInTheDocument();
  });

  it('sends only the ordering PREFIX the author moved', async () => {
    // Sending the whole list made every section a stated priority and turned the untouched
    // tail into stale ids on the next base change.
    const user = userEvent.setup();
    renderWizard();
    await user.click(await screen.findByTestId('wizard-next'));
    await user.click(screen.getByTestId('wizard-next'));
    await screen.findByTestId('wizard-step-priorities');

    // Move the FIRST row down. The moved prefix is the first two positions; `venue` keeps
    // the plan's own place and must NOT travel as a stated priority — moving the last row
    // instead would make the prefix the whole list and the assertion vacuous.
    await user.click(
      screen.getByLabelText('entities:VIEW_BUILDER.WIZARD.PRIORITIES.MOVE_DOWN:schedule')
    );

    await waitFor(() => {
      const planned = mockPost.mock.calls.filter(([url]) => url === 'entity-views/wizard/plan');
      const last = planned[planned.length - 1][1] as { answers: { priorities: string[] } };
      expect(last.answers.priorities).toEqual(['assets', 'schedule']);
    });
  });

  it('restores the saved include toggles onto the resumed plan', async () => {
    // "Save & finish later" from the review step stored them precisely so the resume would
    // not switch those sections back on.
    mockGet.mockImplementation((url: string) =>
      url.endsWith('/wizard')
        ? Promise.resolve({ data: progress({ excludeSections: ['assets'] }) })
        : Promise.resolve({ data: {} })
    );
    const user = userEvent.setup();
    renderWizard();
    await user.click(await screen.findByTestId('wizard-resume-continue'));
    await screen.findByTestId('wizard-review');

    const assets = screen.getByLabelText('entities:VIEW_BUILDER.WIZARD.REVIEW.INCLUDE_ARIA:assets');
    await waitFor(() => expect(assets).not.toBeChecked());
    // And the count the CTA promises reflects it — one of the two content sections is out.
    expect(screen.getByTestId('wizard-cta-note')).toHaveTextContent(
      'entities:VIEW_BUILDER.WIZARD.CTA.NOTE:1'
    );
  });

  it('sends NO ordering answer when the author moved nothing', async () => {
    // An untouched ordering step must not claim every section as a priority.
    const user = userEvent.setup();
    renderWizard();
    await user.click(await screen.findByTestId('wizard-next'));
    await user.click(screen.getByTestId('wizard-next'));
    await screen.findByTestId('wizard-step-priorities');
    await user.click(screen.getByTestId('wizard-next'));

    await waitFor(() => {
      const planned = mockPost.mock.calls.filter(([url]) => url === 'entity-views/wizard/plan');
      const last = planned[planned.length - 1][1] as { answers: { priorities: string[] } };
      expect(last.answers.priorities).toEqual([]);
    });
  });
});

// The AI path

describe('the AI path', () => {
  /** Serve a plan that reports the deployment's model seam as configured. */
  function withModelConfigured() {
    mockPost.mockImplementation((url: string) => {
      if (url === 'entity-views/wizard/plan') {
        return Promise.resolve({ data: plan({ aiGenerationAvailable: true }) });
      }
      if (url === 'entity-views/wizard/generate')
        return Promise.resolve(generated('generated', true));
      if (url === 'entity-views/wizard/draft') {
        return Promise.resolve({
          data: { entityTypeId: 'sports_game', revision: 1, definition: {} },
        });
      }
      return Promise.resolve({ data: {} });
    });
  }

  it('is selectable only once the plan says a model is configured', async () => {
    const user = userEvent.setup();
    withModelConfigured();
    renderWizard();

    const ai = await screen.findByRole('radio', { name: /PATH\.AI/ });
    await waitFor(() => expect(ai).not.toBeDisabled());
    // And the "not configured" tag is gone, because it would now be false.
    expect(screen.queryByTestId('wizard-ai-unconfigured')).not.toBeInTheDocument();
    await user.click(ai);
    expect(ai).toBeChecked();
  });

  it('stays disabled on a deployment with no model, without hiding the path', async () => {
    // A4-5 applied to a capability: offering a path guaranteed to fall back to the rules
    // draft tells an author something false about what this platform can do. Hiding it
    // instead would make the wizard look like it has two paths, which is false.
    renderWizard();

    const ai = await screen.findByRole('radio', { name: /PATH\.AI/ });
    await waitFor(() => expect(ai).toBeDisabled());
    expect(await screen.findByTestId('wizard-ai-unconfigured')).toBeInTheDocument();
  });

  it('plans the FALLBACK, never asking the server for a plan it refuses', async () => {
    // `POST wizard/plan` refuses `startingPoint: 'ai'` — there is no deterministic plan for
    // it. The surface substitutes `template` with the same `kind`, which is exactly what the
    // server's own `base_for_answers(..., ai_falls_back=True)` resolves to, so the review
    // step shows the guaranteed rules-draft floor. Sending `ai` here would 400 the review step.
    const user = userEvent.setup();
    withModelConfigured();
    renderWizard();
    await goToAiReview(user);

    const planCalls = mockPost.mock.calls.filter(([url]) => url === 'entity-views/wizard/plan');
    expect(planCalls.length).toBeGreaterThan(0);
    for (const [, body] of planCalls) {
      expect((body as { answers: { startingPoint: string } }).answers.startingPoint).toBe(
        'template'
      );
    }
  });

  it('does not re-plan when the author only switches template ⇄ AI', async () => {
    // The planner keys on the SUBSTITUTED answers, so the two starting points produce one
    // signature. Re-requesting an identical plan would make the review step flash stale for
    // no reason the author caused.
    const user = userEvent.setup();
    withModelConfigured();
    renderWizard();
    const ai = await screen.findByRole('radio', { name: /PATH\.AI/ });
    await waitFor(() => expect(ai).not.toBeDisabled());
    const before = mockPost.mock.calls.filter(([url]) => url === 'entity-views/wizard/plan').length;

    await user.click(ai);

    await waitFor(() => expect(ai).toBeChecked());
    expect(mockPost.mock.calls.filter(([url]) => url === 'entity-views/wizard/plan').length).toBe(
      before
    );
  });

  it('settles after a later answer change on the AI path, and leaves the CTA live', async () => {
    // The signature STORED and the signature COMPARED have to be the same one. If the planner
    // stored the raw answers (with `ai`) while the comparison used the substituted ones, they
    // could never agree once the author was on the AI path: the effect would re-plan on every
    // render — an unbounded request loop — and `isPlanStale` would disable the CTA forever.
    //
    // The straightforward "does it re-plan on a toggle" row above cannot see that: it holds
    // `startingPoint` as the only change, and the two signatures happen to coincide there. It
    // takes a SECOND answer change while on the AI path to separate them.
    const user = userEvent.setup();
    withModelConfigured();
    renderWizard();
    const ai = await screen.findByRole('radio', { name: /PATH\.AI/ });
    await waitFor(() => expect(ai).not.toBeDisabled());
    await user.click(ai);

    for (let i = 0; i < 3; i += 1) {
      await user.click(await screen.findByTestId('wizard-next'));
    }
    await user.click(await screen.findByRole('switch', { name: /USAGE\.SCANNING_LABEL/ }));
    await user.click(await screen.findByTestId('wizard-next'));
    await screen.findByTestId('wizard-review');

    const cta = await screen.findByTestId('wizard-generate');
    await waitFor(() => expect(cta).not.toBeDisabled());
    // And the plan request count has SETTLED — it is not still climbing.
    const settled = mockPost.mock.calls.filter(
      ([url]) => url === 'entity-views/wizard/plan'
    ).length;
    await new Promise((resolve) => setTimeout(resolve, 50));
    expect(mockPost.mock.calls.filter(([url]) => url === 'entity-views/wizard/plan').length).toBe(
      settled
    );
  });

  it('labels the plan as the FALLBACK, not as what the model will write', async () => {
    const user = userEvent.setup();
    withModelConfigured();
    renderWizard();
    await goToAiReview(user);

    const notice = await screen.findByTestId('wizard-generate-notice');
    expect(notice).toHaveTextContent('entities:VIEW_BUILDER.WIZARD.GENERATE.NOTICE_TITLE');
    expect(notice).toHaveTextContent('entities:VIEW_BUILDER.WIZARD.GENERATE.NOTICE_BODY');
  });

  it('DISABLES the include switches, because the model chooses the sections', async () => {
    // `POST wizard/generate` has no `excludeSections` field — the model composes the
    // document. Live switches would let an author turn six sections off and receive a draft
    // containing all six, with the notice above promising this plan was what they would get.
    // A control that changes nothing is the dead affordance this feature's model exists to
    // stop, so it is disabled WITH a reason on screen rather than left moving.
    const user = userEvent.setup();
    withModelConfigured();
    renderWizard();
    await goToAiReview(user);

    const toggles = screen.getAllByRole('switch', {
      name: /REVIEW\.INCLUDE_ARIA/,
    });
    expect(toggles.length).toBeGreaterThan(0);
    for (const toggle of toggles) expect(toggle).toBeDisabled();
    expect(await screen.findByTestId('wizard-generate-notice')).toHaveTextContent(
      'entities:VIEW_BUILDER.WIZARD.GENERATE.NOTICE_TOGGLES'
    );
  });

  it('leaves the include switches LIVE on the deterministic path', async () => {
    // The counterweight: the disable above must be scoped to generate mode. Without this row
    // a change that disabled them everywhere would pass.
    const user = userEvent.setup();
    withModelConfigured();
    renderWizard();
    await goToReview(user);

    const toggles = screen.getAllByRole('switch', { name: /REVIEW\.INCLUDE_ARIA/ });
    expect(toggles.some((toggle) => !(toggle as HTMLInputElement).disabled)).toBe(true);
  });

  it('swaps the CTA for Generate and posts ANSWERS, never a definition', async () => {
    const user = userEvent.setup();
    withModelConfigured();
    renderWizard();
    await goToAiReview(user);

    const cta = await screen.findByTestId('wizard-generate');
    expect(cta).toHaveTextContent('entities:VIEW_BUILDER.WIZARD.GENERATE.CTA');
    expect(screen.queryByTestId('wizard-create')).not.toBeInTheDocument();

    await user.click(cta);

    await waitFor(() =>
      expect(mockPost).toHaveBeenCalledWith(
        'entity-views/wizard/generate',
        expect.objectContaining({
          entityTypeId: 'sports_game',
          answers: expect.objectContaining({ startingPoint: 'ai' }),
        })
      )
    );
    const [, body] = mockPost.mock.calls.find(
      ([url]) => url === 'entity-views/wizard/generate'
    ) as [string, Record<string, unknown>];
    // The determinism claim is about the SERVER composing. A definition here would make
    // "AI-generated" a label this file asserted.
    expect(body).not.toHaveProperty('definition');
    // And it does NOT send the include toggles: they describe the fallback plan, and the
    // model composes the document. The server's request model has no field for them.
    expect(body).not.toHaveProperty('excludeSections');
  });

  it('reports a model-composed draft as a success and opens the editor', async () => {
    const user = userEvent.setup();
    withModelConfigured();
    renderWizard();
    await goToAiReview(user);

    await user.click(await screen.findByTestId('wizard-generate'));

    await waitFor(() =>
      expect(mockToast.success).toHaveBeenCalledWith(
        'entities:VIEW_BUILDER.WIZARD.GENERATE.OUTCOME.GENERATED'
      )
    );
    expect(onOpenEditor).toHaveBeenCalledWith('sports_game');
  });

  it('reports a repair as a success that says the model fixed it', async () => {
    const user = userEvent.setup();
    withModelConfigured();
    mockPost.mockImplementation((url: string) => {
      if (url === 'entity-views/wizard/plan') {
        return Promise.resolve({ data: plan({ aiGenerationAvailable: true }) });
      }
      if (url === 'entity-views/wizard/generate')
        return Promise.resolve(generated('repaired', true));
      return Promise.resolve({ data: {} });
    });
    renderWizard();
    await goToAiReview(user);

    await user.click(await screen.findByTestId('wizard-generate'));

    await waitFor(() =>
      expect(mockToast.success).toHaveBeenCalledWith(
        'entities:VIEW_BUILDER.WIZARD.GENERATE.OUTCOME.REPAIRED'
      )
    );
  });

  it.each([
    ['fell-back-invalid', 'FELL_BACK_INVALID'],
    ['fell-back-unparseable', 'FELL_BACK_UNPARSEABLE'],
    ['model-unavailable', 'MODEL_UNAVAILABLE'],
    ['stale-restart-exhausted', 'STALE_RESTART'],
  ])('reports the %s fallback as a fallback, NOT as a failure', async (outcome, key) => {
    // Nothing failed from the author's side: they have a valid draft, composed by rules
    // instead of by a model, and the sentence says which. Calling it an error would ask them
    // to retry something that already succeeded — and `onOpenEditor` still runs, because the
    // draft is there.
    const user = userEvent.setup();
    mockPost.mockImplementation((url: string) => {
      if (url === 'entity-views/wizard/plan') {
        return Promise.resolve({ data: plan({ aiGenerationAvailable: true }) });
      }
      if (url === 'entity-views/wizard/generate') return Promise.resolve(generated(outcome, false));
      return Promise.resolve({ data: {} });
    });
    renderWizard();
    await goToAiReview(user);

    await user.click(await screen.findByTestId('wizard-generate'));

    await waitFor(() =>
      expect(mockToast.warning).toHaveBeenCalledWith(
        `entities:VIEW_BUILDER.WIZARD.GENERATE.OUTCOME.${key}`
      )
    );
    expect(mockToast.error).not.toHaveBeenCalled();
    expect(onOpenEditor).toHaveBeenCalledWith('sports_game');
  });

  it('names the server rule when the generate call is REFUSED before the loop', async () => {
    // The only errors this route produces are the pre-loop refusals — a missing grant, an
    // existing draft, a stale answer vocabulary. There is no "the model failed" error, so a
    // generic toast here would be throwing away the only actionable message that exists.
    const user = userEvent.setup();
    mockPost.mockImplementation((url: string) => {
      if (url === 'entity-views/wizard/plan') {
        return Promise.resolve({ data: plan({ aiGenerationAvailable: true }) });
      }
      if (url === 'entity-views/wizard/generate') {
        return Promise.reject({
          code: 'ENTITYVIEW-004',
          message: 'A draft already exists for this entity type',
        });
      }
      return Promise.resolve({ data: {} });
    });
    renderWizard();
    await goToAiReview(user);

    await user.click(await screen.findByTestId('wizard-generate'));

    await waitFor(() => expect(mockToast.error).toHaveBeenCalled());
    expect(String(mockToast.error.mock.calls[0][0])).toContain('ENTITYVIEW-004');
  });

  it('falls back to the deterministic CTA when the deployment loses its model', async () => {
    // An author who picked AI on a deployment that then lost its alias must not be left
    // pressing a button that always fails over. `isGenerating` reads the PLAN's capability,
    // not the answer alone.
    const user = userEvent.setup();
    withModelConfigured();
    renderWizard();
    await goToAiReview(user);
    expect(await screen.findByTestId('wizard-generate')).toBeInTheDocument();

    // The next re-plan reports the seam as gone.
    mockPost.mockImplementation((url: string) => {
      if (url === 'entity-views/wizard/plan') {
        return Promise.resolve({ data: plan({ aiGenerationAvailable: false }) });
      }
      if (url === 'entity-views/wizard/draft') {
        return Promise.resolve({
          data: { entityTypeId: 'sports_game', revision: 1, definition: {} },
        });
      }
      return Promise.resolve({ data: {} });
    });
    await user.click(screen.getByTestId('wizard-change-usage'));
    await user.click(await screen.findByRole('switch', { name: /USAGE\.SCANNING_LABEL/ }));
    await user.click(await screen.findByTestId('wizard-next'));

    expect(await screen.findByTestId('wizard-create')).toBeInTheDocument();
    expect(screen.queryByTestId('wizard-generate')).not.toBeInTheDocument();
  });
});
