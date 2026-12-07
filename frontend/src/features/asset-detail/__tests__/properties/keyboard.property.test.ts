/**
 * Keyboard Shortcuts Property Tests
 *
 * Keyboard Shortcut Panel Toggle
 *
 * For any keyboard shortcut press (`[` or `]`), the corresponding panel's
 * open state SHALL toggle.
 */

import { describe, it, expect, beforeEach, vi } from 'vitest';
import * as fc from 'fast-check';
import { renderHook, act } from '@testing-library/react';

// Mock the store
const mockToggleLeftPanel = vi.fn();
const mockToggleRightPanel = vi.fn();
const mockPlayerState = {
  playing: false,
  currentTime: 0,
  duration: 100,
  volume: 1,
  muted: false,
  playbackRate: 1,
  fullscreen: false,
  error: null,
  buffering: false,
  buffered: 0,
};

vi.mock('../../store/assetDetailStore', () => ({
  useAssetDetailActions: () => ({
    toggleLeftPanel: mockToggleLeftPanel,
    toggleRightPanel: mockToggleRightPanel,
  }),
  usePlayerState: () => mockPlayerState,
}));

import { useAssetDetailKeyboard, KEYBOARD_SHORTCUTS } from '../../hooks/useAssetDetailKeyboard';

describe('Keyboard Shortcuts Property Tests', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  describe('Keyboard Shortcut Panel Toggle', () => {
    it('should toggle left panel when [ key is pressed', () => {
      fc.assert(
        fc.property(fc.nat(10), (repeatCount) => {
          mockToggleLeftPanel.mockClear();

          const { unmount } = renderHook(() => useAssetDetailKeyboard({ enabled: true }));

          // Simulate pressing [ key multiple times
          for (let i = 0; i <= repeatCount; i++) {
            act(() => {
              const event = new KeyboardEvent('keydown', { key: '[' });
              document.dispatchEvent(event);
            });
          }

          // Should have been called once for each press
          expect(mockToggleLeftPanel).toHaveBeenCalledTimes(repeatCount + 1);

          // Clean up
          unmount();
        }),
        { numRuns: 100 }
      );
    });

    it('should toggle right panel when ] key is pressed', () => {
      fc.assert(
        fc.property(fc.nat(10), (repeatCount) => {
          mockToggleRightPanel.mockClear();

          const { unmount } = renderHook(() => useAssetDetailKeyboard({ enabled: true }));

          // Simulate pressing ] key multiple times
          for (let i = 0; i <= repeatCount; i++) {
            act(() => {
              const event = new KeyboardEvent('keydown', { key: ']' });
              document.dispatchEvent(event);
            });
          }

          // Should have been called once for each press
          expect(mockToggleRightPanel).toHaveBeenCalledTimes(repeatCount + 1);

          // Clean up
          unmount();
        }),
        { numRuns: 100 }
      );
    });

    it('should not toggle panels when disabled', () => {
      fc.assert(
        fc.property(fc.constantFrom('[', ']'), fc.nat(5), (key, repeatCount) => {
          mockToggleLeftPanel.mockClear();
          mockToggleRightPanel.mockClear();

          const { unmount } = renderHook(() => useAssetDetailKeyboard({ enabled: false }));

          // Simulate pressing keys
          for (let i = 0; i <= repeatCount; i++) {
            act(() => {
              const event = new KeyboardEvent('keydown', { key });
              document.dispatchEvent(event);
            });
          }

          // Should not have been called
          expect(mockToggleLeftPanel).not.toHaveBeenCalled();
          expect(mockToggleRightPanel).not.toHaveBeenCalled();

          // Clean up
          unmount();
        }),
        { numRuns: 100 }
      );
    });

    it('should not toggle panels when modifier keys are pressed', () => {
      fc.assert(
        fc.property(
          fc.constantFrom('[', ']'),
          fc.record({
            ctrlKey: fc.boolean(),
            metaKey: fc.boolean(),
            altKey: fc.boolean(),
          }),
          (key, modifiers) => {
            // Skip if no modifiers (that's the normal case)
            if (!modifiers.ctrlKey && !modifiers.metaKey && !modifiers.altKey) {
              return true;
            }

            mockToggleLeftPanel.mockClear();
            mockToggleRightPanel.mockClear();

            const { unmount } = renderHook(() => useAssetDetailKeyboard({ enabled: true }));

            act(() => {
              const event = new KeyboardEvent('keydown', {
                key,
                ctrlKey: modifiers.ctrlKey,
                metaKey: modifiers.metaKey,
                altKey: modifiers.altKey,
              });
              document.dispatchEvent(event);
            });

            // Should not have been called with modifiers
            expect(mockToggleLeftPanel).not.toHaveBeenCalled();
            expect(mockToggleRightPanel).not.toHaveBeenCalled();

            // Clean up
            unmount();
          }
        ),
        { numRuns: 100 }
      );
    });

    it('should call navigation callbacks for arrow keys (j/k belong to the shuttle)', () => {
      fc.assert(
        fc.property(fc.constantFrom('ArrowLeft', 'ArrowRight'), (key) => {
          const onNavigatePrevious = vi.fn();
          const onNavigateNext = vi.fn();

          const { unmount } = renderHook(() =>
            useAssetDetailKeyboard({
              enabled: true,
              onNavigatePrevious,
              onNavigateNext,
            })
          );

          act(() => {
            const event = new KeyboardEvent('keydown', { key });
            document.dispatchEvent(event);
          });

          if (key === 'ArrowLeft') {
            expect(onNavigatePrevious).toHaveBeenCalledTimes(1);
            expect(onNavigateNext).not.toHaveBeenCalled();
          } else {
            expect(onNavigateNext).toHaveBeenCalledTimes(1);
            expect(onNavigatePrevious).not.toHaveBeenCalled();
          }

          // Clean up
          unmount();
        }),
        { numRuns: 100 }
      );
    });

    it('should call transport callbacks for space, k, f, m keys', () => {
      fc.assert(
        fc.property(fc.constantFrom(' ', 'k', 'K', 'f', 'F', 'm', 'M'), (key) => {
          const onToggleTransport = vi.fn();
          const onFullscreenToggle = vi.fn();
          const onMuteToggle = vi.fn();

          const { unmount } = renderHook(() =>
            useAssetDetailKeyboard({
              enabled: true,
              onToggleTransport,
              onFullscreenToggle,
              onMuteToggle,
            })
          );

          act(() => {
            const event = new KeyboardEvent('keydown', { key });
            document.dispatchEvent(event);
          });

          if (key === ' ' || key.toLowerCase() === 'k') {
            expect(onToggleTransport).toHaveBeenCalledTimes(1);
          } else if (key.toLowerCase() === 'f') {
            expect(onFullscreenToggle).toHaveBeenCalledTimes(1);
          } else if (key.toLowerCase() === 'm') {
            expect(onMuteToggle).toHaveBeenCalledTimes(1);
          }

          // Clean up
          unmount();
        }),
        { numRuns: 100 }
      );
    });

    it('should route JKL shuttle and frame-step keys to the shuttle callbacks', () => {
      fc.assert(
        fc.property(fc.constantFrom('j', 'J', 'l', 'L', ',', '.'), (key) => {
          const onShuttle = vi.fn();
          const onStepFrame = vi.fn();

          const { unmount } = renderHook(() =>
            useAssetDetailKeyboard({ enabled: true, onShuttle, onStepFrame })
          );

          act(() => {
            const event = new KeyboardEvent('keydown', { key });
            document.dispatchEvent(event);
          });

          if (key.toLowerCase() === 'j') {
            expect(onShuttle).toHaveBeenCalledWith(-1);
          } else if (key.toLowerCase() === 'l') {
            expect(onShuttle).toHaveBeenCalledWith(1);
          } else if (key === ',') {
            expect(onStepFrame).toHaveBeenCalledWith(-1);
          } else if (key === '.') {
            expect(onStepFrame).toHaveBeenCalledWith(1);
          }

          // Clean up
          unmount();
        }),
        { numRuns: 100 }
      );
    });

    it('should toggle shortcuts overlay with ? key', () => {
      const { result, unmount } = renderHook(() => useAssetDetailKeyboard({ enabled: true }));

      expect(result.current.showShortcutsOverlay).toBe(false);

      act(() => {
        const event = new KeyboardEvent('keydown', { key: '?' });
        document.dispatchEvent(event);
      });

      expect(result.current.showShortcutsOverlay).toBe(true);

      act(() => {
        const event = new KeyboardEvent('keydown', { key: '?' });
        document.dispatchEvent(event);
      });

      expect(result.current.showShortcutsOverlay).toBe(false);

      unmount();
    });

    it('should close shortcuts overlay with Escape key', () => {
      const { result, unmount } = renderHook(() => useAssetDetailKeyboard({ enabled: true }));

      // Open overlay first
      act(() => {
        result.current.toggleShortcutsOverlay();
      });

      expect(result.current.showShortcutsOverlay).toBe(true);

      // Press Escape
      act(() => {
        const event = new KeyboardEvent('keydown', { key: 'Escape' });
        document.dispatchEvent(event);
      });

      expect(result.current.showShortcutsOverlay).toBe(false);

      unmount();
    });

    it('should call onSeek with correct delta for arrow keys with shift', () => {
      fc.assert(
        fc.property(fc.constantFrom('ArrowLeft', 'ArrowRight'), (key) => {
          const onSeek = vi.fn();

          const { unmount } = renderHook(() =>
            useAssetDetailKeyboard({
              enabled: true,
              onSeek,
            })
          );

          act(() => {
            const event = new KeyboardEvent('keydown', { key, shiftKey: true });
            document.dispatchEvent(event);
          });

          expect(onSeek).toHaveBeenCalledTimes(1);
          if (key === 'ArrowLeft') {
            expect(onSeek).toHaveBeenCalledWith(-5);
          } else {
            expect(onSeek).toHaveBeenCalledWith(5);
          }

          // Clean up
          unmount();
        }),
        { numRuns: 100 }
      );
    });

    it('should have all expected shortcuts defined', () => {
      const expectedCategories = ['navigation', 'playback', 'panels', 'general'];

      expectedCategories.forEach((category) => {
        const categoryShortcuts = KEYBOARD_SHORTCUTS.filter((s) => s.category === category);
        expect(categoryShortcuts.length).toBeGreaterThan(0);
      });
    });
  });
});
