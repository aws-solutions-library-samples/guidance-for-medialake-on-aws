import { act, renderHook } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const mockToast = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn(), dismiss: vi.fn() }));
const mockRestore = vi.fn();
let granted = true;

vi.mock('@/shared/components/ui/primitives', () => ({ toast: mockToast }));
vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, vars?: Record<string, unknown>) =>
      vars ? `${key}|${JSON.stringify(vars)}` : key,
  }),
}));
vi.mock('@/authorization', () => ({ usePermission: () => ({ can: () => granted }) }));
vi.mock('../../api/lifecycle', () => ({
  ENTITY_LIFECYCLE_ERRORS: { ENTITY_TYPE_UNAVAILABLE: 'ENTITY_TYPE_UNAVAILABLE' },
  useRestoreEntities: () => ({ mutateAsync: mockRestore }),
}));

import { useTrashedToast } from '../useTrashedToast';

beforeEach(() => {
  vi.clearAllMocks();
  granted = true;
});

describe('useTrashedToast', () => {
  it('names the entity and offers Undo, which restores it', async () => {
    mockRestore.mockResolvedValue([{ entityId: 'e1', ok: true }]);
    const { result } = renderHook(() => useTrashedToast());
    result.current({ id: 'e1', name: 'Ana' });

    const [message, options] = mockToast.success.mock.calls[0];
    expect(message).toBe('DELETE.SUCCESS_NAMED|{"name":"Ana"}');
    expect(options.action.label).toBe('TRASH.UNDO');

    await act(async () => options.action.onClick());
    // The used toast closes, so its Undo cannot be pressed twice.
    expect(mockToast.dismiss).toHaveBeenCalledWith(options.id);
    expect(mockRestore).toHaveBeenCalledWith(['e1']);
    expect(mockToast.success).toHaveBeenLastCalledWith('TRASH.RESTORED_ONE|{"name":"Ana"}');
  });

  it('reports a restore that failed', async () => {
    mockRestore.mockResolvedValue([{ entityId: 'e1', ok: false, code: 'ENTITY_TYPE_UNAVAILABLE' }]);
    const { result } = renderHook(() => useTrashedToast());
    result.current({ id: 'e1', name: 'Ana' });
    await act(async () => mockToast.success.mock.calls[0][1].action.onClick());
    expect(mockToast.error).toHaveBeenCalledWith('TRASH.RESTORE_TYPE_UNAVAILABLE');
  });

  it('offers no Undo to a caller who may not restore', () => {
    granted = false;
    const { result } = renderHook(() => useTrashedToast());
    result.current({ id: 'e1', name: 'Ana' });
    expect(mockToast.success.mock.calls[0][1].action).toBeUndefined();
  });
});
