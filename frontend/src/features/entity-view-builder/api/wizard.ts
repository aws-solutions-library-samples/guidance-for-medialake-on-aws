/**
 * The guided-creation wizard's six reads and writes.
 *
 * Hand-written `useQuery`/`useMutation` over `api`, like its siblings `drafts.ts` and
 * `overview.ts` and for the same reason: none of this is a CRUD resource.
 *
 * ## The client never composes a definition
 *
 * `useWizardPlan` asks the server what draft it WOULD build; `useCreateWizardDraft` sends
 * the same answers and the include-toggle state and the server builds it from its own
 * rules. There is deliberately no client-side composition step in between, because the
 * review step's promise — "the same schema and the same answers always produce exactly
 * this draft" — is only true if the server is the one composing. A hook that posted a
 * definition assembled here would make that a claim about this file.
 *
 * That is why the plan is a MUTATION rather than a query despite writing nothing: it takes
 * a body (answers), it is re-run deliberately at each step, and its result must never be
 * served from a cache keyed on anything less than the whole answer set. A query keyed on
 * serialized answers would be a cache whose key is the entire input.
 *
 * ## Saved answers are not a draft
 *
 * `WIZARD` progress is its own occ-protected row holding ANSWERS. It is not part of the
 * definition contract (which is closed), and it is not a draft — "Save & finish later"
 * exists precisely so the author can leave WITHOUT creating one.
 */

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { api, type ApiResponse } from '@/shared/api';
import { logger } from '@/utils/logger';
import { viewDraftKeys, type ViewDraftDetail } from './drafts';
import { viewOverviewKeys } from './overview';

/** The four archetypes the deterministic rules can land on (`domain/wizard_rules.py`). */
export type WizardArchetype = 'hierarchy' | 'event' | 'media' | 'custom';

/** The three starting paths. `ai` is live where the seam is configured. */
export type WizardStartingPoint = 'blank' | 'template' | 'ai';

/**
 * What the author told the wizard.
 *
 * The same shape travels on all four write/read routes and is stored verbatim on the
 * WIZARD row, so a resume returns exactly what a save accepted.
 */
export interface WizardAnswers {
  startingPoint: WizardStartingPoint;
  /** The archetype the author says this is. `null` = "you decide" (the rules win). */
  kind: WizardArchetype | null;
  /** Section ids, most important first. Ids the base lacks come back as stale. */
  priorities: string[];
  graph: boolean;
  scanning: boolean;
}

/**
 * The answers a fresh wizard starts from.
 *
 * `scanning: false` is load-bearing, not arbitrary: it is the value that changes nothing.
 * It defaulted to `true`, which silently reordered the archetype on a run where the author
 * had answered nothing and then told them "you said this page is for quick scanning". An
 * explicit answer may re-compose a designed template; a default may not.
 */
export const EMPTY_WIZARD_ANSWERS: WizardAnswers = {
  startingPoint: 'template',
  kind: null,
  priorities: [],
  graph: true,
  scanning: false,
};

/** One planned section, with the signal that put it there and the reason it is off. */
export interface WizardPlanSection {
  sectionId: string;
  component: string;
  /** The schema signal that justified it — the review step's chip. */
  signal: string;
  /** Rule-hidden: this type cannot bind what the section wants. Ships inert. */
  hidden: boolean;
  hiddenReason?: string | null;
  /** Answer-excluded: the author said no. Never written to the definition. */
  excludedByAnswer: boolean;
  excludedReason?: string | null;
  /** Whether the include toggle starts on. */
  includedByDefault: boolean;
  /**
   * Whether this component counts as CONTENT for the publish gate's rule 025.
   *
   * The review step warns when everything included is chrome: rules 024/025 are
   * publish-only, so the create succeeds and the publish never can.
   */
  isContent: boolean;
  /** A reference removed so the section could ship publishable. */
  droppedBinding?: string | null;
  /** A binding re-pointed at this type's own fields. */
  reboundBinding?: string | null;
}

/** One honest can't-bind row. */
export interface WizardCannotBind {
  sectionId: string;
  component: string;
  reason?: string | null;
  /** `hidden` (ships inert) or `reference-removed` (ships, minus a reference). */
  outcome: 'hidden' | 'reference-removed' | string;
  droppedBinding?: string | null;
}

