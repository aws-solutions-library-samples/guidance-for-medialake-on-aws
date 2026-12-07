/**
 * Theme backend sync.
 *
 * The backend (`me/settings`, appearance namespace) is the source of truth for a
 * signed-in user. The theme store's localStorage copy is what the signed-out pages
 * (login) and the first paint use, and it is updated from the backend on sign-in.
 *
 * Writes are fire-and-forget with exponential backoff. Until the backend accepts a
 * write the change is marked unsynced, so a sign-in during an outage pushes the
 * local change instead of overwriting it with the older backend value.
 */

import { api, ApiError, isApiClientInitialized } from '@/shared/api';
import { logger } from '@/utils/logger';
import { clearUnsynced, markUnsynced } from '@/shared/utils/unsyncedPreference';
import type { ColorMode, ThemeTier, UserThemePreference } from '@/config/theme-types';

// Constants

const SETTINGS_ENDPOINT = 'me/settings';
const APPEARANCE_NAMESPACE = 'appearance';
const INITIAL_RETRY_DELAY_MS = 2_000;
const MAX_RETRY_DELAY_MS = 60_000;
const BACKOFF_MULTIPLIER = 2;

// Retry state (module-scoped singleton)

let pendingRetryTimer: ReturnType<typeof setTimeout> | null = null;
let currentRetryDelay = INITIAL_RETRY_DELAY_MS;

function clearPendingRetry(): void {
  if (pendingRetryTimer !== null) {
    clearTimeout(pendingRetryTimer);
    pendingRetryTimer = null;
  }
  currentRetryDelay = INITIAL_RETRY_DELAY_MS;
}

// Public API

/**
 * PUT theme preferences to the backend with exponential backoff retry.
 *
 * Fire-and-forget: callers should not await this in the critical path.
 * On failure the request is retried at 2 s → 4 s → 8 s … up to 60 s.
 */
export async function syncThemePreferences(prefs: UserThemePreference): Promise<void> {
  // A new preference cancels any pending retry (latest write wins) and starts the
  // backoff over. Retries go through attemptSync, NOT back through here: re-entering
  // this function reset the delay on every attempt, so a failing backend was retried
  // every 2 s forever instead of backing off.
  clearPendingRetry();
  markUnsynced('appearance');
  await attemptSync(prefs);
}

async function attemptSync(prefs: UserThemePreference): Promise<void> {
  if (!isApiClientInitialized()) {
    logger.debug('[ThemeSync] API client not initialized, skipping sync');
    return;
  }

  try {
    await api.patch(SETTINGS_ENDPOINT, {
      appearance: {
        theme: prefs.activeThemeId,
        tier: prefs.activeTier,
        mode: prefs.colorMode,
        reduceEffects: prefs.reduceEffects,
      },
    });
    logger.debug('[ThemeSync] Preferences synced', {
      activeThemeId: prefs.activeThemeId,
    });
    // Reset delay on success
    currentRetryDelay = INITIAL_RETRY_DELAY_MS;
    clearUnsynced('appearance');
  } catch (error) {
    if (!isTransient(error)) {
      // A 4xx (refused, no tenant, signed out) will not succeed on retry. The
      // change stays marked unsynced, so the next sign-in pushes it again.
      logger.warn('[ThemeSync] Sync refused; not retrying', {
        status: ApiError.isApiError(error) ? error.status : undefined,
      });
      currentRetryDelay = INITIAL_RETRY_DELAY_MS;
      return;
    }
    logger.warn('[ThemeSync] Sync failed, scheduling retry', {
      delay: currentRetryDelay,
      error: error instanceof Error ? error.message : String(error),
    });
    scheduleRetry(prefs);
  }
}

/** Network failures, timeouts, throttling and 5xx are worth retrying; a 4xx is not. */
function isTransient(error: unknown): boolean {
  if (!ApiError.isApiError(error)) return true;
  return error.isRetryable || error.status === 0 || error.status === 408;
}

/** The appearance a signed-in user saved, as the backend holds it. */
export interface RemoteThemePreference {
  readonly activeThemeId: string;
  /** Absent on records saved before the tier was synced. */
  readonly activeTier?: ThemeTier;
  readonly colorMode: ColorMode;
  readonly reduceEffects: boolean;
}

/**
 * What the backend says about the user's appearance:
 * - `saved`: the user has chosen a theme; it wins over the local copy.
 * - `unsaved`: the user never chose one (the backend would answer defaults); the
 *   local choice should be uploaded rather than replaced by defaults.
 * - `unavailable`: no answer (offline, error, not signed in); keep the local copy.
 */
export type RemoteThemeResult =
  | { readonly status: 'saved'; readonly prefs: RemoteThemePreference }
  | { readonly status: 'unsaved' }
  | { readonly status: 'unavailable' };

export async function fetchThemePreferences(): Promise<RemoteThemeResult> {
  if (!isApiClientInitialized()) {
    logger.debug('[ThemeSync] API client not initialized, skipping fetch');
    return { status: 'unavailable' };
  }

  try {
    const response = await api.get<{
      data: {
        appearance?: {
          theme?: string;
          tier?: string;
          mode?: string;
          reduceEffects?: boolean;
        };
        savedNamespaces?: string[];
      };
    }>(`${SETTINGS_ENDPOINT}?namespace=${APPEARANCE_NAMESPACE}`);
    const data = response.data;
    if (!data?.savedNamespaces?.includes(APPEARANCE_NAMESPACE)) {
      return { status: 'unsaved' };
    }
    const appearance = data.appearance;
    if (!appearance?.theme || (appearance.mode !== 'dark' && appearance.mode !== 'light')) {
      return { status: 'unsaved' };
    }
    const tier = appearance.tier;
    return {
      status: 'saved',
      prefs: {
        activeThemeId: appearance.theme,
        ...(tier === 'builtin' || tier === 'custom' || tier === 'admin'
          ? { activeTier: tier }
          : {}),
        colorMode: appearance.mode,
        reduceEffects: appearance.reduceEffects ?? false,
      },
    };
  } catch {
    logger.warn('[ThemeSync] Failed to fetch preferences from backend');
    return { status: 'unavailable' };
  }
}

// Internal helpers

function scheduleRetry(prefs: UserThemePreference): void {
  const delay = currentRetryDelay;

  // Advance delay for next potential failure (capped)
  currentRetryDelay = Math.min(currentRetryDelay * BACKOFF_MULTIPLIER, MAX_RETRY_DELAY_MS);

  pendingRetryTimer = setTimeout(() => {
    pendingRetryTimer = null;
    // Keeps the advanced delay: resets on success, grows again on failure.
    void attemptSync(prefs);
  }, delay);
}

// Test helpers (exported for unit tests only)

/** @internal */
export function _resetRetryState(): void {
  clearPendingRetry();
}
