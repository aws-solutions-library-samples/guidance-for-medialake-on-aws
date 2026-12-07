/**
 * The wizard's presentation model.
 *
 * Table-tested, and the assertions are on KEYS rather than English: asserting copy would
 * turn a wording change into a regression and would not prove the surface reached for the
 * right vocabulary, which is the only thing a key mapping can get wrong.
 *
 * The four claims worth their own attention:
 *
 * * **The CTA count is what the author is about to get.** Not plan rows — the mockup counts
 *   rows including a hidden one, and a note that over-counted would promise a page that does
 *   not arrive.
 * * **A hidden row wears its hidden REASON, not its signal.** The signal on a hidden section
 *   is the one the rules looked for and did not find.
 * * **Toggle state survives a re-plan.** A section the author turned off must not silently
 *   come back when an answer changes.
 * * **The resume decision offers all the legitimate choices and no illegitimate ones.**
 *   Saved answers plus a draft is a three-way choice; saved answers alone is not.
 */

import { describe, expect, it } from 'vitest';
import type {
  WizardAnswers,
  WizardPlan,
  WizardPlanSection,
  WizardProgress,
} from '../../api/wizard';
import { EMPTY_WIZARD_ANSWERS } from '../../api/wizard';
import {
  answerSummaries,
  cannotBindOutcomeKey,
  cannotBindReasonKey,
  componentLabelKey,
  ctaDisabledReason,
  ctaNote,
  excludedSectionIds,
  FIRST_WIZARD_STEP,
  generationReport,
  includedCount,
  isGenerating,
  initialIncluded,
  nextStep,
  planAnswersFor,
  previousStep,
  priorityPrefix,
  publishPrerequisiteKey,
  resumeDecision,
  resumeStep,
  sectionChip,
  signalLabelKey,
  stepIndex,
  stepState,
  WIZARD_STEPS,
} from '../wizard';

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
    detectedSignals: ['interval-fields'],
    sections: [section()],
    relationshipProfiles: {},
    graphDefault: { enabled: true, defaultDepth: 2 },
    headerDefault: { titleBinding: 'name' },
    unresolvedPlaceholders: [],
    stalePriorities: [],
    cannotBind: [],
    explanation: 'Recommended the event archetype.',
    instantiable: true,
    includedSectionCount: 1,
    hasDraft: false,
    ...overrides,
  };
}

function answers(overrides: Partial<WizardAnswers> = {}): WizardAnswers {
  return { ...EMPTY_WIZARD_ANSWERS, ...overrides };
}

// Steps

describe('the steps', () => {
  it('has five, ending on review', () => {
    expect(WIZARD_STEPS).toEqual(['start', 'kind', 'priorities', 'usage', 'review']);
  });

  it('clamps at both ends rather than wrapping', () => {
    expect(previousStep('start')).toBe('start');
    expect(nextStep('review')).toBe('review');
  });

  it.each([
    ['start', 'kind'],
    ['kind', 'priorities'],
    ['priorities', 'usage'],
    ['usage', 'review'],
  ] as const)('%s advances to %s', (from, to) => {
    expect(nextStep(from)).toBe(to);
    expect(previousStep(to)).toBe(from);
  });

  it('reports a step behind the cursor as done and one ahead as ahead', () => {
    expect(stepState('start', 'priorities')).toBe('done');
    expect(stepState('priorities', 'priorities')).toBe('current');
    expect(stepState('review', 'priorities')).toBe('ahead');
  });

  it('falls back to the first step for a resume hint it does not recognise', () => {
    // A stored hint is an OPAQUE string by contract, so the row survives a step being
    // renamed — which only works if an unknown value lands somewhere valid.
    expect(resumeStep('summary')).toBe(FIRST_WIZARD_STEP);
    expect(resumeStep(null)).toBe(FIRST_WIZARD_STEP);
    expect(resumeStep('usage')).toBe('usage');
    expect(stepIndex('nonsense')).toBe(-1);
  });
});

// Answer summaries

