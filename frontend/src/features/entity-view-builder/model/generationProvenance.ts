/**
 * Rendering an AI run's provenance honestly.
 *
 * The provenance account names five things: model metadata, an uncalibrated confidence, assumptions, rationale per
 * major choice, and unresolved questions. ONE of them — the model metadata — is an OBSERVATION the
 * server's loop made (which attempt produced the document, what the validator refused, whether the
 * facts moved, what the seam reported). The other FOUR are the model's own unverified claims.
 *
 * This module's whole job is to keep that line visible. Every function here answers one of two
 * questions — "what did the platform observe?" or "what did the model say?" — and never mixes
 * them into one sentence. A confidence rendered beside a finding count would read as a
 * measurement; a rationale rendered as a caption would read as documentation.
 */

import type { WizardGenerationProvenance } from '../api/wizard';

/** Whether the returned document is the model's or the deterministic fallback. */
export function usedModel(provenance: WizardGenerationProvenance | null | undefined): boolean {
  return provenance?.usedModel === true;
}

/**
 * Whether there is anything to render at all.
 *
 * A draft with no `generation` block came from a path that had no model run — a wizard draft, a
 * template import, a hand-authored document. Rendering an empty provenance panel beside one would
 * imply a generation that recorded nothing, which is a different and false claim.
 */
export function hasProvenance(
  provenance: WizardGenerationProvenance | null | undefined
): provenance is WizardGenerationProvenance {
  return Boolean(provenance && provenance.outcome);
}

/** One row of PLATFORM-observed metadata: an i18n key and the value to interpolate. */
export interface ProvenanceFact {
  key: string;
  value?: string;
}

/**
 * The model metadata the provenance account asks for, as facts the platform observed.
 *
 * Only present values are returned. A `modelId` of "—" would be this surface inventing a reading
 * for a field the seam did not fill, and the whole point of the record is that it does not do
 * that. `restarts: 0` is likewise omitted: "the facts did not move" is the ordinary case and a
 * row saying so is noise, while a row saying "restarted once" is information.
 */
export function provenanceFacts(provenance: WizardGenerationProvenance): ProvenanceFact[] {
  const facts: ProvenanceFact[] = [];
  if (provenance.modelId) {
    facts.push({ key: 'VIEW_BUILDER.PROVENANCE.FACT.MODEL', value: provenance.modelId });
  }
  if (provenance.generatedAt) {
    facts.push({ key: 'VIEW_BUILDER.PROVENANCE.FACT.GENERATED_AT', value: provenance.generatedAt });
  }
  const invocations = (provenance.attempts ?? []).filter(
    (attempt) => attempt.invoked !== false
  ).length;
  if (invocations > 0) {
    facts.push({
      key: 'VIEW_BUILDER.PROVENANCE.FACT.INVOCATIONS',
      value: String(invocations),
    });
  }
  if ((provenance.restarts ?? 0) > 0) {
    facts.push({
      key: 'VIEW_BUILDER.PROVENANCE.FACT.RESTARTS',
      value: String(provenance.restarts),
    });
  }
  if (provenance.recommendedArchetype) {
    facts.push({
      key: 'VIEW_BUILDER.PROVENANCE.FACT.ARCHETYPE',
      value: provenance.recommendedArchetype,
    });
  }
  const tokens = tokenTotal(provenance);
  if (tokens !== null) {
    facts.push({ key: 'VIEW_BUILDER.PROVENANCE.FACT.TOKENS', value: String(tokens) });
  }
  if (provenance.bundleFingerprint) {
    facts.push({
      key: 'VIEW_BUILDER.PROVENANCE.FACT.FINGERPRINT',
      // First twelve characters. A sha256 rendered in full is 64 characters of noise in a panel,
      // and the only thing an author does with it is compare two of them.
      value: provenance.bundleFingerprint.slice(0, 12),
    });
  }
  return facts;
}

/** Prompt + completion tokens, or `null` when the seam reported neither. */
export function tokenTotal(provenance: WizardGenerationProvenance): number | null {
  const telemetry = provenance.telemetry;
  if (!telemetry) return null;
  const input = telemetry.inputTokens;
  const output = telemetry.outputTokens;
  const sum = (typeof input === 'number' ? input : 0) + (typeof output === 'number' ? output : 0);
  // ZERO is returned as null, not as a measurement of zero: the only way to reach it is for both
  // fields to be absent or non-numeric, and "the model used no tokens" is not a thing that
  // happened.
  return sum > 0 ? sum : null;
}