/** What the RULES concluded — never what the author chose instead. */
export interface WizardRecommendation {
  archetype: WizardArchetype;
  baseTemplate: string;
  decidingSignals: string[];
  rejected: Array<{ archetype: string; reason: string }>;
}

/**
 * The base actually planned against.
 *
 * Separate from {@link WizardRecommendation} on purpose: one `baseTemplate` that is
 * sometimes the engine's answer and sometimes the author's would make the recommendation
 * card unable to say "you chose media; the rules read this as an event".
 */
export interface WizardChosenBase {
  archetype: WizardArchetype;
  baseTemplate: string;
  entryId: string;
  version: string;
  override: boolean;
}

export interface WizardPlan {
  entityTypeId: string;
  recommendation: WizardRecommendation;
  chosen: WizardChosenBase;
  /** Every signal the type exhibits, not just the deciding ones. */
  detectedSignals: string[];
  sections: WizardPlanSection[];
  /** Section id → the relationship type it binds. */
  relationshipProfiles: Record<string, string>;
  /** The archetype's graph block, verbatim (authored camelCase). */
  graphDefault: Record<string, unknown>;
  /** The archetype's header block, verbatim. The header is not a section. */
  headerDefault: Record<string, unknown>;
  /** Non-empty means the CTA cannot create a draft yet. */
  unresolvedPlaceholders: string[];
  /** Ordering answers this base has no section for. */
  stalePriorities: string[];
  /**
   * The archetype header's title binding when this type does not declare that field.
   *
   * Publish rule 026 refuses it later, and the header is not a section — so this is a
   * can't-bind fact the section rows cannot carry.
   */
  headerUnbindable?: string | null;
  cannotBind: WizardCannotBind[];
  explanation: string;
  instantiable: boolean;
  /** What the CTA counts: the VISIBLE, INCLUDED sections. Not plan rows. */
  includedSectionCount: number;
  /** A draft already exists — the CTA would collide. */
  hasDraft: boolean;
  /**
   * Whether the AI starting point has a model seam to reach.
   *
   * A DEPLOYMENT posture, not a permission: true when the models endpoint and the model
   * alias are both configured. The first wizard step offers the AI path only when it is true — offering a
   * path that is guaranteed to fall back to the rules draft tells the author something false
   * about what this platform can do.
   *
   * Optional on the wire so a client running against a server that predates 6.1 reads
   * `undefined` and treats it as unavailable, rather than crashing or claiming it.
   */
  aiGenerationAvailable?: boolean;
}

/**
 * The six things a generation run can have done (`domain/view_generation.py`).
 *
 * Not collapsed into "worked / did not work", because the four failures point at four
 * different remedies: prose is a prompt problem, an invalid document is a catalog problem, a
 * down seam is an operator problem, and a stale restart means the type was being republished
 * while the author waited.
 */
export type WizardGenerationOutcome =
  | 'generated'
  | 'repaired'
  | 'fell-back-invalid'
  | 'fell-back-unparseable'
  | 'model-unavailable'
  | 'stale-restart-exhausted';

/** One model attempt's audit line. */
export interface WizardGenerationAttempt {
  kind: string;
  parsed: boolean;
  findingCount: number;
  /**
   * Whether a model was actually asked.
   *
   * Restart markers are in this list because they are part of what happened, and they are not
   * invocations — so a surface counting rows to answer "how many times did we ask a model?"
   * would over-report. Optional on the wire: a draft row written before this field existed
   * reads `undefined`, which means "no record", not "not invoked".
   */
  invoked?: boolean;
}

/**
 * What the generation run actually did — the honest account.
 *
 * Three of the five account fields (uncalibrated confidence, assumptions, rationale per major
 * choice) are the MODEL's to supply and a v1 ad-hoc invocation does not ask for them, so
 * they are ABSENT rather than invented. What is here is what the server's loop observed,
 * which is the part no model can misreport.
 */
