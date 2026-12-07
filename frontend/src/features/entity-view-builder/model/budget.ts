/**
 * The budget readout's model: as arithmetic rather than as copy.
 *
 * ## Two numbers, three thresholds, one filter
 *
 * The section count warns at 20 and BLOCKS at 30. Those are not two readings of one
 * number: 20 is a recommendation the author may exceed, and 30 is the ceiling the
 * server's publish gate also enforces (`MAX_VISIBLE_SECTIONS` in
 * `domain/view_semantics.py`, `ENTITYVIEW-024`). Keeping both here means the editor
 * cannot present 20 as a refusal, which is the mistake the two numbers invite.
 *
 * The payload estimate warns at 1.5MB and blocks nothing, ever. Nothing refuses a
 * save or a publish for weight.
 *
 * Both counts filter the same way, and the filter is the whole reason they agree:
 *
 * - **visible only.** A hidden section persists in the definition and costs the
 *   reader nothing, so it costs the budget nothing.
 * - **rail sections DO count.** They are sections a reader gets.
 * - **the header NEVER counts**, and needs no code to not count: the header is not a
 *   member of `sections` at all. `__tests__/budget.test.ts` pins that anyway, because
 *   the mock's own readout counted it (`6 / 20` for a five-section canvas) and a
 *   reader comparing the two would otherwise have no way to tell which is right.
 */

import {
  PAYLOAD_WARNING_BYTES,
  definitionPayloadBytes,
  type ViewSectionDefinition,
} from '@/features/entities/view-renderer';

/** The recommended visible-section budget. Warns; never refuses. */
export const RECOMMENDED_SECTIONS = 20;

/**
 * The hard visible-section ceiling.
 *
 * Equal to the server's `MAX_VISIBLE_SECTIONS`. The server refuses a PUBLISH above
 * it (`ENTITYVIEW-024`); the editor refuses the ADD, so an author never composes a
 * page they cannot publish.
 */
export const MAX_SECTIONS = 30;

/** Which of the four readout forms applies. */
export type BudgetTier = 'ok' | 'at' | 'over' | 'blocked';

/** Everything the readout and the add affordances need, computed once. */
export interface BudgetState {
  /** Visible sections. The header is not one; hidden sections are not counted. */
  visibleCount: number;
  tier: BudgetTier;
  /** Estimated resolved payload of the visible composition, in bytes. */
  payloadBytes: number;
  /** Whether the estimate is over the 1.5MB advisory threshold. */
  payloadWarning: boolean;
  /** Whether another section may be added at all. */
  canAdd: boolean;
}

/** Visible sections — the one filter both counts share. */
export function visibleSectionCount(sections: readonly ViewSectionDefinition[]): number {
  return sections.filter((section) => section.visible !== false).length;
}

/**
 * The tier a visible count lands in.
 *
 * `blocked` is `>= MAX_SECTIONS` rather than `> MAX_SECTIONS`: at 30 the next ADD is
 * refused, which is what "block at 30 (on add)" means. The server's publish gate is
 * the mirror-image test — it refuses a definition that HAS more than 30 — and the two
 * meet exactly at 30 visible sections being publishable but full.
 */
export function budgetTier(visibleCount: number): BudgetTier {
  if (visibleCount >= MAX_SECTIONS) return 'blocked';
  if (visibleCount > RECOMMENDED_SECTIONS) return 'over';
  if (visibleCount === RECOMMENDED_SECTIONS) return 'at';
  return 'ok';
}

/** The whole readout state for a composition. */
export function budgetState(sections: readonly ViewSectionDefinition[]): BudgetState {
  const visibleCount = visibleSectionCount(sections);
  const payloadBytes = definitionPayloadBytes(sections);
  return {
    visibleCount,
    tier: budgetTier(visibleCount),
    payloadBytes,
    // `>=`, matching the section tiers: exactly 1.5MB is AT the advisory threshold, and
    // a threshold that excludes its own value is a different threshold.
    payloadWarning: payloadBytes >= PAYLOAD_WARNING_BYTES,
    canAdd: visibleCount < MAX_SECTIONS,
  };
}

/**
 * The payload estimate as the readout prints it.
 *
 * Rendered from bytes rather than carried as a string so the number and its unit
 * cannot disagree. MB above 1MB, KB below — the threshold is 1.5MB, so an author near
 * it always sees MB.
 */
export function formatPayload(bytes: number): string {
  const mb = bytes / (1024 * 1024);
  if (mb >= 1) return `${mb.toFixed(1)}MB`;
  return `${Math.round(bytes / 1024)}KB`;
}
