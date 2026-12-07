import { render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

let mode: 'dark' | 'light' = 'dark';
vi.mock('@/stores/themeStore', () => ({
  useColorMode: () => mode,
  useThemeActions: () => ({ toggleColorMode: vi.fn() }),
}));
vi.mock('@/i18n', () => ({ useI18n: () => ({ t: (key: string) => `t:${key}` }) }));

import { ThemeToggle } from '../ThemeToggle';

describe('ThemeToggle', () => {
  it('labels the button through i18n, so French readers get French', () => {
    render(<ThemeToggle showTooltip />);
    expect(screen.getByRole('button')).toHaveAttribute(
      'aria-label',
      't:NAVIGATION.SWITCH_TO_LIGHT_MODE'
    );
  });

  it('names the other mode in light mode', () => {
    mode = 'light';
    render(<ThemeToggle />);
    expect(screen.getByRole('button')).toHaveAttribute(
      'aria-label',
      't:NAVIGATION.SWITCH_TO_DARK_MODE'
    );
  });
});
