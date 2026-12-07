/**
 * Notification grouping — collapse related notifications into one row.
 *
 * Groups by `groupKey` when present, else by `type|title` (so repeated
 * "Export failed: Connection timeout" events fold into one ×N row). Singletons
 * pass through as a group of size 1. Ordered newest-first by the group's most
 * recent occurrence; occurrences within a group are newest-first too.
 *
 * Client-side over the fetched page — the center fetches a bounded list, so
 * this avoids a server aggregation + GSI migration while matching the mockup.
 */

import type { Notification } from '../types';

export interface NotificationGroup {
  /** Stable key for the group (groupKey or `type|title`). */
  key: string;
  /** The most-recent notification — drives the collapsed row's display. */
  latest: Notification;
  /** All occurrences, newest-first (length === count). */
  items: Notification[];
  count: number;
  /** ISO timestamps of the newest + oldest occurrence. */
  lastAt: string;
  firstAt: string;
  /** Number of unread occurrences in the group. */
  unreadCount: number;
}

function groupKeyOf(n: Notification): string {
  if (n.groupKey) return `gk:${n.groupKey}`;
  return `tt:${n.type}|${n.title}`;
}

/** Collapse a flat, newest-first notification list into groups. */
export function groupNotifications(notifications: Notification[]): NotificationGroup[] {
  const byKey = new Map<string, Notification[]>();
  for (const n of notifications) {
    const k = groupKeyOf(n);
    const arr = byKey.get(k);
    if (arr) arr.push(n);
    else byKey.set(k, [n]);
  }

  const groups: NotificationGroup[] = [];
  for (const [key, itemsRaw] of byKey) {
    const items = [...itemsRaw].sort(
      (a, b) => new Date(b.createdAt).getTime() - new Date(a.createdAt).getTime()
    );
    groups.push({
      key,
      latest: items[0],
      items,
      count: items.length,
      lastAt: items[0].createdAt,
      firstAt: items[items.length - 1].createdAt,
      unreadCount: items.filter((n) => !n.read).length,
    });
  }

  // Newest group first (by most-recent occurrence).
  groups.sort((a, b) => new Date(b.lastAt).getTime() - new Date(a.lastAt).getTime());
  return groups;
}
