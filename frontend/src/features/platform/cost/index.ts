/**
 * Cross-domain cost — the platform-level answer to "where did the money go".
 */

export { CostPage } from './components/CostPage';
export { ReconciliationBanner } from './components/ReconciliationBanner';
export { costKeys, useCostReconciliation, useCrossDomainCost } from './api';
export type {
  CostGroup,
  CostGroupBy,
  CrossDomainCostResponse,
  ReconciliationResponse,
  ReconciliationStatus,
} from './types';