export interface WizardGenerationProvenance {
  outcome: WizardGenerationOutcome | string;
  /** Whether the returned document is the MODEL's, or the deterministic fallback. */
  usedModel: boolean;
  modelId?: string | null;
  generatedAt?: string | null;
  bundleFingerprint?: string | null;
  restarts: number;
  recommendedArchetype?: string | null;
  detectedSignals: string[];
  exemplarCount: number;
  attempts: WizardGenerationAttempt[];
  /** The findings that defeated the last model attempt. Renders as prose. */
  residualFindings: Array<Record<string, unknown>>;
  /**
   * Tokens, latency, cost and the finish reason for the call that produced the document.
   *
   * The "model metadata" field. Empty or absent when the seam reported none — which is not the
   * same claim as "the model used zero tokens", so a renderer must not fill it in.
   */
  telemetry?: Record<string, unknown>;
  /**
   * The MODEL's own claims: uncalibrated confidence, assumptions, rationale per major
   * choice, unresolved questions.
   *
   * In their own object because every other field here is something the server's loop OBSERVED,
   * and a confidence rendered beside a measured finding count would read as a measurement.
   * ABSENT on every fallback branch — the model's account describes a document that was
   * discarded, so attaching it to the rules' output would credit one to the other.
   */
  modelNotes?: {
    confidence?: number;
    assumptions?: string[];
    rationale?: Array<{ target?: string; why?: string }>;
    openQuestions?: string[];
  };
}

/** The generated (or fallen-back) draft, plus what happened. `draft` is ALWAYS present. */
export interface WizardGenerateResult {
  draft: ViewDraftDetail;
  generation: WizardGenerationProvenance;
}

export interface WizardGenerateInput {
  entityTypeId: string;
  answers: WizardAnswers;
  /** Discard the existing draft first. Requires `entity-views:delete`. */
  replaceExistingDraft?: boolean;
}

export interface WizardPlanInput {
  entityTypeId: string;
  answers: WizardAnswers;
}

export interface WizardDraftInput {
  entityTypeId: string;
  answers: WizardAnswers;
  /** Plan section ids the author turned off. Unknown ids are refused server-side. */
  excludeSections: string[];
  /**
   * Discard the existing draft first (the resume dialog's discard-and-recreate).
   *
   * A flag ON THE CREATE rather than a delete the client issues first, because the two
   * writes have to be one decision: a delete that succeeded followed by a create the definition
   * gate refused would leave the author with neither, and nothing on screen said their old
   * draft was at stake. The server validates BEFORE it replaces, and replaces with a single
   * unconditional write, so a refusal cannot cost them the draft they already had.
   *
   * Requires `entity-views:delete` — the resume surface only offers the option to a
   * principal who holds it, and the route re-checks.
   */
  replaceExistingDraft?: boolean;
}

/** Saved answers plus what the resume decision needs. */
export interface WizardProgress {
  entityTypeId: string;
  revision: number;
  answers: WizardAnswers;
  step?: string | null;
  /** The review step's include toggles as they were saved. */
  excludeSections?: string[];
  updatedAt?: string | null;
  updatedBy?: string | null;
  /** A draft already exists for this type. */
  hasDraft: boolean;
  /** How that draft was made — "the one you already made" is a different sentence. */
  draftGenerationProvenance?: string | null;
}

export interface SaveWizardProgressInput {
  entityTypeId: string;
  answers: WizardAnswers;
  /** The revision READ, or `null`/absent to create. A mismatch is 409 ENTITYVIEW-033. */
  revision?: number | null;
  step?: string;
  /** The review step's include toggles, so a resume does not re-enable what was turned off. */
  excludeSections?: string[];
}

export const wizardKeys = {
  all: ['entity-views', 'wizard'] as const,
  progress: (entityTypeId: string) => ['entity-views', 'wizard', entityTypeId] as const,
};

/**
 * Plan the draft (`POST /entity-views/wizard/plan`). Writes nothing.
 *
 * A mutation, not a query — see the module note. The caller holds the last result in
 * component state and re-runs it when an answer changes.
 */
export function useWizardPlan() {
  return useMutation<WizardPlan, Error, WizardPlanInput>({
    mutationFn: async (input) => {
      const response = await api.post<ApiResponse<WizardPlan>>('entity-views/wizard/plan', input);
      return response.data;
    },
    onError: (error) => {
      logger.warn('[ViewWizard] plan failed', { message: error.message });
    },
  });
}

