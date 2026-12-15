import { formatRelativeTime } from '@/shared/utils/format';
import type { TreeNodeEntity } from './tree-store';

type Translate = (key: string, vars?: Record<string, unknown>) => string;

/**
 * What a row's number means: its own items, its sub-collections and the items under the whole
 * subtree, with the time the server took the counts (the rollup lags a write by about a second).
 */
export function countsTitle(entity: TreeNodeEntity, t: Translate): string {
  const parts = [t('COUNTS.ITEMS', { count: entity.assetCount })];
  if ((entity.subCollectionCount ?? 0) > 0) {
    parts.push(t('COUNTS.COLLECTIONS', { count: entity.subCollectionCount }));
  }
  if ((entity.subtreeItemCount ?? 0) > entity.assetCount) {
    parts.push(t('HEADER.IN_SUBTREE', { count: entity.subtreeItemCount }));
  }
  const text = parts.join(' · ');
  return entity.countsAsOf
    ? `${text} (${t('HEADER.AS_OF', { when: formatRelativeTime(entity.countsAsOf) })})`
    : text;
}