describe('the answer summaries', () => {
  it('covers the four answer steps and not review', () => {
    // Review has no summary because it IS the summary; a row for it would be a link to
    // the screen the author is already on.
    expect(answerSummaries(answers()).map((entry) => entry.step)).toEqual([
      'start',
      'kind',
      'priorities',
      'usage',
    ]);
  });

  it('says the rules decide when no kind was declared', () => {
    const summary = answerSummaries(answers({ kind: null }));
    expect(summary[1].valueKeys).toEqual(['VIEW_BUILDER.WIZARD.ARCHETYPE.RULES_DECIDE']);
  });

  it('names the declared kind when there is one', () => {
    const summary = answerSummaries(answers({ kind: 'media' }));
    expect(summary[1].valueKeys).toEqual(['VIEW_BUILDER.WIZARD.ARCHETYPE.MEDIA']);
  });

  it('keeps section ids OUT of the translated keys', () => {
    // A section id run through `t()` renders the key. Values and keys are separate fields
    // for exactly that reason.
    const summary = answerSummaries(answers({ priorities: ['assets', 'schedule'] }));
    expect(summary[2].values).toEqual(['assets', 'schedule']);
    expect(summary[2].valueKeys).toEqual([]);
  });

  it('says so when no ordering was given', () => {
    const summary = answerSummaries(answers({ priorities: [] }));
    expect(summary[2].valueKeys).toEqual(['VIEW_BUILDER.WIZARD.PRIORITIES.NONE']);
  });

  it('reports both usage answers, each in its own state', () => {
    expect(answerSummaries(answers({ scanning: true, graph: false }))[3].valueKeys).toEqual([
      'VIEW_BUILDER.WIZARD.USAGE.SCANNING_ON',
      'VIEW_BUILDER.WIZARD.USAGE.GRAPH_OFF',
    ]);
    expect(answerSummaries(answers({ scanning: false, graph: true }))[3].valueKeys).toEqual([
      'VIEW_BUILDER.WIZARD.USAGE.SCANNING_OFF',
      'VIEW_BUILDER.WIZARD.USAGE.GRAPH_ON',
    ]);
  });
});

// Chips

describe('the review chips', () => {
  it('gives a bindable section its signal', () => {
    expect(sectionChip(section({ signal: 'geo-field' }))).toEqual({
      labelKey: 'VIEW_BUILDER.WIZARD.SIGNAL.GEO_FIELD',
      variant: 'signal',
    });
  });

  it('gives a hidden section its hidden REASON, not its signal', () => {
    // The signal on a hidden section is the one the rules looked for and did not find, so
    // rendering it as a signal chip would claim the type has something it does not.
    expect(
      sectionChip(section({ hidden: true, hiddenReason: 'noGeoField', signal: 'geo-field' }))
    ).toEqual({
      labelKey: 'VIEW_BUILDER.WIZARD.HIDDEN_REASON.NO_GEO_FIELD',
      variant: 'warning',
    });
  });

  it('has a key for a hidden section whose reason went missing', () => {
    expect(sectionChip(section({ hidden: true })).labelKey).toBe(
      'VIEW_BUILDER.WIZARD.HIDDEN_REASON.UNKNOWN'
    );
  });

  it.each([
    ['geo-field', 'VIEW_BUILDER.WIZARD.SIGNAL.GEO_FIELD'],
    ['interval-fields', 'VIEW_BUILDER.WIZARD.SIGNAL.INTERVAL_FIELDS'],
    ['participant-relationships', 'VIEW_BUILDER.WIZARD.SIGNAL.PARTICIPANT_RELATIONSHIPS'],
    ['asset-plane', 'VIEW_BUILDER.WIZARD.SIGNAL.ASSET_PLANE'],
  ])('maps the kebab signal %s to a screaming-snake key', (signal, expected) => {
    expect(signalLabelKey(signal)).toBe(expected);
  });

  it.each([
    ['metadata-table', 'VIEW_BUILDER.WIZARD.COMPONENT.METADATA_TABLE'],
    ['graph-launcher', 'VIEW_BUILDER.WIZARD.COMPONENT.GRAPH_LAUNCHER'],
  ])('maps the component %s to a key', (component, expected) => {
    expect(componentLabelKey(component)).toBe(expected);
  });

  it('maps a camelCase hidden reason and a kebab outcome with the SAME converter', () => {
    // Three server modules spell these three ways. One converter, or one of them is wrong.
    expect(
      cannotBindReasonKey({
        sectionId: 'venue',
        component: 'map',
        reason: 'noGeoField',
        outcome: 'hidden',
      })
    ).toBe('VIEW_BUILDER.WIZARD.HIDDEN_REASON.NO_GEO_FIELD');
    expect(
      cannotBindOutcomeKey({
        sectionId: 'participants',
        component: 'relationship-table',
        outcome: 'reference-removed',
      })
    ).toBe('VIEW_BUILDER.WIZARD.OUTCOME.REFERENCE_REMOVED');
  });
});

