/** Where a live source's media stands, as the assets service derives it on read. */
export type Liveness = 'live' | 'stalled' | 'complete';

/** Whether a value from the wire is one of the three liveness states. */
export function isLiveness(value: unknown): value is Liveness {
  return value === 'live' || value === 'stalled' || value === 'complete';
}
