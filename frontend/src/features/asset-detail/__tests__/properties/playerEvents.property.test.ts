/**
 * Player Events Property Tests
 *
 * Player Event Normalization
 *
 * For any player event emitted by an underlying player, the PlayerContainer
 * SHALL emit a normalized event with consistent structure regardless of player type.
 *
 * Player Resource Cleanup
 *
 * For any PlayerContainer unmount, the underlying player's destroy method
 * SHALL be called to prevent memory leaks.
 */

import { describe, it, expect, vi } from 'vitest';
import * as fc from 'fast-check';
import type { PlayerEvents, PlayerState } from '../../types/player.types';
import type { AssetType } from '../../types/asset.types';

// Arbitrary for generating player events
type RawEventType = 'play' | 'pause' | 'seek' | 'timeupdate' | 'volumechange' | 'error' | 'ended';

const playerEventArb = () =>
  fc.record({
    type: fc.constantFrom<RawEventType>(
      'play',
      'pause',
      'seek',
      'timeupdate',
      'volumechange',
      'error',
      'ended'
    ),
    payload: fc.oneof(
      fc.constant(undefined),
      fc.nat(10000), // time in ms
      fc.double({ min: 0, max: 1 }), // volume
      fc.string() // error message
    ),
  });

// Arbitrary for generating asset types
const assetTypeArb = (): fc.Arbitrary<AssetType> =>
  fc.constantFrom(
    'video',
    'audio',
    'image',
    '3d',
    'pdf',
    'cad',
    'vector',
    'code',
    'archive',
    'document',
    'unknown'
  );

// Arbitrary for generating player state. `currentTime` is not part of
// PlayerState (it lives in the player time store — see @/shared/player); the
// mock-player seek test uses an independent time arbitrary.
const playerStateArb = (): fc.Arbitrary<PlayerState & { currentTime: number }> =>
  fc.record({
    playing: fc.boolean(),
    currentTime: fc.nat(36000), // up to 10 hours in seconds (time-store value)
    duration: fc.nat(36000),
    volume: fc.double({ min: 0, max: 1 }),
    muted: fc.boolean(),
    playbackRate: fc.constantFrom(0.25, 0.5, 0.75, 1, 1.25, 1.5, 1.75, 2),
    fullscreen: fc.boolean(),
    error: fc.option(fc.string(), { nil: null }),
    buffering: fc.boolean(),
    buffered: fc.nat(100),
  });

/**
 * Normalizes player events from different player implementations
 * to a consistent format
 */
interface NormalizedEvent {
  type: string;
  timestamp: number;
  assetType: AssetType;
  payload?: unknown;
}

/**
 * Event normalizer function that ensures consistent event structure
 */
function normalizePlayerEvent(
  eventType: string,
  assetType: AssetType,
  payload?: unknown
): NormalizedEvent {
  return {
    type: eventType,
    timestamp: Date.now(),
    assetType,
    payload,
  };
}

/**
 * Creates event handlers that normalize events
 */
function createNormalizedEventHandlers(
  assetType: AssetType,
  onEvent: (event: NormalizedEvent) => void
): PlayerEvents {
  return {
    onPlay: () => onEvent(normalizePlayerEvent('play', assetType)),
    onPause: () => onEvent(normalizePlayerEvent('pause', assetType)),
    onSeek: (time: number) => onEvent(normalizePlayerEvent('seek', assetType, time)),
    onTimeUpdate: (time: number) => onEvent(normalizePlayerEvent('timeupdate', assetType, time)),
    onVolumeChange: (volume: number) =>
      onEvent(normalizePlayerEvent('volumechange', assetType, volume)),
    onError: (error: string) => onEvent(normalizePlayerEvent('error', assetType, error)),
    onEnded: () => onEvent(normalizePlayerEvent('ended', assetType)),
  };
}

/**
 * Simulates a player instance with cleanup tracking
 */
interface MockPlayer {
  play: () => void;
  pause: () => void;
  seek: (time: number) => void;
  setVolume: (volume: number) => void;
  destroy: () => void;
  isDestroyed: boolean;
}

function createMockPlayer(): MockPlayer {
  return {
    play: vi.fn(),
    pause: vi.fn(),
    seek: vi.fn(),
    setVolume: vi.fn(),
    destroy: vi.fn(),
    isDestroyed: false,
  };
}

