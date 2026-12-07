/**
 * What a profile-page retrieval row says, from the request's derived status and the
 * bytes' readability.
 */

import type { MyRetrieval } from '@/features/asset-detail/api/storageTiering';

export type RetrievalRowState =
  | 'retrieving'
  | 'stalled'
  | 'retrieved'
  | 'failed'
  | 'expired'
  | 'superseded';

export function retrievalRowState(item: MyRetrieval): RetrievalRowState {
  switch (item.request.status) {
    case 'stalled':
    case 'failed':
    case 'expired':
    case 'superseded':
      return item.request.status;
    case 'completed':
      return item.readability === 'retrieved' ? 'retrieved' : 'expired';
    default:
      return item.readability === 'retrieved' ? 'retrieved' : 'retrieving';
  }
}
