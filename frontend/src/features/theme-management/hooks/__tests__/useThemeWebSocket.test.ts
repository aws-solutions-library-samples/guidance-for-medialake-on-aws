/**
 * Tests for useThemeWebSocket hook
 *
 * Validates:
 * - ThemeUpdated event type guard (isThemeUpdatedEvent)
 * - Cache invalidation on ThemeUpdated events
 * - Active theme validation when affected theme matches user's active theme
 * - No-op when hook is disabled
 */

import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { renderHook, act } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import React from 'react';
import { useThemeWebSocket, isThemeUpdatedEvent } from '../useThemeWebSocket';
import type { ThemeUpdatedEvent } from '../useThemeWebSocket';

// Mocks

const mockResolve = vi.fn();
const mockValidateActiveTheme = vi.fn();

vi.mock('@/stores/themeStore', () => ({
  useActiveThemeId: vi.fn(() => 'aurora'),
  useActiveTier: vi.fn(() => 'builtin' as const),
  useThemeActions: vi.fn(() => ({
    _resolve: mockResolve,
    validateActiveTheme: mockValidateActiveTheme,
  })),
}));

vi.mock('@/utils/logger', () => ({
  logger: {
    info: vi.fn(),
    debug: vi.fn(),
    warn: vi.fn(),
    error: vi.fn(),
  },
}));

// Re-import mocked modules so we can change return values per test
import { useActiveThemeId, useActiveTier } from '@/stores/themeStore';

// Helpers

function createQueryClient() {
  return new QueryClient({
    defaultOptions: {
      queries: { retry: false },
      mutations: { retry: false },
    },
  });
}

function createWrapper(queryClient: QueryClient) {
  return function Wrapper({ children }: { children: React.ReactNode }) {
    return React.createElement(QueryClientProvider, { client: queryClient }, children);
  };
}

function dispatchThemeEvent(event: ThemeUpdatedEvent) {
  window.dispatchEvent(new CustomEvent('theme-ws-message', { detail: event }));
}

function makeThemeUpdatedEvent(
  overrides: Partial<ThemeUpdatedEvent['payload']> = {}
): ThemeUpdatedEvent {
  return {
    type: 'ThemeUpdated',
    payload: {
      themeId: 'admin-theme-1',
      action: 'updated',
      tenantId: 'tenant-1',
      ...overrides,
    },
  };
}

// isThemeUpdatedEvent type guard

describe('isThemeUpdatedEvent', () => {
  it('returns true for valid ThemeUpdated events', () => {
    expect(isThemeUpdatedEvent(makeThemeUpdatedEvent())).toBe(true);
  });

  it('returns false for null', () => {
    expect(isThemeUpdatedEvent(null)).toBe(false);
  });

  it('returns false for undefined', () => {
    expect(isThemeUpdatedEvent(undefined)).toBe(false);
  });

  it('returns false for non-object', () => {
    expect(isThemeUpdatedEvent('string')).toBe(false);
    expect(isThemeUpdatedEvent(42)).toBe(false);
  });

  it('returns false for wrong type field', () => {
    expect(isThemeUpdatedEvent({ type: 'notification', payload: {} })).toBe(false);
  });

  it('returns false for missing payload', () => {
    expect(isThemeUpdatedEvent({ type: 'ThemeUpdated' })).toBe(false);
  });

  it('returns false for null payload', () => {
    expect(isThemeUpdatedEvent({ type: 'ThemeUpdated', payload: null })).toBe(false);
  });
});

// useThemeWebSocket hook

