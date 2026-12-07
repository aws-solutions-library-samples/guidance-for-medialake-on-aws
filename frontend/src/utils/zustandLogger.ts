/**
 * Zustand Logger Middleware
 *
 * Logs state changes in development mode for debugging.
 */

import { StateCreator, StoreMutatorIdentifier } from 'zustand';
import { logger } from './logger';

const MAX_STATE_LENGTH = 200;

/**
 * Check if running in development mode
 */
function isDevelopment(): boolean {
  return typeof window !== 'undefined' && window.location.hostname === 'localhost';
}

/**
 * Truncate state representation for logging
 */
export function truncateState(state: unknown, maxLength: number = MAX_STATE_LENGTH): string {
  try {
    const str = JSON.stringify(state);
    if (str.length <= maxLength) {
      return str;
    }
    return str.slice(0, maxLength) + '...[truncated]';
  } catch {
    return '[unserializable]';
  }
}

/**
 * Zustand middleware that logs state changes in development
 *
 * Usage:
 * ```typescript
 * const useStore = create<MyState>()(
 *   zustandLogger(
 *     (set) => ({
 *       count: 0,
 *       increment: () => set((state) => ({ count: state.count + 1 })),
 *     }),
 *     'MyStore'
 *   )
 * );
 * ```
 */
type ZustandLogger = <
  T,
  Mps extends [StoreMutatorIdentifier, unknown][] = [],
  Mcs extends [StoreMutatorIdentifier, unknown][] = [],
>(
  f: StateCreator<T, Mps, Mcs>,
  storeName?: string
) => StateCreator<T, Mps, Mcs>;

type ZustandLoggerImpl = <T>(
  f: StateCreator<T, [], []>,
  storeName?: string
) => StateCreator<T, [], []>;

const zustandLoggerImpl: ZustandLoggerImpl =
  (f, storeName = 'Store') =>
  (set, get, api) => {
    // In production, just return the original store creator
    if (!isDevelopment()) {
      return f(set, get, api);
    }

    // Wrap the set function to log state changes
    type SetState = typeof set;
    const loggedSet: SetState = (partial, replace) => {
      const prevState = get();

      // Call the original set with proper typing
      if (replace === true) {
        set(partial as Parameters<SetState>[0], true);
      } else {
        set(partial, false);
      }

      const nextState = get();

      // Log the state change
      logger.debug(`Zustand [${storeName}] state change`, {
        prevState: truncateState(prevState),
        nextState: truncateState(nextState),
      });
    };

    return f(loggedSet, get, api);
  };

export const zustandLogger = zustandLoggerImpl as ZustandLogger;

/**
 * Create a logged version of a Zustand store
 *
 * Alternative API for adding logging to existing stores
 */
export function withLogging<T>(
  createStore: StateCreator<T, [], []>,
  storeName?: string
): StateCreator<T, [], []> {
  return zustandLogger(createStore, storeName);
}
