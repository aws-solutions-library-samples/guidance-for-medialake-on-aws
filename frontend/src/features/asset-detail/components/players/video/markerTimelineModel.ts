/**
 * Pure helpers for {@link ./MarkerTimeline}: which rows to draw, and how to name a time.
 */

import { isMarkerBarWanted } from '@/shared/player/markerBarSelection';

import type { MarkerBar } from '../../../api/segments';

/** `m:ss` / `h:mm:ss` for tooltips and accessible names. */
export function formatTimecode(ms: number): string {
  const total = Math.max(0, Math.floor(ms / 1000));
  const h = Math.floor(total / 3600);
  const m = Math.floor((total % 3600) / 60);
  const s = total % 60;
  const ss = String(s).padStart(2, '0');
  return h > 0 ? `${h}:${String(m).padStart(2, '0')}:${ss}` : `${m}:${ss}`;
}

export interface TimelineRow {
  bar: MarkerBar;
  /** False when the user hid the lane: the row stays, dimmed and unfetched. */
  visible: boolean;
}

export interface TimelineGroup {
  group: string;
  rows: TimelineRow[];
}

/**
 * The rows to draw, grouped, in the server's order.
 *
 * A lane's production bar always has a row (visible or hidden). Its candidate bar gets
 * a row only while the user has opted into that lane's candidate: an unrequested draft
 * is not something to show, dimmed or otherwise.
 */
export function timelineGroups(
  bars: readonly MarkerBar[],
  hiddenLanes: readonly string[],
  candidateLanes: readonly string[]
): TimelineGroup[] {
  const groups: TimelineGroup[] = [];
  const byName = new Map<string, TimelineGroup>();
  for (const bar of bars) {
    const wanted = isMarkerBarWanted(bar, hiddenLanes, candidateLanes);
    if (bar.alias !== 'production' && !wanted) continue;
    let group = byName.get(bar.group);
    if (!group) {
      group = { group: bar.group, rows: [] };
      byName.set(bar.group, group);
      groups.push(group);
    }
    group.rows.push({ bar, visible: wanted });
  }
  return groups;
}

/** How tall the lane rows are. */
export type TimelineDensity = 'normal' | 'compact';

const STORAGE_PREFIX = 'ml.markerTimeline.';

/** A remembered timeline preference, or the fallback when absent or unreadable. */
export function readStored<T>(key: string, fallback: T): T {
  try {
    const raw = globalThis.localStorage?.getItem(STORAGE_PREFIX + key);
    return raw == null ? fallback : (JSON.parse(raw) as T);
  } catch {
    return fallback;
  }
}

/** Remember a timeline preference; storage being unavailable is not an error. */
export function writeStored(key: string, value: unknown): void {
  try {
    globalThis.localStorage?.setItem(STORAGE_PREFIX + key, JSON.stringify(value));
  } catch {
    // Private mode or a full quota: the preference simply is not remembered.
  }
}

/** Tick spacings the ruler may use, in seconds. */
const TICK_STEPS_S = [1, 2, 5, 10, 15, 30, 60, 120, 300, 600, 900, 1800, 3600, 7200];

/** At least this many pixels between labelled ticks, so labels never collide. */
const MIN_TICK_GAP_PX = 64;

export interface RulerTick {
  ms: number;
  /** Position along the ruler, 0..1. */
  fraction: number;
}

/** Evenly spaced, round-numbered ticks that fit the ruler's width. */
export function rulerTicks(durationMs: number, widthPx: number): RulerTick[] {
  if (!(durationMs > 0) || !(widthPx > 0)) return [];
  const durationS = durationMs / 1000;
  const maxTicks = Math.max(1, Math.floor(widthPx / MIN_TICK_GAP_PX));
  const step =
    TICK_STEPS_S.find((candidate) => durationS / candidate <= maxTicks) ??
    TICK_STEPS_S[TICK_STEPS_S.length - 1];
  const ticks: RulerTick[] = [];
  for (let s = 0; s < durationS; s += step) {
    ticks.push({ ms: s * 1000, fraction: s / durationS });
  }
  return ticks;
}