/**
 * Create the draft the review step showed (`POST /entity-views/wizard/draft`).
 *
 * Invalidates the overview as well as writing the draft cache: the created draft changes
 * the type's row (status, provenance) AND clears its `◔ Wizard in progress` chip, because
 * a successful create consumes the saved answers server-side.
 */
export function useCreateWizardDraft() {
  const queryClient = useQueryClient();
  return useMutation<ViewDraftDetail, Error, WizardDraftInput>({
    mutationFn: async (input) => {
      // ONE request. The replace happens inside the create route, after validation and as
      // a single unconditional write, because a client-side delete-then-create has a window
      // where the author has NEITHER draft — and a refused create (the definition gate is entitled
      // to refuse) left them there with nothing on screen saying their old draft was gone.
      const response = await api.post<ApiResponse<ViewDraftDetail>>(
        'entity-views/wizard/draft',
        input
      );
      return response.data;
    },
    onSuccess: (draft) => {
      queryClient.setQueryData(viewDraftKeys.detail(draft.entityTypeId), (previous: unknown) => ({
        ...((previous as Record<string, unknown>) ?? {}),
        draft,
      }));
      // INVALIDATED, not removed. The server consumes the answers row best-effort, so a
      // failed cleanup leaves the row alive; removing the cache entry would show "nothing
      // saved" until the next read contradicted it. Invalidating asks, which is the honest
      // move when the write we are reacting to may not have happened.
      queryClient.invalidateQueries({ queryKey: wizardKeys.progress(draft.entityTypeId) });
      queryClient.invalidateQueries({ queryKey: viewOverviewKeys.all });
    },
    onError: (error) => {
      logger.warn('[ViewWizard] draft create failed', { message: error.message });
    },
  });
}

/**
 * Generate a draft with the model (`POST /entity-views/wizard/generate`).
 *
 * Sends ANSWERS, exactly like the deterministic create, and for a stronger reason: the
 * request model has no `definition` field and REFUSES one, so "AI-generated" stays a fact
 * about what the server did rather than a label a caller can assert.
 *
 * There is no error branch for "generation failed". The rules fallback is always valid, so
 * every outcome is a 201 with a draft and an honest account beside it — the caller reads
 * `generation.outcome` to decide what to SAY, never whether it worked. A hook that treated a
 * fallback as a failure would discard a perfectly good draft the server had already written.
 *
 * Cache handling is identical to `useCreateWizardDraft`: a draft now exists, the overview
 * row changes, and the saved answers were consumed best-effort so the progress key is
 * INVALIDATED rather than removed.
 */
export function useGenerateWizardDraft() {
  const queryClient = useQueryClient();
  return useMutation<WizardGenerateResult, Error, WizardGenerateInput>({
    mutationFn: async (input) => {
      const response = await api.post<ApiResponse<WizardGenerateResult>>(
        'entity-views/wizard/generate',
        input
      );
      return response.data;
    },
    onSuccess: ({ draft }) => {
      queryClient.setQueryData(viewDraftKeys.detail(draft.entityTypeId), (previous: unknown) => ({
        ...((previous as Record<string, unknown>) ?? {}),
        draft,
      }));
      queryClient.invalidateQueries({ queryKey: wizardKeys.progress(draft.entityTypeId) });
      queryClient.invalidateQueries({ queryKey: viewOverviewKeys.all });
    },
    onError: (error) => {
      logger.warn('[ViewWizard] generate failed', { message: error.message });
    },
  });
}

/**
 * Saved answers for a type (`GET /entity-views/{id}/wizard`), or `null` when there are none.
 *
 * A 404 is a legitimate answer here — "nothing saved" is the common case — so it is mapped
 * to `null` rather than left to surface as an error. `retry: false` because a 403 cannot be
 * retried into a grant.
 */
export function useWizardProgress(entityTypeId: string, options?: { enabled?: boolean }) {
  return useQuery<WizardProgress | null>({
    queryKey: wizardKeys.progress(entityTypeId),
    enabled: (options?.enabled ?? true) && entityTypeId !== '',
    queryFn: async () => {
      try {
        const response = await api.get<ApiResponse<WizardProgress>>(
          `entity-views/${encodeURIComponent(entityTypeId)}/wizard`
        );
        return response.data;
      } catch (error) {
        if (isNotFound(error)) return null;
        throw error;
      }
    },
    retry: false,
    staleTime: 0,
  });
}

