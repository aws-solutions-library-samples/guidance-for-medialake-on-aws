/**
 * Reading a block's published rows the way the server resolves them
 * (`domain.live_version`): one live row per major; a write resolves to the highest active
 * major, else the highest deprecated one.
 */

import type { BlockVersion } from './types';

const byNumberDesc = (a: BlockVersion, b: BlockVersion) =>
  b.major - a.major || b.minor - a.minor || b.patch - a.patch;

/** The newest live row: the highest active major's live row, else the highest deprecated. */
export function newestLive(versions: BlockVersion[]): BlockVersion | null {
  const pick = (status: string) =>
    versions.filter((v) => v.status === status).sort(byNumberDesc)[0];
  return pick('active') ?? pick('deprecated') ?? null;
}

export interface MajorRow {
  major: number;
  /** The newest row that is not superseded: the live row, or the archived one. */
  current: BlockVersion;
  /** Older rows of the major, newest first. */
  history: BlockVersion[];
}

/** Group a block's published rows by major, newest major first. */
export function groupByMajor(versions: BlockVersion[]): MajorRow[] {
  const majors = new Map<number, BlockVersion[]>();
  for (const version of versions) {
    if (version.status === 'draft') continue;
    majors.set(version.major, [...(majors.get(version.major) ?? []), version]);
  }
  return [...majors.entries()]
    .sort(([a], [b]) => b - a)
    .map(([major, rows]) => {
      const sorted = [...rows].sort(byNumberDesc);
      const current = sorted.find((row) => row.status !== 'superseded') ?? sorted[0];
      return { major, current, history: sorted.filter((row) => row !== current) };
    });
}

/** Whether the block has ever published a version (a block that has can never be deleted). */
export function everPublished(latestMajor: number, versions: BlockVersion[]): boolean {
  return latestMajor > 0 || versions.some((version) => version.status !== 'draft');
}