// Include toggles

describe('the include toggles', () => {
  it('starts each row from the plan rather than from a local default', () => {
    const state = initialIncluded(
      plan({
        sections: [
          section({ sectionId: 'schedule', includedByDefault: true }),
          section({ sectionId: 'venue', hidden: true, includedByDefault: false }),
          section({
            sectionId: 'graph',
            excludedByAnswer: true,
            includedByDefault: false,
          }),
        ],
      })
    );
    expect(state).toEqual({ schedule: true, venue: false, graph: false });
  });

  it('excludes only what the author turned off', () => {
    const p = plan({
      sections: [section({ sectionId: 'schedule' }), section({ sectionId: 'assets' })],
    });
    expect(excludedSectionIds(p, { schedule: true, assets: false })).toEqual(['assets']);
  });

  it('never re-sends a section the ANSWERS already excluded', () => {
    // Harmless on the wire, but it would attribute the server's own decision to the author.
    const p = plan({
      sections: [section({ sectionId: 'graph', excludedByAnswer: true, includedByDefault: false })],
    });
    expect(excludedSectionIds(p, { graph: false })).toEqual([]);
  });

  it('never sends a RULE-HIDDEN section as an author exclusion', () => {
    // A hidden section starts toggled off, and reading "off" alone would send it as an
    // exclusion — which REMOVES it from the definition. Hidden sections must ship inert so
    // they turn themselves on once the type declares what they bind. This is the defect the
    // component test caught.
    const p = plan({
      sections: [
        section({
          sectionId: 'venue',
          hidden: true,
          hiddenReason: 'noGeoField',
          includedByDefault: false,
        }),
      ],
    });
    expect(excludedSectionIds(p, initialIncluded(p))).toEqual([]);
    // And turning it back ON is not an exclusion either.
    expect(excludedSectionIds(p, { venue: true })).toEqual([]);
  });

  it('never invents an id the plan does not contain', () => {
    // The server refuses unknown ids (ENTITYVIEW-032), and it is right to: an id from a
    // stale toggle map means the client planned against a different body.
    const p = plan({ sections: [section({ sectionId: 'schedule' })] });
    expect(excludedSectionIds(p, { schedule: false, ghost: false })).toEqual(['schedule']);
  });

  it('counts only the visible, included sections', () => {
    const p = plan({
      sections: [
        section({ sectionId: 'schedule' }),
        section({ sectionId: 'assets' }),
        section({ sectionId: 'venue', hidden: true, includedByDefault: false }),
        section({ sectionId: 'graph', excludedByAnswer: true, includedByDefault: false }),
      ],
    });
    // Toggles supplied EXPLICITLY, with the hidden and answer-excluded rows switched ON:
    // starting from `initialIncluded` zeroes them for us, so the count's own
    // `!hidden && !excludedByAnswer` guards would pass even if they were deleted.
    expect(includedCount(p, { schedule: true, assets: true, venue: true, graph: true })).toBe(2);
  });
});

// The CTA

