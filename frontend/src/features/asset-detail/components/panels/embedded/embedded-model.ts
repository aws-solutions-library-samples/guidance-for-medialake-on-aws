/**
 * Pure helpers for the Embedded tab + browser modal.
 */

import { formatFieldValue, humanizeFieldLabel } from '@/shared/utils/fieldValue';
import type { EmbeddedGroup, RegistryItem } from '../../../api/embedded';

/** Card filter: standard name, key-field paths, and values (case-insensitive). */
export function embeddedGroupMatches(group: EmbeddedGroup, query: string): boolean {
  const q = query.trim().toLowerCase();
  if (!q) return true;
  if (group.standard.toLowerCase().includes(q)) return true;
  return Object.entries(group.keyFields).some(
    ([path, value]) =>
      path.toLowerCase().includes(q) ||
      String(value ?? '')
        .toLowerCase()
        .includes(q)
  );
}

/** Human-facing stream categories for pinned embedded fields. */
export type EmbeddedCategory = 'container' | 'video' | 'audio';

export interface EmbeddedCategoryGroup {
  id: EmbeddedCategory;
  items: Array<{ standard: string; path: string; value: unknown }>;
}

const CATEGORY_ORDER: EmbeddedCategory[] = ['container', 'video', 'audio'];

function categoryForPath(path: string): EmbeddedCategory {
  const root = path.split(/[./]/).filter(Boolean)[0]?.toLowerCase();
  if (root === 'video') return 'video';
  if (root === 'audio') return 'audio';
  return 'container';
}

/**
 * Project sparse pinned fields into Container / Video / Audio without inventing
 * per-category totals the summary API does not provide.
 */
export function categorizeEmbeddedFields(
  groups: EmbeddedGroup[],
  query = '',
  labels: Partial<Record<EmbeddedCategory, string>> = {}
): EmbeddedCategoryGroup[] {
  const needle = query.trim().toLowerCase();
  const byCategory = new Map<EmbeddedCategory, EmbeddedCategoryGroup['items']>(
    CATEGORY_ORDER.map((id) => [id, []])
  );

  for (const group of groups) {
    for (const [path, value] of Object.entries(group.keyFields)) {
      const id = categoryForPath(path);
      const matches =
        !needle ||
        labels[id]?.toLowerCase().includes(needle) ||
        group.standard.toLowerCase().includes(needle) ||
        path.toLowerCase().includes(needle) ||
        String(value ?? '')
          .toLowerCase()
          .includes(needle);
      if (matches) byCategory.get(id)?.push({ standard: group.standard, path, value });
    }
  }

  return CATEGORY_ORDER.map((id) => ({ id, items: byCategory.get(id) ?? [] })).filter(
    (group) => group.items.length > 0
  );
}

/** A concise display label for a pinned path; the full browser retains the raw path. */
export function embeddedFieldLabel(path: string, fileSizeLabel?: string): string {
  const leaf = path.split(/[./]/).filter(Boolean).pop() ?? path;
  if (/^file[_-]?size([_-]?bytes)?$/i.test(leaf) && fileSizeLabel) return fileSizeLabel;
  return humanizeFieldLabel(leaf);
}

/**
 * Human-facing pinned values use the shared metadata inference. Resolution is
 * the one common compound value that is not numeric on its own, so give its
 * dimensions readable spacing while leaving the raw browser value untouched.
 */
export function embeddedFieldValue(path: string, value: unknown): string {
  const raw = String(value ?? '').trim();
  const key = path.split(/[./]/).filter(Boolean).pop() ?? path;
  if (/^(resolution|dimensions?)$/i.test(key)) {
    const dimensions = raw.match(/^(\d+)\s*[x×]\s*(\d+)$/i);
    if (dimensions) return `${dimensions[1]} × ${dimensions[2]}`;
  }
  return formatFieldValue(value, key);
}

/** CSV export of loaded registry rows (RFC-4180 quoting). */
export function registryToCsv(items: RegistryItem[]): string {
  const quote = (value: string) => `"${value.replace(/"/g, '""')}"`;
  const lines = [
    ['standard', 'path', 'value'].join(','),
    ...items.map((item) => [quote(item.standard), quote(item.path), quote(item.value)].join(',')),
  ];
  return lines.join('\n');
}

/** JSON export of loaded registry rows. */
export function registryToJson(items: RegistryItem[]): string {
  return JSON.stringify(items, null, 2);
}

/** Trigger a client-side download of a text file. */
export function downloadText(filename: string, mime: string, content: string): void {
  const blob = new Blob([content], { type: mime });
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement('a');
  anchor.href = url;
  anchor.download = filename;
  anchor.click();
  URL.revokeObjectURL(url);
}
