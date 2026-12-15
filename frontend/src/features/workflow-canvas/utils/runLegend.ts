/**
 * runLegend — which outcomes a run canvas needs to explain.
 *
 * A legend of every status would be a wall of text for a run in which nearly all
 * of them are absent. This lists only the outcomes this run shows, and leaves out
 * the two that explain themselves (succeeded, and never-ran), so a clean run has
 * no legend at all.
 */

/** Outcome → the i18n key suffix of its one-line meaning, in display order. */
const MEANINGS: ReadonlyArray<readonly [string, string]> = [
  ['failed', 'FAILED'],
  ['timed_out', 'TIMED_OUT'],
  ['aborted', 'ABORTED'],
  ['skipped', 'SKIPPED'],
  ['reused', 'REUSED'],
  ['running', 'RUNNING'],
];

export interface LegendEntry {
  /** The recorded step status — rendered with the shared status pill. */
  status: string;
  /** Suffix under `CANVAS.EXECUTION.LEGEND.` for the sentence that explains it. */
  meaningKey: string;
}

/** The entries to show for the statuses present in a run. Empty for a clean run. */
export function legendEntries(statuses: Iterable<string | undefined>): LegendEntry[] {
  const present = new Set(statuses);
  return MEANINGS.filter(([status]) => present.has(status)).map(([status, meaningKey]) => ({
    status,
    meaningKey,
  }));
}
