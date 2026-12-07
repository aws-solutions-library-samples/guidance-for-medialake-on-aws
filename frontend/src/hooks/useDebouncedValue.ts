/**
 * useDebouncedValue — returns `value` delayed by `delayMs`, resetting the timer
 * on each change. Useful for throttling server fetches driven by fast-changing
 * inputs (e.g. a search box that feeds a query key).
 *
 * The delay DEFAULTS TO THE DEPLOYMENT CONFIG (`ui.debounceMs` in aws-exports.json,
 * `VITE_UI_DEBOUNCE_MS` locally, else 300ms). Callers should omit `delayMs` so an
 * operator can retune every search box in one place: the right delay depends on how
 * far a deployment sits from its API and how expensive its list queries are, which
 * is not something a component can know. Pass an explicit value only when a
 * particular input genuinely needs to differ from the rest of the app, and say why.
 */

import { useEffect, useState } from 'react';
import { getUiDebounceMs } from '@/config/awsConfig';

export function useDebouncedValue<T>(value: T, delayMs?: number): T {
  // Resolved per render, not captured at module load: config arrives asynchronously
  // (aws-exports.json is fetched), so a component that mounts first would otherwise
  // be stuck on the default for the life of the session.
  const effectiveDelay = delayMs ?? getUiDebounceMs();
  const [debounced, setDebounced] = useState(value);
  const disabled = effectiveDelay <= 0;

  useEffect(() => {
    if (disabled) return;
    const id = setTimeout(() => setDebounced(value), effectiveDelay);
    return () => clearTimeout(id);
  }, [value, effectiveDelay, disabled]);

  // A zero delay is a supported setting ("don't debounce"), and it is served by
  // passing the live value straight through rather than by scheduling a 0ms timer.
  // A 0ms timeout still defers to the next task, which is enough to drop a fast
  // typist's last keystroke, and setting state synchronously in the effect instead
  // would cascade a second render on every change.
  return disabled ? value : debounced;
}