/**
 * The model's UNCALIBRATED confidence as a percentage, or `null`.
 *
 * Percent rather than a 0–1 float because a bare "0.55" beside a page invites an author to read
 * it as a probability the platform computed. The label that renders it says "uncalibrated" in
 * both locales, and that word is not optional: the number is the model's self-report and nothing
 * in this system has checked it against an outcome.
 */
export function confidencePercent(provenance: WizardGenerationProvenance): number | null {
  const raw = provenance.modelNotes?.confidence;
  if (typeof raw !== 'number' || Number.isNaN(raw) || raw < 0 || raw > 1) return null;
  return Math.round(raw * 100);
}

/** One rationale entry, with the target it explains. */
export interface RationaleEntry {
  target: string;
  why: string;
}

/**
 * The model's rationale entries, defensively.
 *
 * The server already dropped entries pointing at sections the document does not contain, so this
 * is a shape read rather than a second validation — but it is still a read of another domain's
 * map, and a non-string `why` rendered as `[object Object]` is worse than a dropped row.
 */
export function rationaleEntries(provenance: WizardGenerationProvenance): RationaleEntry[] {
  const raw = provenance.modelNotes?.rationale;
  if (!Array.isArray(raw)) return [];
  const entries: RationaleEntry[] = [];
  for (const row of raw) {
    if (typeof row !== 'object' || row === null) continue;
    const { target, why } = row as { target?: unknown; why?: unknown };
    if (typeof target === 'string' && target && typeof why === 'string' && why) {
      entries.push({ target, why });
    }
  }
  return entries;
}

/** Assumptions or open questions, as a list of non-empty strings. */
export function noteLines(
  provenance: WizardGenerationProvenance,
  field: 'assumptions' | 'openQuestions'
): string[] {
  const raw = provenance.modelNotes?.[field];
  if (!Array.isArray(raw)) return [];
  return raw.filter((line): line is string => typeof line === 'string' && line.trim() !== '');
}

/**
 * Whether the MODEL said anything at all.
 *
 * Every fallback branch has no notes, deliberately — the model's account describes a document
 * that was discarded. So this is false on exactly the runs where showing a rationale would credit
 * the rules' output to the model's reasoning.
 */
export function hasModelClaims(provenance: WizardGenerationProvenance): boolean {
  return (
    confidencePercent(provenance) !== null ||
    rationaleEntries(provenance).length > 0 ||
    noteLines(provenance, 'assumptions').length > 0 ||
    noteLines(provenance, 'openQuestions').length > 0
  );
}

/**
 * The server's rebuild vocabulary. The SAME strings ENTITYVIEW-042's `details.reason` uses.
 */
export type RebuildRefusal = 'template' | 'no-recipe' | 'answers-unavailable';

/**
 * The sentence for a rebuild refusal the SERVER decided, or `null` when a rebuild is on offer.
 *
 * A key MAPPING, not a dispatch. The first cut of this function re-derived the decision from the
 * row's `generationProvenance`, and it got it wrong in two directions that were both reachable:
 * the overview folds provenance from `latest_version or draft or active` (so a Templates lineage
 * can correct a stale `blank` for the Source column) while the rebuild route reads
 * `draft or active` verbatim. So an AI draft over a template-published view was never offered a
 * rebuild the server would have accepted, and a hand-authored draft over an AI-published view was
 * offered one that 409s. Two implementations of one rule; the server owns it now.
 *
 * An unrecognised reason falls back to the no-recipe sentence rather than to a computed key: the
 * failure mode of the computed version is a raw `VIEW_BUILDER.REBUILD.REFUSED.SOME_NEW_REASON`
 * rendered to an admin, and "there is no recipe to re-run" is both readable and the closest true
 * statement about a reason this build does not know.
 */
export function rebuildRefusalKey(reason: string | null | undefined): string | null {
  if (!reason) return null;
  const known: Record<RebuildRefusal, string> = {
    template: 'VIEW_BUILDER.REBUILD.REFUSED.TEMPLATE',
    'no-recipe': 'VIEW_BUILDER.REBUILD.REFUSED.NO_RECIPE',
    'answers-unavailable': 'VIEW_BUILDER.REBUILD.REFUSED.ANSWERS_GONE',
  };
  return known[reason as RebuildRefusal] ?? 'VIEW_BUILDER.REBUILD.REFUSED.NO_RECIPE';
}
