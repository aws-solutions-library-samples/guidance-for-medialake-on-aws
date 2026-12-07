/**
 * The assistant box's show/hide helper, used by the box, the command palette and the user menu.
 * The point to pin: the "how to bring it back" notice shows the FIRST time only, and that fact
 * is saved together with the preference.
 */
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { act, renderHook } from '@testing-library/react';

vi.mock('@/i18n', () => ({ useI18n: () => ({ t: (key: string) => key }) }));

const info = vi.fn();
const dismiss = vi.fn();
vi.mock('@/shared/toast', () => ({
  toast: { info: (...a: unknown[]) => info(...a), dismiss: (...a: unknown[]) => dismiss(...a) },
}));

let pref = { shown: true, noticeSeen: false };
const setEnabled = vi.fn();
vi.mock('@/features/me/hooks/useAgentDockPreference', () => ({
  useAgentDockPreference: () => ({ enabled: pref.shown, ...pref, setEnabled }),
}));

import { useAgentDockToggle } from '../useAgentDockToggle';

beforeEach(() => {
  pref = { shown: true, noticeSeen: false };
  setEnabled.mockReset();
  info.mockReset();
});

describe('useAgentDockToggle', () => {
  it('the first hide shows the notice and records it in the same save', () => {
    const { result } = renderHook(() => useAgentDockToggle());
    act(() => result.current.hide());
    expect(setEnabled).toHaveBeenCalledWith(false, { markNoticeSeen: true });
    expect(info).toHaveBeenCalledTimes(1);
    const [title, options] = info.mock.calls[0] as [string, Record<string, unknown>];
    expect(title).toBe('DOCK.HIDDEN_TITLE');
    expect(options.description).toBe('DOCK.HIDDEN_BODY');
  });

  it('Undo on the notice shows the box again and closes the notice', () => {
    const { result } = renderHook(() => useAgentDockToggle());
    act(() => result.current.hide());
    const options = info.mock.calls[0][1] as { action: { onClick: () => void } };
    act(() => options.action.onClick());
    expect(setEnabled).toHaveBeenLastCalledWith(true);
    expect(dismiss).toHaveBeenCalledWith((info.mock.calls[0][1] as { id: string }).id);
  });

  it('later hides say nothing', () => {
    pref.noticeSeen = true;
    const { result } = renderHook(() => useAgentDockToggle());
    act(() => result.current.hide());
    expect(setEnabled).toHaveBeenCalledWith(false, { markNoticeSeen: false });
    expect(info).not.toHaveBeenCalled();
  });

  it('toggle follows the current state', () => {
    pref.shown = false;
    const { result, rerender } = renderHook(() => useAgentDockToggle());
    act(() => result.current.toggle());
    expect(setEnabled).toHaveBeenLastCalledWith(true);
    pref = { shown: true, noticeSeen: true };
    rerender();
    act(() => result.current.toggle());
    expect(setEnabled).toHaveBeenLastCalledWith(false, { markNoticeSeen: false });
  });
});
