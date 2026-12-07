/**
 * Cross-domain cost types.
 *
 * Money is an exact decimal STRING on every one of these, never a number. The
 * backend accumulates in integer pico-dollars and stringifies, because summing USD
 * floats compounds binary-float error into the figure a customer is billed
 * against. Format with `formatCurrency`; never parse and re-add.
 */

/** One group in the conformed breakdown — a domain, or a cost dimension. */
export interface CostGroup {
  /** Friendly-ish label from the query; a domain namespace or dimension id. */
  label: string;
  /** Exact decimal string in `currency`. */
  amount: string;
  pricedFacts: number;
  /**
   * Consumption recorded with no rate available. Never added to `amount` as zero,
   * because that would report a discount that did not happen.
   */
  unpricedFacts: number;
}

export type CostGroupBy = 'domain' | 'dimension';

/** `GET /platform/cost` — the conformed, deduplicated cross-domain breakdown. */
export interface CrossDomainCostResponse {
  groupBy: CostGroupBy;
  /** The window the backend actually applied (half-open; `to` exclusive). */
  from: string;
  to: string;
  currency: string;
  /** Exact decimal string. The backend's own total, not a sum of the groups. */
  total: string;
  pricedFacts: number;
  unpricedFacts: number;
  groups: CostGroup[];
  /**
   * The domains whose published exports were read.
   *
   * Surfaced so a reader can tell "this domain spent nothing" from "this domain
   * was not included in the query at all" — which look identical in a total.
   */
  publishers: string[];
}

/**
 * Reconciliation verdict states.
 *
 * `no_data` is not a drift of zero. "We have not checked" and "we checked and it
 * matched" are opposite statements, and a dashboard that renders them the same way
 * is claiming an assurance it does not have.
 */
export type ReconciliationStatus = 'aligned' | 'drift' | 'input_unavailable' | 'no_data';

/** `GET /platform/cost/reconciliation` — computed vs billed. */
export interface ReconciliationResponse {
  status: ReconciliationStatus;
  lookbackHours: number;
  /** Absent when the reconciler has not run in the lookback window. */
  lastRunAt?: string | null;
  /** Why there is no verdict. Present only for `no_data`. */
  reason?: string;
  /** Signed fraction of the bill. Positive means we computed MORE than billed. */
  driftRatio?: number | null;
  /** Signed absolute drift in USD. */
  driftAbsolute?: number | null;
  actionable?: boolean;
  inputUnavailable?: boolean;
}
