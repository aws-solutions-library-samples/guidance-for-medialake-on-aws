/**
 * The `VIEW_RENDERER.WORKFLOW` i18n namespace — the key-enumeration gate.
 *
 * `t` is mocked as a key ECHO in every component suite in this feature, so a component test
 * passes whether or not the key exists in `entities.json`. That makes this file the ONLY thing
 * standing between a refactor and a raw `VIEW_RENDERER.WORKFLOW.LAUNCHED` on a reader's
 * screen. Same role as `entity-view-builder`'s `wizardKeys.test.ts` and
 * `entities`' `cardKeys.test.ts`.
 *
 * The EXACT-SET assertion is the part that earns its keep: a subset check would let a key be
 * added to EN and forgotten in FR, and would let a deleted call site leave a dead key behind
 * that the next reader takes for live.
 */

import { describe, expect, it } from 'vitest';
import en from '@/i18n/locales/en/entities.json';
import fr from '@/i18n/locales/fr/entities.json';
import { LAUNCH_REFUSAL } from '../../api/workflowLaunch';

/** Every key the story's components ask for, spelled the way they spell it. */
const EXPECTED = [
  'LAUNCHED',
  'LAUNCHING',
  'REFUSAL_FAILED',
  'REFUSAL_FORBIDDEN',
  'REFUSAL_NOT_FOUND',
  'REFUSAL_NOT_RUNNABLE',
  'ROW_COLUMN',
  'SELECTED_COUNT_one',
  'SELECTED_COUNT_other',
  'SELECT_COLUMN',
  'VIEW_EXECUTION',
  'VIEW_EXECUTIONS',
] as const;

type Bundle = { VIEW_RENDERER: Record<string, unknown> };

function workflowBlock(bundle: unknown): Record<string, string> {
  const block = (bundle as Bundle).VIEW_RENDERER.WORKFLOW;
  return block as Record<string, string>;
}

describe('VIEW_RENDERER.WORKFLOW', () => {
  it('carries EXACTLY the expected keys in EN', () => {
    expect(Object.keys(workflowBlock(en)).sort()).toEqual([...EXPECTED]);
  });

  it('carries EXACTLY the same keys in FR', () => {
    expect(Object.keys(workflowBlock(fr)).sort()).toEqual([...EXPECTED]);
  });

  it('has a non-empty translation for every key in both locales', () => {
    for (const [locale, bundle] of [
      ['en', en],
      ['fr', fr],
    ] as const) {
      for (const [key, value] of Object.entries(workflowBlock(bundle))) {
        expect(typeof value, `${locale}.${key}`).toBe('string');
        expect(value.trim(), `${locale}.${key}`).not.toBe('');
      }
    }
  });

  /**
   * Every refusal the classifier can produce must have a sentence.
   *
   * `WorkflowLaunchStatus` falls back to `REFUSAL_FAILED` for an unrecognised member, so a
   * missing key would not crash — it would silently give a permission problem the generic
   * "try again" sentence, which is the wrong next step. Driven off `LAUNCH_REFUSAL` so adding
   * a member without a key is a red row rather than a quiet degradation.
   */
  it('has a sentence for every LAUNCH_REFUSAL member', () => {
    const block = workflowBlock(en);
    for (const refusal of Object.values(LAUNCH_REFUSAL)) {
      expect(block[`REFUSAL_${refusal}`], refusal).toBeTruthy();
    }
  });

  /**
   * `REFUSAL_NOT_FOUND` must NOT promise the action will disappear on refresh.
   *
   * A 404 here is precisely the case where no deletion tombstone arrived, so the projection
   * still knows nothing and a refresh re-offers the slot. The first copy said the opposite,
   * which is a wrong instruction rather than a cosmetic slip.
   */
  it('does not promise a refresh will remove the action', () => {
    for (const bundle of [en, fr]) {
      expect(workflowBlock(bundle).REFUSAL_NOT_FOUND.toLowerCase()).not.toMatch(/refresh|actualis/);
    }
  });

  /** The `{{label}}` interpolation the launch sentences promise. */
  it('interpolates the workflow label in every launch and refusal sentence', () => {
    const block = workflowBlock(en);
    const interpolating = [
      'LAUNCHING',
      'LAUNCHED',
      'REFUSAL_FORBIDDEN',
      'REFUSAL_NOT_FOUND',
      'REFUSAL_NOT_RUNNABLE',
      'REFUSAL_FAILED',
    ];
    for (const key of interpolating) {
      expect(block[key], key).toContain('{{label}}');
    }
  });

  /**
   * `_one` / `_other`, not a bare `SELECTED_COUNT`.
   *
   * i18next treats a `count` interpolation variable as a PLURAL trigger and looks up
   * `KEY_one` / `KEY_other`, falling back to the base key only in some configurations. A
   * single key was the first cut, and the French string had to hedge with "sélectionné(s)"
   * to survive it — which is the tell.
   */
  it.each(['_one', '_other'])('interpolates the count in SELECTED_COUNT%s', (suffix) => {
    expect(workflowBlock(en)[`SELECTED_COUNT${suffix}`]).toContain('{{count}}');
    expect(workflowBlock(fr)[`SELECTED_COUNT${suffix}`]).toContain('{{count}}');
  });

  it('has no bare SELECTED_COUNT that would shadow the plural forms', () => {
    expect(workflowBlock(en).SELECTED_COUNT).toBeUndefined();
    expect(workflowBlock(fr).SELECTED_COUNT).toBeUndefined();
  });

  /**
   * The French plural is a real plural, not a parenthesised hedge.
   *
   * "sélectionné(s)" is what a single key forces, and it is the artefact this split removes.
   */
  it('uses distinct French forms rather than a parenthesised hedge', () => {
    const fr_ = workflowBlock(fr);
    expect(fr_.SELECTED_COUNT_one).not.toContain('(s)');
    expect(fr_.SELECTED_COUNT_other).not.toContain('(s)');
    expect(fr_.SELECTED_COUNT_one).not.toBe(fr_.SELECTED_COUNT_other);
  });

  /**
   * The confirmation says "STARTING", not "started".
   *
   * The trigger route returns `202` after ENQUEUEING through the pipeline's trigger worker —
   * the execution id is pre-minted and the run may not exist yet. "Started" would be a claim
   * the response does not support, and this pins the wording so a copy edit has to argue with
   * a test.
   */
  it('says the run is STARTING rather than started', () => {
    expect(workflowBlock(en).LAUNCHED.toLowerCase()).toContain('starting');
    expect(workflowBlock(en).LAUNCHED.toLowerCase()).not.toContain('started');
  });
});
