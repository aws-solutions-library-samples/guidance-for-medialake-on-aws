/**
 * The theme runtime bootstrap reads `config/theme-runtime` and tolerates a 403 (a user without
 * the grant keeps the built-in themes). That 403 is expected for this one read, so the request
 * says so and the API client does not log it as an error. Other statuses are still reported.
 */
import { renderHook, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const { get, actions } = vi.hoisted(() => ({
  get: vi.fn(),
  actions: {
    loadFromBackend: vi.fn(async () => undefined),
    setAdminThemes: vi.fn(),
    setOrgThemePolicy: vi.fn(),
    validateActiveTheme: vi.fn(),
  },
}));

vi.mock('@/shared/api', () => ({ api: { get }, isApiClientInitialized: () => true }));
vi.mock('@/stores/themeStore', () => ({ useThemeActions: () => actions }));
vi.mock('../useThemeWebSocket', () => ({ useThemeWebSocket: () => {} }));

import { useThemeRuntime } from '../useThemeRuntime';

beforeEach(() => {
  get.mockReset();
  Object.values(actions).forEach((f) => f.mockClear());
});

describe('useThemeRuntime', () => {
  it('names 403 as expected on the theme-runtime read', async () => {
    get.mockRejectedValue(new Error('403'));
    renderHook(() => useThemeRuntime());
    await waitFor(() => expect(actions.validateActiveTheme).toHaveBeenCalled());
    expect(get).toHaveBeenCalledWith('config/theme-runtime', { expectedStatuses: [403] });
    expect(actions.setAdminThemes).not.toHaveBeenCalled();
  });

  it('lists no other status as expected', async () => {
    get.mockResolvedValue({ data: { policy: null, themes: [] } });
    renderHook(() => useThemeRuntime());
    await waitFor(() => expect(actions.setAdminThemes).toHaveBeenCalledWith([]));
    const options = get.mock.calls[0][1] as { expectedStatuses: number[] };
    expect(options.expectedStatuses).toEqual([403]);
  });
});