describe('the CTA', () => {
  it('counts what the author is about to get, not the plan rows', () => {
    const p = plan({
      sections: [
        section({ sectionId: 'schedule' }),
        section({ sectionId: 'venue', hidden: true, includedByDefault: false }),
      ],
    });
    const note = ctaNote(p, initialIncluded(p));
    expect(note.key).toBe('VIEW_BUILDER.WIZARD.CTA.NOTE');
    expect(note.count).toBe(1);
    expect(p.sections).toHaveLength(2);
  });

  it('drops the count when the plan cannot be instantiated', () => {
    // A count beside a dead button reads as a page one click away.
    const p = plan({ instantiable: false, unresolvedPlaceholders: ['title_field'] });
    expect(ctaNote(p, initialIncluded(p)).key).toBe('VIEW_BUILDER.WIZARD.CTA.NOT_INSTANTIABLE');
    expect(ctaDisabledReason(p, initialIncluded(p))).toBe(
      'VIEW_BUILDER.WIZARD.CTA.NOT_INSTANTIABLE'
    );
  });

  it('refuses an empty draft with its OWN reason', () => {
    // "Needs values only you can supply" and "you turned everything off" are different
    // problems with different fixes.
    const p = plan({ sections: [section({ sectionId: 'schedule' })] });
    expect(ctaDisabledReason(p, { schedule: false })).toBe(
      'VIEW_BUILDER.WIZARD.CTA.NOTHING_INCLUDED'
    );
  });

  it('is offered when the plan is instantiable and something is included', () => {
    const p = plan();
    expect(ctaDisabledReason(p, initialIncluded(p))).toBeNull();
  });

  it('refuses while the held plan does not describe the current answers', () => {
    // Creating then sends NEW answers with the OLD plan's exclusions, which the server
    // refuses (ENTITYVIEW-036) — a refusal the author cannot connect to anything they did.
    const p = plan();
    expect(ctaDisabledReason(p, initialIncluded(p), { isPlanStale: true })).toBe(
      'VIEW_BUILDER.WIZARD.CTA.PLAN_STALE'
    );
  });

  it('refuses when a draft already exists, unless the author chose to replace it', () => {
    // The plan route computes `hasDraft` FOR THIS. Ignoring it made the CTA a button that
    // 409s, with the remedy sitting unused in the resume dialog.
    const p = plan({ hasDraft: true });
    expect(ctaDisabledReason(p, initialIncluded(p))).toBe('VIEW_BUILDER.WIZARD.CTA.DRAFT_EXISTS');
    expect(ctaDisabledReason(p, initialIncluded(p), { replaceExistingDraft: true })).toBeNull();
  });
});

describe('the publish prerequisites', () => {
  it('warns when everything included is chrome', () => {
    // Rules 024/025 are publish-only, so this draft IS created and can never be published.
    // A warning rather than a refusal: the author fixes it in the editor.
    const p = plan({
      sections: [section({ sectionId: 'graph', component: 'graph-launcher', isContent: false })],
    });
    expect(publishPrerequisiteKey(p, initialIncluded(p))).toBe(
      'VIEW_BUILDER.WIZARD.CTA.NO_CONTENT_SECTION'
    );
  });

  it('warns when the header binds a field the type does not declare', () => {
    const p = plan({ headerUnbindable: 'gameTitle' });
    expect(publishPrerequisiteKey(p, initialIncluded(p))).toBe(
      'VIEW_BUILDER.WIZARD.CTA.TITLE_UNBOUND'
    );
  });

  it('says nothing when the draft can publish', () => {
    // It must not manufacture a worry.
    expect(publishPrerequisiteKey(plan(), initialIncluded(plan()))).toBeNull();
  });

  it('says nothing when the CTA is already refused', () => {
    // Two refusals about one click is one too many.
    const p = plan({ sections: [section({ sectionId: 'schedule' })] });
    expect(publishPrerequisiteKey(p, { schedule: false })).toBeNull();
  });
});

describe('the ordering answer', () => {
  const order = ['schedule', 'participants', 'venue', 'assets'];

  it('is empty when nothing moved', () => {
    expect(priorityPrefix(order, order)).toEqual([]);
  });

  it('is the PREFIX the author moved, not the whole list', () => {
    // Sending the whole list made every section a stated priority: the explanation
    // announced all of them as leading the page, the scanning demotion was suppressed
    // because nothing was left unnamed, and a base change turned the untouched tail stale.
    expect(priorityPrefix(order, ['participants', 'schedule', 'venue', 'assets'])).toEqual([
      'participants',
      'schedule',
    ]);
  });

  it('ignores a tail that matches the plan', () => {
    expect(priorityPrefix(order, ['schedule', 'venue', 'participants', 'assets'])).toEqual([
      'schedule',
      'venue',
      'participants',
    ]);
  });
});

// Resume

function progress(overrides: Partial<WizardProgress> = {}): WizardProgress {
  return {
    entityTypeId: 'sports_game',
    revision: 2,
    answers: answers({ kind: 'event' }),
    step: 'usage',
    updatedAt: '2026-08-14T10:00:00Z',
    updatedBy: 'sam@example.com',
    hasDraft: false,
    ...overrides,
  };
}

