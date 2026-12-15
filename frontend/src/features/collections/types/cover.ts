/** Cover wire types (`collections/{id}/cover/{slot}`). */

import type { CoverSlot } from './collection';

export type SetCoverInput =
  | { source: 'asset'; assetId: string; representation?: string }
  /** `imageBase64` is at most 2 MiB decoded. */
  | { source: 'upload'; imageBase64: string; credit?: string }
  | { source: 'auto' };

export interface CoverCredit {
  slot: CoverSlot;
  source: 'asset' | 'upload';
  credit?: string;
  assetId?: string;
  representation?: string;
}

export interface CoverCreditsResponse {
  credits: CoverCredit[];
}
