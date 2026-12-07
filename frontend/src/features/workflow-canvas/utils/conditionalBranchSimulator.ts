/**
 * Client-side simulator for conditional-branch nodes (CB-8).
 *
 * Runs the full first-match-wins evaluation against a sample payload using
 * the TypeScript operator table (`conditionalBranchOperators.ts`) — no
 * backend call required. Intended for use in the rule editor UI to give
 * instant feedback about which branch a test payload would hit.
 */

import { applyOperator, resolvePath, type BranchRule } from './conditionalBranchOperators';

// Types

/** Per-branch match result. */
export interface BranchSimResult {
  /** Branch `id` from the rule config. */
  id: string;
  /** Whether this branch matched the sample payload. */
  matched: boolean;
}

/** Full simulation result. */
export interface SimulateResult {
  /**
   * The handle id that would receive the payload:
   * `"branch_<id>"` for the first matching branch, `"default"` if none match.
   */
  matched: string;
  /** Match result for every branch (in evaluation order). */
  perBranch: BranchSimResult[];
}

// Public API

/**
 * Simulate routing a sample `payload` through the ordered `branches`.
 *
 * Uses the same `applyOperator` / `resolvePath` logic as the production
 * TypeScript operator table (which mirrors the Python handler exactly). The
 * result includes both the winning handle id and per-branch match flags so
 * UI can highlight which branches fire and which fall through.
 *
 * @param payload   A sample `inputs.data` object.
 * @param branches  Ordered branch rule list from the node config.
 * @returns         `{ matched, perBranch }` — client-only, no backend call.
 */

export function simulate(payload: Record<string, unknown>, branches: BranchRule[]): SimulateResult {
  const perBranch: BranchSimResult[] = [];
  let winnerHandleId = 'default';

  for (const branch of branches) {
    const fieldValue = branch.field ? resolvePath(payload, branch.field) : null;

    const matched = applyOperator(fieldValue, branch.operator, branch.value, branch.value_type);

    perBranch.push({ id: branch.id, matched });

    if (matched && winnerHandleId === 'default') {
      winnerHandleId = `branch_${branch.id}`;
    }
  }

  return { matched: winnerHandleId, perBranch };
}
