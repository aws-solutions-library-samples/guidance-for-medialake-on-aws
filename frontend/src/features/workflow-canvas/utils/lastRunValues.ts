/**
 * lastRunValues — what a step's output held in a past run, keyed the way a
 * reference addresses it.
 *
 * The reference picker lists the fields a node DECLARES. A declaration says a
 * field exists and what type it is; it does not say what it looks like. Showing
 * the value the last run produced beside each field answers "is this the one I
 * want" without leaving the editor to open a run.
 *
 * Paths come from `referenceablePaths`, which mirrors the runtime resolver — so a
 * value is shown only against a path the runtime would resolve the same way.
 */

import { referenceablePaths } from './nodeReference';

/** Deep and wide enough to cover a declared schema, still bounded. */
const WALK = { maxDepth: 8, limit: 1000 };

/** A minimal view of a step document: only what this needs. */
interface OutputDocument {
  role: string;
  inline?: unknown;
}

/**
 * `path → short display value` for a step's output, or `null` when the step
 * recorded no inline output (it did not run, or the output is too large to
 * arrive inline) — which is different from "ran and produced no fields".
 */
export function lastRunSamples(
  documents: readonly OutputDocument[] | undefined
): Map<string, string> | null {
  const output = documents?.find((document) => document.role === 'output');
  if (!output || output.inline === undefined) return null;
  const samples = new Map<string, string>();
  for (const entry of referenceablePaths(output.inline, WALK)) {
    samples.set(entry.path, entry.sample);
  }
  return samples;
}
