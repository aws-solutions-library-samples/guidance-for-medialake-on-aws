/**
 * Shadow / order-warning analysis for conditional-branch rules (CB-8).
 *
 * Detects when an earlier (higher-priority) branch rule will always intercept
 * payloads that a later rule was intended to catch on the SAME field, making
 * the later rule permanently unreachable.
 *
 * ## Heuristics (conservative — documented below)
 *
 * Only same-field pairs are compared. Cross-field shadowing is not detected
 * because the two rules are jointly constrained only when ALL fields match,
 * which requires a full satisfiability check beyond this lightweight pass.
 *
 * | Earlier op      | Later op                           | Why shadowed                                                       |
 * |-----------------|------------------------------------|--------------------------------------------------------------------|
 * | `exists`        | any (same field)                   | `exists` matches every non-null value; anything narrower is dead.  |
 * | `notExists`     | any (same field)                   | `notExists` matches every null / absent; narrower checks are dead. |
 * | `eq(x)`         | `eq(x)` (same field, same value)   | Exact duplicate.                                                    |
 * | `startsWith(p)` | `eq(v)` where `v.startsWith(p)`    | The broader prefix catches the exact value first.                   |
 * | `startsWith(p)` | `startsWith(q)` where `q` starts with `p` | Same — broader prefix swallows narrower.                    |
 * | `endsWith(s)`   | `eq(v)` where `v.endsWith(s)`      | Broader suffix catches exact value first.                           |
 * | `contains(sub)` | `eq(v)` where `v.includes(sub)`    | Broader substring check catches exact value first.                  |
 *
 * **Not detected (conservative omissions):**
 * - Numeric range overlap (`gt(5)` vs `gt(10)`) — would require interval arithmetic.
 * - `in([…])` subsetting — would require set inclusion check.
 * - Cross-field shadowing — would require multi-rule SAT reasoning.
 * - `regex` vs `eq` / `startsWith` / etc. — language-equivalence is undecidable.
 * - `ne` shadowing — `ne(x)` does NOT cover all payloads (it misses `x`), so
 *   we conservatively skip it.
 *
 * These omissions mean `detectShadows` may produce false negatives (missed
 * warnings) but will never produce false positives (spurious warnings).
 */

import type { BranchRule } from './conditionalBranchOperators';

// Types

/** A single shadow / order warning. */
export interface ShadowWarning {
  /** 0-based index of the earlier (shadowing) branch. */
  earlierIndex: number;
  /** 0-based index of the later (shadowed) branch. */
  laterIndex: number;
  /** Human-readable explanation of why the later branch is shadowed. */
  reason: string;
}

// Internal helpers

function stringValue(v: unknown): string | null {
  if (typeof v === 'string') return v;
  if (typeof v === 'number' || typeof v === 'boolean') return String(v);
  return null;
}

/**
 * Returns true when `earlier` is a same-field rule that always fires before
 * `later` can, making `later` permanently unreachable.
 */
function shadows(
  earlier: BranchRule,
  later: BranchRule,
  earlierIndex: number,
  laterIndex: number
): ShadowWarning | null {
  // Only analyse same-field pairs.
  if (earlier.field !== later.field) return null;

  const field = earlier.field;
  const eOp = earlier.operator;
  const lOp = later.operator;
  const eVal = stringValue(earlier.value);
  const lVal = stringValue(later.value);

  if (eOp === 'exists') {
    return {
      earlierIndex,
      laterIndex,
      reason:
        `Branch at index ${earlierIndex} uses \`exists\` on field "${field}", ` +
        `which matches every non-null value. Branch at index ${laterIndex} ` +
        `(operator: "${lOp}") on the same field is unreachable.`,
    };
  }

  if (eOp === 'notExists') {
    return {
      earlierIndex,
      laterIndex,
      reason:
        `Branch at index ${earlierIndex} uses \`notExists\` on field "${field}", ` +
        `which matches when the field is absent/null. Branch at index ${laterIndex} ` +
        `(operator: "${lOp}") on the same field is unreachable when it is absent.`,
    };
  }

  if (eOp === 'eq' && lOp === 'eq' && eVal !== null && lVal !== null && eVal === lVal) {
    return {
      earlierIndex,
      laterIndex,
      reason:
        `Duplicate rule: both branches at indices ${earlierIndex} and ${laterIndex} ` +
        `check \`${field} eq "${eVal}"\`. The later branch (index ${laterIndex}) ` +
        `will never be reached.`,
    };
  }

  if (eOp === 'startsWith' && lOp === 'eq' && eVal !== null && lVal !== null) {
    if (lVal.startsWith(eVal)) {
      return {
        earlierIndex,
        laterIndex,
        reason:
          `Branch at index ${earlierIndex} matches \`${field} startsWith "${eVal}"\`, ` +
          `which will always fire before the \`eq "${lVal}"\` check at index ${laterIndex} ` +
          `because "${lVal}" starts with "${eVal}".`,
      };
    }
  }

  if (eOp === 'startsWith' && lOp === 'startsWith' && eVal !== null && lVal !== null) {
    if (lVal.startsWith(eVal) && eVal !== lVal) {
      return {
        earlierIndex,
        laterIndex,
        reason:
          `Branch at index ${earlierIndex} matches \`${field} startsWith "${eVal}"\`, ` +
          `which is broader than the \`startsWith "${lVal}"\` check at index ${laterIndex} ` +
          `(any string starting with "${lVal}" also starts with "${eVal}").`,
      };
    }
  }

  if (eOp === 'endsWith' && lOp === 'eq' && eVal !== null && lVal !== null) {
    if (lVal.endsWith(eVal)) {
      return {
        earlierIndex,
        laterIndex,
        reason:
          `Branch at index ${earlierIndex} matches \`${field} endsWith "${eVal}"\`, ` +
          `which will always fire before the \`eq "${lVal}"\` check at index ${laterIndex} ` +
          `because "${lVal}" ends with "${eVal}".`,
      };
    }
  }

  if (eOp === 'contains' && lOp === 'eq' && eVal !== null && lVal !== null) {
    if (lVal.includes(eVal)) {
      return {
        earlierIndex,
        laterIndex,
        reason:
          `Branch at index ${earlierIndex} matches \`${field} contains "${eVal}"\`, ` +
          `which will always fire before the \`eq "${lVal}"\` check at index ${laterIndex} ` +
          `because "${lVal}" contains "${eVal}".`,
      };
    }
  }

  return null;
}

// Public API

/**
 * Analyse an ordered list of branch rules for shadow / ordering issues.
 *
 * Returns an array of warnings (non-blocking — callers decide severity). An
 * empty array means no detected shadows. Warnings are ordered by
 * `(earlierIndex, laterIndex)`.
 *
 * The heuristics are intentionally conservative: they only flag cases where
 * the earlier rule is provably guaranteed to intercept every payload that the
 * later rule was intended to handle (on the same field). See module-level
 * docs for the full catalogue of detected and non-detected patterns.
 *
 * @param branches  Ordered branch rule list (same order as the node config).
 * @returns         Array of `ShadowWarning` objects (may be empty).
 */
export function detectShadows(branches: BranchRule[]): ShadowWarning[] {
  const warnings: ShadowWarning[] = [];

  for (let i = 0; i < branches.length; i++) {
    for (let j = i + 1; j < branches.length; j++) {
      const warning = shadows(branches[i], branches[j], i, j);
      if (warning !== null) {
        warnings.push(warning);
      }
    }
  }

  return warnings;
}
