/**
 * The `copies` block of a landing connector's worker `stats` answer.
 *
 * Every connector type that copies into a landing bucket answers it in the same shape,
 * beside whatever blocks the type has of its own. The platform passes the answer through
 * unread, so this module is the only reader: a malformed block is "not known" (`null`),
 * never a zero that would read as a fact.
 */

import type { Connector } from '../types';

/** Whether a connector's declaration has a landing bucket, so its page shows the overview. */
export function showsCopiesOverview(
  connector: Pick<Partial<Connector>, 'declaration'> | null | undefined
): boolean {
  return !!connector?.declaration?.landingBucket;
}

export interface CopiesStats {
  copied: number;
  waiting: number;
  failed: number;
  /** Absent when the worker does not say. */
  bytesCopied: number | null;
  /** The last change the worker took in; absent when nothing has happened yet. */
  lastEventAt: string | null;
  /** The last full check of the source against the copies; absent when none has run. */
  lastFullCheckAt: string | null;
}

const isRecord = (value: unknown): value is Record<string, unknown> =>
  typeof value === 'object' && value !== null && !Array.isArray(value);

const count = (value: unknown): number | null =>
  typeof value === 'number' && Number.isInteger(value) && value >= 0 ? value : null;

const optCount = (value: unknown): number | null =>
  typeof value === 'number' && Number.isFinite(value) && value >= 0 ? value : null;

/** An ISO 8601 time that parses, or null. */
const optTime = (value: unknown): string | null =>
  typeof value === 'string' && value && !Number.isNaN(Date.parse(value)) ? value : null;

/**
 * The copies block of a stats answer, or null when the answer has none or the three
 * required counts are not whole numbers of 0 or more.
 */
export function parseCopiesStats(raw: unknown): CopiesStats | null {
  if (!isRecord(raw) || !isRecord(raw.copies)) return null;
  const block = raw.copies;
  const copied = count(block.copied);
  const waiting = count(block.waiting);
  const failed = count(block.failed);
  if (copied === null || waiting === null || failed === null) return null;
  return {
    copied,
    waiting,
    failed,
    bytesCopied: optCount(block.bytesCopied),
    lastEventAt: optTime(block.lastEventAt),
    lastFullCheckAt: optTime(block.lastFullCheckAt),
  };
}
