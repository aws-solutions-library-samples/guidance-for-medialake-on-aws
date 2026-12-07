/**
 * Rendering an AI run's provenance honestly.
 *
 * The line this module exists to hold: two of the five provenance fields are OBSERVATIONS the server's
 * loop made, and three are the MODEL's unverified claims. Every row below is about keeping them
 * apart, or about not inventing a reading for a field the seam did not fill.
 */

import { describe, expect, it } from 'vitest';
import type { WizardGenerationProvenance } from '../../api/wizard';
import {
  confidencePercent,
  hasModelClaims,
  hasProvenance,
  noteLines,
  provenanceFacts,
  rationaleEntries,
  rebuildRefusalKey,
  tokenTotal,
  usedModel,
} from '../generationProvenance';

function provenance(
  overrides: Partial<WizardGenerationProvenance> = {}
): WizardGenerationProvenance {
  return {
    outcome: 'generated',
    usedModel: true,
    restarts: 0,
    detectedSignals: [],
    exemplarCount: 3,
    attempts: [{ kind: 'initial', parsed: true, findingCount: 0, invoked: true }],
    residualFindings: [],
    ...overrides,
  };
}

describe('hasProvenance', () => {
  it('is false for a draft that came from a path with no model run', () => {
    // Rendering an empty panel beside a wizard draft would imply a generation that recorded
    // nothing — a different and false claim from "there was no generation".
    expect(hasProvenance(null)).toBe(false);
    expect(hasProvenance(undefined)).toBe(false);
  });

  it('is false for a block with no outcome, which is not a run', () => {
    expect(hasProvenance({ ...provenance(), outcome: '' })).toBe(false);
  });

  it('is true for a real run, including one that fell back', () => {
    expect(hasProvenance(provenance())).toBe(true);
    expect(hasProvenance(provenance({ outcome: 'model-unavailable', usedModel: false }))).toBe(
      true
    );
  });
});

describe('usedModel', () => {
  it('reads the SERVER’s answer rather than inferring it from the outcome', () => {
    // The server already decided which branch produced the document. A second opinion here
    // could disagree with the record stored on the row.
    expect(usedModel(provenance({ outcome: 'invented-later', usedModel: true }))).toBe(true);
    expect(usedModel(provenance({ outcome: 'generated', usedModel: false }))).toBe(false);
    expect(usedModel(null)).toBe(false);
  });
});

describe('provenanceFacts', () => {
  it('omits a model id the seam never filled rather than showing a dash', () => {
    const facts = provenanceFacts(provenance());

    expect(facts.some((fact) => fact.key.endsWith('MODEL'))).toBe(false);
  });

  it('reports the model id when there is one', () => {
    const facts = provenanceFacts(provenance({ modelId: 'catalog-sonnet' }));

    expect(facts).toContainEqual({
      key: 'VIEW_BUILDER.PROVENANCE.FACT.MODEL',
      value: 'catalog-sonnet',
    });
  });

  it('counts INVOCATIONS, not attempt rows', () => {
    // Restart markers are attempts in the sense of "what happened" and are not model calls. An
    // operator reading "3 calls" against a bill showing one would be right to distrust it.
    const facts = provenanceFacts(
      provenance({
        attempts: [
          { kind: 'initial', parsed: true, findingCount: 2, invoked: true },
          { kind: 'restart-stale', parsed: false, findingCount: 0, invoked: false },
          { kind: 'initial', parsed: true, findingCount: 0, invoked: true },
        ],
      })
    );

    expect(facts).toContainEqual({
      key: 'VIEW_BUILDER.PROVENANCE.FACT.INVOCATIONS',
      value: '2',
    });
  });

  it('treats an attempt with no `invoked` field as an invocation', () => {
    // A row written before the field existed. Every attempt those rows recorded WAS a call
    // except the restart markers, and a row that old has none.
    const facts = provenanceFacts(
      provenance({ attempts: [{ kind: 'initial', parsed: true, findingCount: 0 }] })
    );

    expect(facts).toContainEqual({
      key: 'VIEW_BUILDER.PROVENANCE.FACT.INVOCATIONS',
      value: '1',
    });
  });

  it('omits ZERO restarts, because "the facts did not move" is the ordinary case', () => {
    expect(provenanceFacts(provenance()).some((f) => f.key.endsWith('RESTARTS'))).toBe(false);
    expect(
      provenanceFacts(provenance({ restarts: 1 })).some((f) => f.key.endsWith('RESTARTS'))
    ).toBe(true);
  });

  it('truncates the fingerprint, because the only use for it is comparing two', () => {
    const facts = provenanceFacts(provenance({ bundleFingerprint: 'a'.repeat(64) }));

    const entry = facts.find((fact) => fact.key.endsWith('FINGERPRINT'));
    expect(entry?.value).toBe('a'.repeat(12));
  });
});

describe('tokenTotal', () => {
  it('sums the two token counts the models service reports', () => {
    expect(tokenTotal(provenance({ telemetry: { inputTokens: 900, outputTokens: 120 } }))).toBe(
      1020
    );
  });

  it('sums what is present when only one side was reported', () => {
    expect(tokenTotal(provenance({ telemetry: { outputTokens: 120 } }))).toBe(120);
  });

  it('is NULL rather than zero when the seam reported nothing', () => {
    // "The model used no tokens" is not a thing that happened, so a zero here would be this
    // surface inventing a measurement.
    expect(tokenTotal(provenance())).toBeNull();
    expect(tokenTotal(provenance({ telemetry: {} }))).toBeNull();
    expect(tokenTotal(provenance({ telemetry: { inputTokens: 'lots' } }))).toBeNull();
  });
});

