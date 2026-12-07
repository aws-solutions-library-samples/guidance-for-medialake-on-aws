/**
 * Tests for useThemePreview hook.
 */

import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { renderHook, act } from '@testing-library/react';
import { useThemePreview } from '../hooks/useThemePreview';
import { useIsPreviewing, usePreviewTheme, useThemeActions } from '@/stores/themeStore';

vi.mock('@/utils/logger', () => ({
  logger: { error: vi.fn(), warn: vi.fn(), info: vi.fn(), debug: vi.fn() },
}));

describe('useThemePreview', () => {
  beforeEach(() => {
    vi.useFakeTimers();
    const { result } = renderHook(() => useThemeActions());
    act(() => {
      result.current.setPreviewTheme(null);
      result.current.selectBuiltInTheme('aurora');
    });
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  it('preview sets previewTheme after debounce', () => {
    const { result } = renderHook(() => useThemePreview());
    const { result: isPreviewing } = renderHook(() => useIsPreviewing());

    expect(isPreviewing.current).toBe(false);

    act(() => {
      result.current.preview({ tier: 'builtin', themeId: 'neon' }, 'dark', false);
    });

    // Not yet — debounce hasn't fired
    expect(isPreviewing.current).toBe(false);

    // Advance past debounce
    act(() => {
      vi.advanceTimersByTime(60);
    });

    expect(isPreviewing.current).toBe(true);
  });

  it('revert clears previewTheme immediately', () => {
    const { result } = renderHook(() => useThemePreview());
    const { result: isPreviewing } = renderHook(() => useIsPreviewing());

    // Set up a preview
    act(() => {
      result.current.preview({ tier: 'builtin', themeId: 'neon' }, 'dark', false);
      vi.advanceTimersByTime(60);
    });
    expect(isPreviewing.current).toBe(true);

    // Revert
    act(() => {
      result.current.revert();
    });
    expect(isPreviewing.current).toBe(false);
  });

  it('rapid previews only apply the last one', () => {
    const { result } = renderHook(() => useThemePreview());
    const { result: preview } = renderHook(() => usePreviewTheme());

    act(() => {
      result.current.preview({ tier: 'builtin', themeId: 'neon' }, 'dark', false);
      result.current.preview({ tier: 'builtin', themeId: 'frost' }, 'dark', false);
      result.current.preview({ tier: 'builtin', themeId: 'brutalist' }, 'dark', false);
      vi.advanceTimersByTime(60);
    });

    // Only the last preview should be applied
    expect(preview.current?.id).toBe('brutalist');
  });

  it('revert cancels pending debounced preview', () => {
    const { result } = renderHook(() => useThemePreview());
    const { result: isPreviewing } = renderHook(() => useIsPreviewing());

    act(() => {
      result.current.preview({ tier: 'builtin', themeId: 'neon' }, 'dark', false);
    });

    // Revert before debounce fires
    act(() => {
      result.current.revert();
      vi.advanceTimersByTime(60);
    });

    expect(isPreviewing.current).toBe(false);
  });
});
