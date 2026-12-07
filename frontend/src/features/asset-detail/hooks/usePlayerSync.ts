/**
 * usePlayerSync Hook
 *
 * Persists player preferences across sessions:
 * - volume → localStorage (global) + the assetDetailStore player state
 * - playback position → localStorage (per asset), THROTTLED
 *
 * The ticking `currentTime` is deliberately NOT written to the Zustand store
 * — it lives in the shared player time store (`detailPlayerTimeStore`) so
 * playback does not re-render store subscribers 4x/second. Position
 * persistence throttles localStorage writes and flushes on unmount, so a
 * refresh mid-playback loses at most a few seconds.
 *
 * @requirements 13.1
 */

import { useEffect, useCallback, useRef } from 'react';
import { useAssetDetailActions, usePlayerState } from '../store/assetDetailStore';
import type { PlayerState } from '../types/player.types';

export interface UsePlayerSyncOptions {
  /** Asset ID for tracking */
  assetId: string;
  /** Whether to persist volume across sessions */
  persistVolume?: boolean;
  /** Whether to persist playback position */
  persistPosition?: boolean;
}

export interface UsePlayerSyncReturn {
  /** Current player state from store */
  storedState: PlayerState;
  /** Sync low-frequency player state (volume, playing, duration) to the store */
  syncState: (state: Partial<PlayerState>) => void;
  /**
   * Record the current playback position. Safe to call on every time tick —
   * localStorage writes are throttled and flushed on unmount.
   */
  persistPosition: (time: number) => void;
  /** Get stored position for asset */
  getStoredPosition: () => number;
  /** Get stored volume */
  getStoredVolume: () => number;
}

// Storage keys
const VOLUME_KEY = 'medialake:player:volume';
const POSITION_PREFIX = 'medialake:player:position:';

/** Minimum interval between localStorage position writes. */
const POSITION_WRITE_INTERVAL_MS = 3000;

/**
 * Hook for syncing player preferences with the store and localStorage
 */
export function usePlayerSync({
  assetId,
  persistVolume = true,
  persistPosition: persistPositionEnabled = true,
}: UsePlayerSyncOptions): UsePlayerSyncReturn {
  const storedState = usePlayerState();
  const actions = useAssetDetailActions();

  // Throttle bookkeeping for position writes.
  const lastWriteAtRef = useRef(0);
  const pendingPositionRef = useRef<number | null>(null);

  const writePosition = useCallback(
    (time: number) => {
      try {
        localStorage.setItem(`${POSITION_PREFIX}${assetId}`, String(time));
      } catch {
        // Ignore localStorage errors
      }
    },
    [assetId]
  );

  // Sync low-frequency state (volume, playing, duration) to the store.
  const syncState = useCallback(
    (state: Partial<PlayerState>) => {
      actions.updatePlayerState(state);

      // Persist volume to localStorage
      if (persistVolume && state.volume !== undefined) {
        try {
          localStorage.setItem(VOLUME_KEY, String(state.volume));
        } catch {
          // Ignore localStorage errors
        }
      }
    },
    [actions, persistVolume]
  );

  // Throttled position persistence — call freely from onTimeUpdate.
  const persistPosition = useCallback(
    (time: number) => {
      if (!persistPositionEnabled) return;
      pendingPositionRef.current = time;
      const now = Date.now();
      if (now - lastWriteAtRef.current >= POSITION_WRITE_INTERVAL_MS) {
        lastWriteAtRef.current = now;
        writePosition(time);
        pendingPositionRef.current = null;
      }
    },
    [persistPositionEnabled, writePosition]
  );

  // Flush any pending (throttled-away) position on unmount / asset change.
  useEffect(() => {
    return () => {
      if (pendingPositionRef.current !== null) {
        writePosition(pendingPositionRef.current);
        pendingPositionRef.current = null;
      }
    };
  }, [writePosition]);

  // Get stored position for asset
  const getStoredPosition = useCallback((): number => {
    if (!persistPositionEnabled) return 0;

    try {
      const stored = localStorage.getItem(`${POSITION_PREFIX}${assetId}`);
      if (stored) {
        const position = parseFloat(stored);
        return isNaN(position) ? 0 : position;
      }
    } catch {
      // Ignore localStorage errors
    }
    return 0;
  }, [assetId, persistPositionEnabled]);

  // Get stored volume
  const getStoredVolume = useCallback((): number => {
    if (!persistVolume) return 1;

    try {
      const stored = localStorage.getItem(VOLUME_KEY);
      if (stored) {
        const volume = parseFloat(stored);
        return isNaN(volume) ? 1 : Math.max(0, Math.min(1, volume));
      }
    } catch {
      // Ignore localStorage errors
    }
    return 1;
  }, [persistVolume]);

  // Initialize store with persisted volume on mount
  useEffect(() => {
    actions.updatePlayerState({ volume: getStoredVolume() });
  }, [actions, getStoredVolume]);

  // Clean up old position entries periodically
  useEffect(() => {
    const cleanupOldPositions = () => {
      try {
        const keys = Object.keys(localStorage);
        const positionKeys = keys.filter((key) => key.startsWith(POSITION_PREFIX));

        // Keep only the 50 most recent positions
        if (positionKeys.length > 50) {
          // Sort by key (which includes asset ID) and remove oldest
          const toRemove = positionKeys.slice(0, positionKeys.length - 50);
          toRemove.forEach((key) => localStorage.removeItem(key));
        }
      } catch {
        // Ignore localStorage errors
      }
    };

    cleanupOldPositions();
  }, []);

  return {
    storedState,
    syncState,
    persistPosition,
    getStoredPosition,
    getStoredVolume,
  };
}
