/**
 * Duplicate Review feature — connector-service.
 */

export { DuplicateReviewPage } from './components/DuplicateReviewPage';
export {
  duplicateReviewKeys,
  useDuplicateReviewDetail,
  useDuplicateReviewList,
  useResolveDuplicateReview,
} from './api';
export type {
  DuplicateReviewCandidate,
  DuplicateReviewScope,
  DuplicateReviewStatus,
  ResolutionAction,
  ResolveDuplicateInput,
  ResolveDuplicateResult,
} from './types';
