/**
 * Why an item was not added: the reasons of a bulk add's failed entries, as translation keys.
 *
 * The API answers 200 with one result per entry, and a failed entry carries a stable
 * `error.code`. A person who sees "2 items could not be added" wants to know whether the item
 * is gone, the service is busy (try again) or the collection's type refuses it.
 */

import type { ItemWriteResult } from '../types';

const KNOWN_CODES = new Set([
  'REF_NOT_FOUND',
  'REF_CHECK_UNAVAILABLE',
  'INVALID_REF',
  'ITEM_KIND_NOT_ALLOWED',
  'MEDIA_TYPE_NOT_ALLOWED',
  'ASSET_NOT_RESOLVED',
  'DUPLICATE_ASSET',
  'ITEM_WRITE_CONFLICT',
]);

/** Distinct translation keys (namespace `collections`), one per kind of failure, in order. */
export function addFailureReasonKeys(results: readonly ItemWriteResult[]): string[] {
  const keys: string[] = [];
  for (const result of results) {
    if (result.status !== 'failed') continue;
    const code = result.error?.code ?? '';
    const key = `collections:ITEMS.FAILURE.${KNOWN_CODES.has(code) ? code : 'OTHER'}`;
    if (!keys.includes(key)) keys.push(key);
  }
  return keys;
}