describe('the resume decision', () => {
  it('treats no saved progress as a fresh wizard, with its own copy', () => {
    // Not an empty option list: a prompt with no options is a dead end, and a caller that
    // had to special-case null would decide the copy itself.
    const decision = resumeDecision(null);
    expect(decision.options).toEqual(['continue']);
    expect(decision.step).toBe(FIRST_WIZARD_STEP);
    expect(decision.titleKey).toBe('VIEW_BUILDER.WIZARD.RESUME.FRESH_TITLE');
    expect(decision.answers).toBeNull();
  });

  it('offers only continue when there are answers and no draft', () => {
    const decision = resumeDecision(progress());
    expect(decision.options).toEqual(['continue']);
    expect(decision.step).toBe('usage');
    expect(decision.answers?.kind).toBe('event');
  });

  it('offers all three choices when a draft exists and the caller may discard it', () => {
    // Opening the draft and discard-and-recreate are NOT the same action, and offering one
    // of them is what makes a resume feel like a trap.
    const decision = resumeDecision(progress({ hasDraft: true }), { canDelete: true });
    expect(decision.options).toEqual(['open-existing-draft', 'discard-and-recreate', 'continue']);
    expect(decision.titleKey).toBe('VIEW_BUILDER.WIZARD.RESUME.DRAFT_EXISTS_TITLE');
  });

  it('withholds discard-and-recreate from a caller who cannot delete the draft', () => {
    // It deletes the existing draft, which the server gates on `entity-views:delete`.
    // Offering it to a create-only author would be an option that 403s — and the point of
    // the three-way choice is that every branch works.
    const decision = resumeDecision(progress({ hasDraft: true }), { canDelete: false });
    expect(decision.options).toEqual(['open-existing-draft', 'continue']);
  });

  it('carries the saved include toggles back, so a resume does not re-enable them', () => {
    // Plain data loss otherwise: "Save & finish later" from the review step dropped every
    // toggle and the resume silently switched those sections back on.
    const decision = resumeDecision(progress({ excludeSections: ['assets'] }));
    expect(decision.excludeSections).toEqual(['assets']);
  });

  it('says whether the existing draft came from a wizard', () => {
    // "Open the one you already made" and "you have a hand-authored draft here" are
    // different sentences.
    expect(
      resumeDecision(progress({ hasDraft: true, draftGenerationProvenance: 'wizard' })).bodyKey
    ).toBe('VIEW_BUILDER.WIZARD.RESUME.DRAFT_FROM_WIZARD_BODY');
    expect(
      resumeDecision(progress({ hasDraft: true, draftGenerationProvenance: 'blank' })).bodyKey
    ).toBe('VIEW_BUILDER.WIZARD.RESUME.DRAFT_EXISTS_BODY');
  });
});

// The AI path

describe('planAnswersFor', () => {
  it('passes non-AI answers through UNCHANGED, by identity', () => {
    // Identity rather than deep equality on purpose: a copy would make the planner's
    // signature change on every call and re-request an identical plan forever.
    const answers: WizardAnswers = { ...EMPTY_WIZARD_ANSWERS, startingPoint: 'blank' };

    expect(planAnswersFor(answers)).toBe(answers);
  });

  it('substitutes `template` for `ai`, because the server refuses to plan `ai`', () => {
    // `POST wizard/plan` has no deterministic plan for an AI start and says so with a 400.
    // Sending it would make the review step an error screen.
    const answers: WizardAnswers = { ...EMPTY_WIZARD_ANSWERS, startingPoint: 'ai' };

    expect(planAnswersFor(answers).startingPoint).toBe('template');
  });

  it('keeps every other answer, so the plan previews the ACTUAL fallback', () => {
    // The substituted plan is what the AI path falls back to. Planning from different priorities
    // would preview a draft the author would never receive.
    //
    // `kind` in particular: the server's `base_for_answers(..., ai_falls_back=True)` honours
    // an answered archetype on the AI path, so keeping it here is what makes the preview and
    // the fallback the same document. This row was correct-by-accident for one revision —
    // the server ignored `kind` on that path, so the preview showed one archetype and the
    // fallback would have composed another.
    const answers: WizardAnswers = {
      startingPoint: 'ai',
      kind: 'media',
      priorities: ['assets', 'schedule'],
      graph: false,
      scanning: true,
    };

    expect(planAnswersFor(answers)).toEqual({ ...answers, startingPoint: 'template' });
  });

  it('makes `template` and `ai` produce the SAME plan signature', () => {
    // Which is why toggling between them does not re-request a plan.
    const asTemplate = planAnswersFor({ ...EMPTY_WIZARD_ANSWERS, startingPoint: 'template' });
    const asAi = planAnswersFor({ ...EMPTY_WIZARD_ANSWERS, startingPoint: 'ai' });

    expect(JSON.stringify(asAi)).toBe(JSON.stringify(asTemplate));
  });
});