describe('useThemeWebSocket', () => {
  let queryClient: QueryClient;

  beforeEach(() => {
    queryClient = createQueryClient();
    mockResolve.mockClear();
    mockValidateActiveTheme.mockClear();
    vi.mocked(useActiveThemeId).mockReturnValue('aurora');
    vi.mocked(useActiveTier).mockReturnValue('builtin');
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it('invalidates admin theme cache on ThemeUpdated event', async () => {
    const invalidateSpy = vi.spyOn(queryClient, 'invalidateQueries');

    renderHook(() => useThemeWebSocket(), {
      wrapper: createWrapper(queryClient),
    });

    await act(async () => {
      dispatchThemeEvent(makeThemeUpdatedEvent());
    });

    expect(invalidateSpy).toHaveBeenCalledWith({
      queryKey: ['admin-themes'],
    });
  });

  it('does not call _resolve when active theme is not affected', async () => {
    vi.mocked(useActiveThemeId).mockReturnValue('aurora');
    vi.mocked(useActiveTier).mockReturnValue('builtin');

    renderHook(() => useThemeWebSocket(), {
      wrapper: createWrapper(queryClient),
    });

    await act(async () => {
      dispatchThemeEvent(makeThemeUpdatedEvent({ themeId: 'admin-theme-1', action: 'deleted' }));
    });

    expect(mockResolve).not.toHaveBeenCalled();
  });

  it('calls validateActiveTheme when active admin theme is deleted', async () => {
    vi.mocked(useActiveThemeId).mockReturnValue('admin-theme-1');
    vi.mocked(useActiveTier).mockReturnValue('admin');

    renderHook(() => useThemeWebSocket(), {
      wrapper: createWrapper(queryClient),
    });

    await act(async () => {
      dispatchThemeEvent(makeThemeUpdatedEvent({ themeId: 'admin-theme-1', action: 'deleted' }));
    });

    expect(mockValidateActiveTheme).toHaveBeenCalled();
  });

  it('calls validateActiveTheme when active admin theme is unpublished', async () => {
    vi.mocked(useActiveThemeId).mockReturnValue('admin-theme-1');
    vi.mocked(useActiveTier).mockReturnValue('admin');

    renderHook(() => useThemeWebSocket(), {
      wrapper: createWrapper(queryClient),
    });

    await act(async () => {
      dispatchThemeEvent(
        makeThemeUpdatedEvent({ themeId: 'admin-theme-1', action: 'unpublished' })
      );
    });

    expect(mockValidateActiveTheme).toHaveBeenCalled();
  });

  it('does not call _resolve when active admin theme is updated (not deleted/unpublished)', async () => {
    vi.mocked(useActiveThemeId).mockReturnValue('admin-theme-1');
    vi.mocked(useActiveTier).mockReturnValue('admin');

    renderHook(() => useThemeWebSocket(), {
      wrapper: createWrapper(queryClient),
    });

    await act(async () => {
      dispatchThemeEvent(makeThemeUpdatedEvent({ themeId: 'admin-theme-1', action: 'updated' }));
    });

    // Updated doesn't trigger _resolve — only deleted/unpublished do
    expect(mockResolve).not.toHaveBeenCalled();
  });

  it('does not listen when disabled', async () => {
    const invalidateSpy = vi.spyOn(queryClient, 'invalidateQueries');

    renderHook(() => useThemeWebSocket({ enabled: false }), {
      wrapper: createWrapper(queryClient),
    });

    await act(async () => {
      dispatchThemeEvent(makeThemeUpdatedEvent());
    });

    expect(invalidateSpy).not.toHaveBeenCalled();
  });

  it('cleans up event listener on unmount', async () => {
    const removeSpy = vi.spyOn(window, 'removeEventListener');

    const { unmount } = renderHook(() => useThemeWebSocket(), {
      wrapper: createWrapper(queryClient),
    });

    unmount();

    expect(removeSpy).toHaveBeenCalledWith('theme-ws-message', expect.any(Function));
  });

  it('ignores non-ThemeUpdated events', async () => {
    const invalidateSpy = vi.spyOn(queryClient, 'invalidateQueries');

    renderHook(() => useThemeWebSocket(), {
      wrapper: createWrapper(queryClient),
    });

    await act(async () => {
      window.dispatchEvent(
        new CustomEvent('theme-ws-message', {
          detail: { type: 'notification', payload: {} },
        })
      );
    });

    expect(invalidateSpy).not.toHaveBeenCalled();
  });
});
