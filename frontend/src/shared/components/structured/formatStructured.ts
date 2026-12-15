/**
 * Text renderings of structured values, shared by every view that shows one.
 */

import { maskSecrets } from './maskSecrets';

/**
 * Pretty-print a structured payload as JSON text, secrets masked.
 *
 * A payload that cannot be serialized (circular, or otherwise hostile) says so.
 * `String(value)` would print "[object Object]", which reads like real output.
 */
export function formatStructured(value: unknown): string {
  try {
    return JSON.stringify(maskSecrets(value), null, 2);
  } catch {
    return '<unrenderable payload>';
  }
}

/** Human-readable size. Bytes stay bytes — "0.0 KB" hides a real empty file. */
export function formatBytes(bytes: number | null | undefined): string | null {
  if (bytes == null || bytes < 0) return null;
  if (bytes < 1024) return `${bytes} B`;
  const units = ['KB', 'MB', 'GB', 'TB'];
  let value = bytes / 1024;
  let unit = 0;
  while (value >= 1024 && unit < units.length - 1) {
    value /= 1024;
    unit += 1;
  }
  return `${value.toFixed(value < 10 ? 1 : 0)} ${units[unit]}`;
}
