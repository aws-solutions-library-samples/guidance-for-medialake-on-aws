import { describe, expect, it } from 'vitest';
import { isApplePlatform, modShortcutLabel } from '../platform';

describe('isApplePlatform', () => {
  it.each([
    [{ userAgentData: { platform: 'macOS' } }, true],
    [{ platform: 'MacIntel' }, true],
    [{ platform: 'iPhone' }, true],
    [{ userAgent: 'Mozilla/5.0 (iPad; CPU OS 17_0 like Mac OS X)' }, true],
    [{ userAgentData: { platform: 'Windows' }, platform: 'MacIntel' }, false],
    [{ platform: 'Win32' }, false],
    [{ platform: 'Linux x86_64' }, false],
    [{}, false],
    [undefined, false],
  ])('%j → %s', (nav, apple) => {
    expect(isApplePlatform(nav)).toBe(apple);
  });
});

describe('modShortcutLabel', () => {
  it('writes Apple modifiers as glued symbols', () => {
    expect(modShortcutLabel('i', {}, true)).toBe('⌘I');
    expect(modShortcutLabel('n', { shift: true }, true)).toBe('⌘⇧N');
  });

  it('writes Windows and Linux modifiers as words joined by +', () => {
    expect(modShortcutLabel('i', {}, false)).toBe('Ctrl+I');
    expect(modShortcutLabel('n', { shift: true }, false)).toBe('Ctrl+Shift+N');
  });

  it('keeps a named key as written', () => {
    expect(modShortcutLabel('Enter', {}, false)).toBe('Ctrl+Enter');
  });
});
