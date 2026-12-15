import type { AvailableSource } from '../../types';

/**
 * Whether a worker answered as a tree: its entries say which parent they sit in, or one
 * of them is the store's root (which sits in nothing).
 */
export function isTreeListing(items: readonly AvailableSource[]): boolean {
  return items.some((item) => typeof item.parent === 'string' || item.root === true);
}

/** Whether the entry is the store's root (the whole account), never opened as a folder. */
export function isStoreRoot(source: AvailableSource): boolean {
  return source.root === true;
}