describe('confidencePercent', () => {
  it('converts the model’s 0–1 estimate to a percentage', () => {
    expect(confidencePercent(provenance({ modelNotes: { confidence: 0.55 } }))).toBe(55);
    expect(confidencePercent(provenance({ modelNotes: { confidence: 1 } }))).toBe(100);
    expect(confidencePercent(provenance({ modelNotes: { confidence: 0 } }))).toBe(0);
  });

  it('is null when the model gave none, so the row disappears rather than reading 0%', () => {
    expect(confidencePercent(provenance())).toBeNull();
    expect(confidencePercent(provenance({ modelNotes: {} }))).toBeNull();
  });

  it('refuses a value outside 0–1 rather than clamping it', () => {
    // Clamping would display a number the model never gave.
    expect(confidencePercent(provenance({ modelNotes: { confidence: 1.4 } }))).toBeNull();
    expect(confidencePercent(provenance({ modelNotes: { confidence: -0.2 } }))).toBeNull();
  });

  it('refuses NaN', () => {
    expect(confidencePercent(provenance({ modelNotes: { confidence: Number.NaN } }))).toBeNull();
  });
});

describe('rationaleEntries', () => {
  it('keeps well-formed entries', () => {
    const entries = rationaleEntries(
      provenance({
        modelNotes: {
          rationale: [
            { target: 'bio', why: 'the type declares a description' },
            { target: 'document', why: 'adapted the media archetype' },
          ],
        },
      })
    );

    expect(entries).toEqual([
      { target: 'bio', why: 'the type declares a description' },
      { target: 'document', why: 'adapted the media archetype' },
    ]);
  });

  it('drops rows whose fields are not strings rather than rendering [object Object]', () => {
    const entries = rationaleEntries(
      provenance({
        modelNotes: {
          rationale: [
            { target: 'bio' },
            { why: 'orphan' },
            { target: 'bio', why: '' },
            { target: 'bio', why: 'kept' },
          ],
        },
      })
    );

    expect(entries).toEqual([{ target: 'bio', why: 'kept' }]);
  });

  it('is empty when the model gave no rationale', () => {
    expect(rationaleEntries(provenance())).toEqual([]);
  });
});

describe('noteLines', () => {
  it('returns the non-empty strings of the requested field', () => {
    const notes = provenance({
      modelNotes: { assumptions: ['real', '', '   '], openQuestions: ['which order?'] },
    });

    expect(noteLines(notes, 'assumptions')).toEqual(['real']);
    expect(noteLines(notes, 'openQuestions')).toEqual(['which order?']);
  });

  it('is empty for an absent block, so the section disappears', () => {
    expect(noteLines(provenance(), 'assumptions')).toEqual([]);
  });
});

describe('hasModelClaims', () => {
  it('is false on a FALLBACK, where the notes describe a discarded document', () => {
    // Showing a rationale there would credit the rules' output to the model's reasoning.
    const fallback = provenance({ outcome: 'fell-back-invalid', usedModel: false });

    expect(hasModelClaims(fallback)).toBe(false);
  });

  it('is true when the model said ANY of the four things', () => {
    expect(hasModelClaims(provenance({ modelNotes: { confidence: 0.1 } }))).toBe(true);
    expect(hasModelClaims(provenance({ modelNotes: { assumptions: ['x'] } }))).toBe(true);
    expect(hasModelClaims(provenance({ modelNotes: { openQuestions: ['x'] } }))).toBe(true);
    expect(
      hasModelClaims(provenance({ modelNotes: { rationale: [{ target: 'a', why: 'b' }] } }))
    ).toBe(true);
  });

  it('is false when the notes block exists but says nothing', () => {
    // An empty block is not a claim, and a heading over nothing is noise.
    expect(hasModelClaims(provenance({ modelNotes: {} }))).toBe(false);
  });
});

describe('rebuildRefusalKey', () => {
  it('offers a rebuild when the server reported no refusal', () => {
    expect(rebuildRefusalKey(null)).toBeNull();
    expect(rebuildRefusalKey(undefined)).toBeNull();
    expect(rebuildRefusalKey('')).toBeNull();
  });

  it('maps each server reason to its OWN sentence', () => {
    // Three reasons, three remedies: use re-adopt, edit it directly, run the wizard again. A
    // shared sentence would send an author to the wrong door.
    expect(rebuildRefusalKey('template')).toBe('VIEW_BUILDER.REBUILD.REFUSED.TEMPLATE');
    expect(rebuildRefusalKey('no-recipe')).toBe('VIEW_BUILDER.REBUILD.REFUSED.NO_RECIPE');
    expect(rebuildRefusalKey('answers-unavailable')).toBe(
      'VIEW_BUILDER.REBUILD.REFUSED.ANSWERS_GONE'
    );
  });

  it('does NOT re-derive the decision from a provenance', () => {
    // The regression this shape exists for: the first cut dispatched on `generationProvenance`,
    // which the overview folds differently from the row the rebuild route reads. `'ai'` is a
    // provenance, not a reason — reading it as one would offer a rebuild on a refusal.
    expect(rebuildRefusalKey('ai')).toBe('VIEW_BUILDER.REBUILD.REFUSED.NO_RECIPE');
  });

  it('lands an UNKNOWN reason on a readable sentence rather than a raw key', () => {
    // The server owns this vocabulary and may grow it. An older surface must not print
    // `VIEW_BUILDER.REBUILD.REFUSED.SOME_NEW_REASON` at an admin.
    expect(rebuildRefusalKey('invented-later')).toBe('VIEW_BUILDER.REBUILD.REFUSED.NO_RECIPE');
  });
});