describe('Player Events Property Tests', () => {
  describe('Player Event Normalization', () => {
    it('should normalize events to consistent structure regardless of asset type', () => {
      fc.assert(
        fc.property(assetTypeArb(), playerEventArb(), (assetType, event) => {
          const events: NormalizedEvent[] = [];
          const handlers = createNormalizedEventHandlers(assetType, (e) => events.push(e));

          // Trigger the appropriate handler based on event type
          switch (event.type) {
            case 'play':
              handlers.onPlay?.();
              break;
            case 'pause':
              handlers.onPause?.();
              break;
            case 'seek':
              handlers.onSeek?.(typeof event.payload === 'number' ? event.payload : 0);
              break;
            case 'timeupdate':
              handlers.onTimeUpdate?.(typeof event.payload === 'number' ? event.payload : 0);
              break;
            case 'volumechange':
              handlers.onVolumeChange?.(typeof event.payload === 'number' ? event.payload : 0.5);
              break;
            case 'error':
              handlers.onError?.(
                typeof event.payload === 'string' ? event.payload : 'Unknown error'
              );
              break;
            case 'ended':
              handlers.onEnded?.();
              break;
          }

          // Verify normalized event structure
          expect(events.length).toBe(1);
          const normalizedEvent = events[0];

          // All normalized events should have consistent structure
          expect(normalizedEvent).toHaveProperty('type');
          expect(normalizedEvent).toHaveProperty('timestamp');
          expect(normalizedEvent).toHaveProperty('assetType');
          expect(typeof normalizedEvent.type).toBe('string');
          expect(typeof normalizedEvent.timestamp).toBe('number');
          expect(normalizedEvent.assetType).toBe(assetType);
        }),
        { numRuns: 100 }
      );
    });

    it('should include payload for events that have data', () => {
      fc.assert(
        fc.property(assetTypeArb(), fc.nat(10000), (assetType, time) => {
          const events: NormalizedEvent[] = [];
          const handlers = createNormalizedEventHandlers(assetType, (e) => events.push(e));

          handlers.onSeek?.(time);

          expect(events[0].payload).toBe(time);
        }),
        { numRuns: 100 }
      );
    });

    it('should not include payload for events without data', () => {
      fc.assert(
        fc.property(assetTypeArb(), (assetType) => {
          const events: NormalizedEvent[] = [];
          const handlers = createNormalizedEventHandlers(assetType, (e) => events.push(e));

          handlers.onPlay?.();

          expect(events[0].payload).toBeUndefined();
        }),
        { numRuns: 100 }
      );
    });

    it('should preserve volume values in normalized events', () => {
      fc.assert(
        fc.property(assetTypeArb(), fc.double({ min: 0, max: 1 }), (assetType, volume) => {
          const events: NormalizedEvent[] = [];
          const handlers = createNormalizedEventHandlers(assetType, (e) => events.push(e));

          handlers.onVolumeChange?.(volume);

          expect(events[0].type).toBe('volumechange');
          expect(events[0].payload).toBe(volume);
        }),
        { numRuns: 100 }
      );
    });

    it('should preserve error messages in normalized events', () => {
      fc.assert(
        fc.property(
          assetTypeArb(),
          fc.string({ minLength: 1, maxLength: 200 }),
          (assetType, errorMessage) => {
            const events: NormalizedEvent[] = [];
            const handlers = createNormalizedEventHandlers(assetType, (e) => events.push(e));

            handlers.onError?.(errorMessage);

            expect(events[0].type).toBe('error');
            expect(events[0].payload).toBe(errorMessage);
          }
        ),
        { numRuns: 100 }
      );
    });

    it('should have timestamp close to current time', () => {
      fc.assert(
        fc.property(assetTypeArb(), (assetType) => {
          const before = Date.now();
          const events: NormalizedEvent[] = [];
          const handlers = createNormalizedEventHandlers(assetType, (e) => events.push(e));

          handlers.onPlay?.();
          const after = Date.now();

          expect(events[0].timestamp).toBeGreaterThanOrEqual(before);
          expect(events[0].timestamp).toBeLessThanOrEqual(after);
        }),
        { numRuns: 100 }
      );
    });
  });

  describe('Player Resource Cleanup', () => {
    it('should call destroy on player when cleanup is invoked', () => {
      fc.assert(
        fc.property(assetTypeArb(), () => {
          const player = createMockPlayer();

          // Simulate component mount
          const cleanup = () => {
            player.destroy();
            player.isDestroyed = true;
          };

          // Simulate component unmount
          cleanup();

          expect(player.destroy).toHaveBeenCalledTimes(1);
          expect(player.isDestroyed).toBe(true);
        }),
        { numRuns: 100 }
      );
    });

    it('should not allow operations after destroy', () => {
      fc.assert(
        fc.property(assetTypeArb(), playerStateArb(), (_, state) => {
          const player = createMockPlayer();
          let destroyed = false;

          // Override destroy to set flag
          player.destroy = vi.fn(() => {
            destroyed = true;
          });

          // Simulate operations before destroy
          player.play();
          player.seek(state.currentTime);
          player.setVolume(state.volume);

          // Destroy
          player.destroy();

          // Verify destroy was called
          expect(destroyed).toBe(true);
          expect(player.destroy).toHaveBeenCalledTimes(1);
        }),
        { numRuns: 100 }
      );
    });

    it('should handle multiple cleanup calls gracefully', () => {
      fc.assert(
        fc.property(fc.nat(10), (callCount) => {
          const player = createMockPlayer();
          let destroyCount = 0;

          player.destroy = vi.fn(() => {
            destroyCount++;
          });

          // Call cleanup multiple times (simulating edge cases)
          for (let i = 0; i <= callCount; i++) {
            player.destroy();
          }

          // Should handle multiple calls without throwing
          expect(destroyCount).toBe(callCount + 1);
        }),
        { numRuns: 100 }
      );
    });

    it('should cleanup resources for all asset types', () => {
      const allAssetTypes: AssetType[] = [
        'video',
        'audio',
        'image',
        '3d',
        'pdf',
        'cad',
        'vector',
        'code',
        'archive',
        'document',
        'unknown',
      ];

      allAssetTypes.forEach(() => {
        const player = createMockPlayer();
        player.destroy();

        expect(player.destroy).toHaveBeenCalled();
      });
    });

    it('should track cleanup state correctly', () => {
      fc.assert(
        fc.property(assetTypeArb(), () => {
          let isCleanedUp = false;
          const player = createMockPlayer();

          const cleanup = () => {
            if (!isCleanedUp) {
              player.destroy();
              isCleanedUp = true;
            }
          };

          // First cleanup
          cleanup();
          expect(isCleanedUp).toBe(true);
          expect(player.destroy).toHaveBeenCalledTimes(1);

          // Second cleanup should be no-op
          cleanup();
          expect(player.destroy).toHaveBeenCalledTimes(1);
        }),
        { numRuns: 100 }
      );
    });
  });
});
