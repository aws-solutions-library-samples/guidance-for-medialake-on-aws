/**
 * Pure helpers for stored `model_reference` values, shared by the picker
 * (ModelReferenceField) and the canvas node chip (NodeFaceParams) so both name
 * a model the same way.
 */
import type { SelectableItem } from '@/features/ai/models/types';

/** Stable, collision-free key for a selectable item. */
export function itemKey(item: SelectableItem): string {
  return item.kind === 'alias'
    ? `alias:${item.aliasId}`
    : `pm:${item.providerId}/${item.providerModelId}`;
}

/** Derive the currently-selected item key from a stored tagged reference. */
export function selectedKeyFromValue(value: unknown): string | null {
  if (!value || typeof value !== 'object') return null;
  const v = value as Record<string, unknown>;
  if ((v.kind === 'alias' || (!v.kind && v.aliasId)) && typeof v.aliasId === 'string') {
    return `alias:${v.aliasId}`;
  }
  if (typeof v.providerId === 'string' && typeof v.providerModelId === 'string') {
    return `pm:${v.providerId}/${v.providerModelId}`;
  }
  return null;
}

/**
 * The catalog display name for a stored model reference, or `null` if the
 * reference is not in `items` (not yet loaded, withdrawn, or another tenant's).
 * Shared by the picker and the canvas node chip so both name a model the same way.
 */
export function modelReferenceDisplayName(
  value: unknown,
  items: readonly SelectableItem[] | undefined
): string | null {
  const key = selectedKeyFromValue(value);
  if (!key || !items) return null;
  return items.find((i) => itemKey(i) === key)?.displayName ?? null;
}
