/**
 * ACTIONS_BY_CONTEXT — which card actions each screen context exposes.
 *
 * `open` renders as the centered primary "Details" button in the action
 * bar; of the remaining ids the first INLINE_ACTION_COUNT render as inline
 * icon buttons (split left/right of Details) and the rest go to the
 * overflow menu. Minimal contexts (picker/asset-bin/agent) expose `open`
 * only, and run in non-'full' interaction mode — so they show no action
 * bar at all (plain press on the card IS open).
 *
 * compare/versions/approve are intentionally absent from CardActionId —
 * no backend capability exists yet.
 *
 * Pure module apart from lucide icon references.
 */

import {
  ExternalLinkIcon,
  HeartIcon,
  FolderPlusIcon,
  DownloadIcon,
  ShareIcon,
  InboxIcon,
  TrashIcon,
} from 'lucide-react';
import type { ComponentType } from 'react';
import type { CardActionId, CardScreenContext } from '../types';

/** How many action ids (excluding `open`) render inline vs in overflow. */
export const INLINE_ACTION_COUNT = 3;

export const ACTION_ICONS: Record<CardActionId, ComponentType<{ className?: string }>> = {
  open: ExternalLinkIcon,
  favorite: HeartIcon,
  addToCollection: FolderPlusIcon,
  download: DownloadIcon,
  share: ShareIcon,
  addToBin: InboxIcon,
  delete: TrashIcon,
};

/** i18n label keys (assets namespace). favorite's key flips with state. */
export const ACTION_LABEL_KEYS: Record<CardActionId, string> = {
  open: 'CARD_ACTIONS.DETAILS',
  favorite: 'CARD_ACTIONS.FAVORITE',
  addToCollection: 'CARD_ACTIONS.ADD_TO_COLLECTION',
  download: 'CARD_ACTIONS.DOWNLOAD',
  share: 'CARD_ACTIONS.SHARE',
  addToBin: 'CARD_ACTIONS.ADD_TO_BIN',
  delete: 'CARD_ACTIONS.DELETE',
};

export const ACTIONS_BY_CONTEXT: Record<CardScreenContext, CardActionId[]> = {
  assets: ['open', 'favorite', 'addToCollection', 'download', 'share', 'addToBin', 'delete'],
  search: ['open', 'favorite', 'addToCollection', 'download', 'share', 'addToBin'],
  collections: ['open', 'favorite', 'addToCollection', 'download', 'share', 'addToBin'],
  'collection-detail': ['open', 'favorite', 'addToCollection', 'download', 'share', 'addToBin'],
  entity: ['open', 'favorite', 'addToCollection', 'download', 'share'],
  // The entities list grid: entity cards carry no asset action bar; the
  // surface owns navigation and its own delete affordance.
  entities: [],
  'dashboard-widget': ['open', 'favorite', 'addToCollection'],
  picker: ['open'],
  'asset-bin': ['open'],
  agent: ['open'],
};