/** Save & finish later (`PUT /entity-views/{id}/wizard`). */
export function useSaveWizardProgress() {
  const queryClient = useQueryClient();
  return useMutation<WizardProgress, Error, SaveWizardProgressInput>({
    mutationFn: async ({ entityTypeId, answers, revision, step, excludeSections }) => {
      const response = await api.put<ApiResponse<WizardProgress>>(
        `entity-views/${encodeURIComponent(entityTypeId)}/wizard`,
        {
          answers,
          revision: revision ?? null,
          step: step ?? null,
          excludeSections: excludeSections ?? [],
        }
      );
      return response.data;
    },
    onSuccess: (progress) => {
      // Written, not invalidated: the response carries the new revision, and a refetch
      // would hand the wizard back a revision older than the one it must present next.
      queryClient.setQueryData(wizardKeys.progress(progress.entityTypeId), progress);
      // The overview's chip is a fact about this row existing, so it changes now.
      queryClient.invalidateQueries({ queryKey: viewOverviewKeys.all });
    },
    onError: (error) => {
      logger.warn('[ViewWizard] progress save failed', { message: error.message });
    },
  });
}

/** Discard saved answers (`DELETE /entity-views/{id}/wizard`). */
export function useDiscardWizardProgress() {
  const queryClient = useQueryClient();
  return useMutation<void, Error, string>({
    mutationFn: async (entityTypeId) => {
      await api.delete(`entity-views/${encodeURIComponent(entityTypeId)}/wizard`);
    },
    onSuccess: (_result, entityTypeId) => {
      queryClient.setQueryData(wizardKeys.progress(entityTypeId), null);
      queryClient.invalidateQueries({ queryKey: viewOverviewKeys.all });
    },
    onError: (error) => {
      logger.warn('[ViewWizard] progress discard failed', { message: error.message });
    },
  });
}

/**
 * Whether a thrown API error is a 404.
 *
 * Shape-tolerant on purpose: the client surfaces the status on `status` or on
 * `response.status` depending on how the failure arose, and a resume that treated a
 * transport error as "nothing saved" would silently discard the author's work from view.
 *
 * Exported because the hand-off offer needs the SAME reading: a 404 from
 * `GET /entity-views/{id}` means the type has no view, not that the read failed, and two
 * implementations of that distinction is two chances to get it backwards.
 */
export function isNotFound(error: unknown): boolean {
  if (typeof error !== 'object' || error === null) return false;
  const candidate = error as { status?: unknown; response?: { status?: unknown } };
  return candidate.status === 404 || candidate.response?.status === 404;
}

/**
 * The first server FINDING on a refused write, as `CODE — message`, or `null`.
 *
 * The wizard's create can be refused by the definition gate with a rule the author can act on
 * (`ENTITYVIEW-010` carrying `details.errors`), and a generic "could not be created" toast
 * throws that away — the route's own docstring promises "the refusal the author then sees
 * names the rule".
 *
 * Reads `ApiError`'s ACTUAL shape: the client flattens the envelope onto the error itself,
 * so the fields are `code` / `message` / `details` at the top level — which is how the
 * sibling `ViewBuilderRoute` reads `error.details` to anchor its findings. The first version
 * of this function looked for `error.response.data.error`, a shape the client never produces,
 * so it returned `null` for every real refusal while a fabricated fixture made the test pass.
 */
export function firstServerFinding(error: unknown): string | null {
  if (typeof error !== 'object' || error === null) return null;
  const candidate = error as {
    code?: unknown;
    message?: unknown;
    details?: unknown;
  };
  const details = candidate.details;
  const findings = isRecord(details) ? details.errors : undefined;
  const first = Array.isArray(findings) && isRecord(findings[0]) ? findings[0] : null;
  if (first && typeof first.code === 'string' && first.code) {
    return typeof first.message === 'string' && first.message
      ? `${first.code} — ${first.message}`
      : first.code;
  }
  if (typeof candidate.code === 'string' && candidate.code) {
    return typeof candidate.message === 'string' && candidate.message
      ? `${candidate.code} — ${candidate.message}`
      : candidate.code;
  }
  return null;
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null;
}