describe('isGenerating', () => {
  const aiAnswers: WizardAnswers = { ...EMPTY_WIZARD_ANSWERS, startingPoint: 'ai' };

  it('is true only when the author chose AI AND the deployment can serve it', () => {
    expect(isGenerating(aiAnswers, plan({ aiGenerationAvailable: true }))).toBe(true);
  });

  it('is false when the author did not choose AI, however available it is', () => {
    expect(isGenerating(EMPTY_WIZARD_ANSWERS, plan({ aiGenerationAvailable: true }))).toBe(false);
  });

  it('is false when the deployment has no model, so the CTA composes instead', () => {
    // An author left pressing a button that always fails over is worse than one handed the
    // deterministic create they were going to get anyway.
    expect(isGenerating(aiAnswers, plan({ aiGenerationAvailable: false }))).toBe(false);
  });

  it('treats an ABSENT capability as unavailable, not as unknown-so-allow', () => {
    // A server that predates 6.1 sends no field at all. Reading `undefined` as available
    // would offer the path on every deployment that cannot serve it.
    expect(isGenerating(aiAnswers, plan())).toBe(false);
  });

  it('is false before the first plan lands', () => {
    // The window between wizard open and the plan arriving. Selecting AI in it would be
    // selecting a path whose availability nobody has answered yet.
    expect(isGenerating(aiAnswers, null)).toBe(false);
  });
});

describe('generationReport', () => {
  it('names a distinct sentence for each of the six outcomes', () => {
    const outcomes = [
      'generated',
      'repaired',
      'fell-back-invalid',
      'fell-back-unparseable',
      'model-unavailable',
      'stale-restart-exhausted',
    ];
    const keys = outcomes.map((outcome) => generationReport({ outcome, usedModel: false }).key);

    // Six, all different: collapsing them would hide WHICH remedy applies — prose is a
    // prompt problem, an invalid document is a catalog problem, a down seam is an operator
    // problem, and a stale restart is a republish that happened mid-run.
    expect(new Set(keys).size).toBe(outcomes.length);
  });

  it('takes the tone from usedModel, not from a local list of good outcomes', () => {
    // The server already decided which branch produced the document. A second opinion here
    // could disagree with the record stored on the row.
    expect(generationReport({ outcome: 'generated', usedModel: true }).tone).toBe('success');
    expect(generationReport({ outcome: 'repaired', usedModel: true }).tone).toBe('success');
    expect(generationReport({ outcome: 'fell-back-invalid', usedModel: false }).tone).toBe(
      'fallback'
    );
    expect(generationReport({ outcome: 'model-unavailable', usedModel: false }).tone).toBe(
      'fallback'
    );
  });

  it('reports a fallback as `fallback`, never as an error', () => {
    // Nothing failed from the author's side: they have a valid draft. Calling it an error
    // would ask them to retry something that already succeeded.
    for (const outcome of ['fell-back-invalid', 'model-unavailable', 'stale-restart-exhausted']) {
      expect(generationReport({ outcome, usedModel: false }).tone).not.toBe('error');
    }
  });

  it('lands a SEVENTH outcome on a real sentence rather than printing a raw key', () => {
    // The server owns the vocabulary and may grow it. An older surface must not show an
    // author `VIEW_BUILDER.WIZARD.GENERATE.OUTCOME.WHATEVER`.
    const report = generationReport({ outcome: 'invented-later', usedModel: false });

    expect(report.key).toBe('VIEW_BUILDER.WIZARD.GENERATE.OUTCOME.UNKNOWN');
    expect(report.tone).toBe('fallback');
  });

  it('does not claim a model wrote the document just because the outcome is new', () => {
    // `usedModel` is the only thing that answers "is this the model's document", and it is
    // stored by the server rather than derived here.
    expect(generationReport({ outcome: 'invented-later', usedModel: true }).tone).toBe('success');
  });
});
