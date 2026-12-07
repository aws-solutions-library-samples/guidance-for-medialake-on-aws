/**
 * CommandPalette — the rendered surface.
 *
 * `command-palette-entries.test.ts` covers which rows appear. This covers that the palette is a
 * combobox, that it uses the SHARED keyboard model rather than a second hand-rolled one, and
 * that a dead end offers a way out.
 *
 * The palette differs from the search bar's popup on exactly one axis: `initialActive: 'first'`,
 * because every row here is a destination and there is no raw input to submit. That is the
 * assertion worth pinning, since getting it wrong in either direction is a real usability bug —
 * a preselected search bar hijacks Enter, an unselected palette does nothing on Enter.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { cleanup, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

const i18nStub = {
  t: (key: string, vars?: Record<string, unknown>) =>
    vars ? `${key} ${Object.values(vars).join(' ')}` : key,
  i18n: { language: 'en', dir: () => 'ltr', changeLanguage: vi.fn() },
  currentLanguage: 'en',
  changeLanguage: vi.fn(),
  isRTL: false,
  ready: true,
};
vi.mock('@/i18n', () => ({ useI18n: () => i18nStub }));
vi.mock('@/hooks/useI18n', () => ({ useI18n: () => i18nStub }));

const navigateMock = vi.fn();
vi.mock('@tanstack/react-router', () => ({ useNavigate: () => navigateMock }));

const canMock = vi.fn(() => true);
vi.mock('@/authorization', () => ({ usePermission: () => ({ can: canMock }) }));

const historyMock = vi.fn();
vi.mock('@/features/me/api/searchStateHooks', () => ({
  useSearchHistory: (...args: unknown[]) => historyMock(...args),
}));

vi.mock('framer-motion', () => ({
  AnimatePresence: ({ children }: { children: React.ReactNode }) => <>{children}</>,
  motion: {
    div: ({ children, ...rest }: React.ComponentProps<'div'>) => <div {...rest}>{children}</div>,
  },
}));

vi.mock('@/shared/components/ui/primitives', () => ({ Kbd: () => <span /> }));

const dockToggle = { shown: true, show: vi.fn(), hide: vi.fn(), toggle: vi.fn() };
vi.mock('@/features/chat/dock/useAgentDockToggle', () => ({
  useAgentDockToggle: () => dockToggle,
}));

import { CommandPalette } from '../CommandPalette';

beforeEach(() => {
  navigateMock.mockClear();
  canMock.mockClear();
  canMock.mockReturnValue(true);
  historyMock.mockReturnValue({ data: [] });
  dockToggle.shown = true;
  dockToggle.toggle.mockClear();
});
afterEach(cleanup);

const input = () => screen.getByRole('combobox');
const options = () => screen.queryAllByRole('option');
const selected = () => options().filter((o) => o.getAttribute('aria-selected') === 'true');

describe('the shell', () => {
  it('renders nothing when closed', () => {
    render(<CommandPalette isOpen={false} onClose={vi.fn()} />);
    expect(screen.queryByRole('combobox')).not.toBeInTheDocument();
  });

  it('is a combobox pointing at its own listbox', () => {
    render(<CommandPalette isOpen onClose={vi.fn()} />);
    expect(input().getAttribute('aria-controls')).toBe(screen.getByRole('listbox').id);
  });

  it('does not fetch history while closed', () => {
    render(<CommandPalette isOpen={false} onClose={vi.fn()} />);
    expect(historyMock).toHaveBeenCalledWith(expect.any(Number), { enabled: false });
  });
});

describe('the keyboard model is the shared one', () => {
  it('preselects the FIRST row, unlike the search bar', () => {
    // Every row here is a destination and there is no raw input to submit, so Enter with
    // nothing selected would do nothing at all.
    render(<CommandPalette isOpen onClose={vi.fn()} />);
    expect(selected()).toHaveLength(1);
    expect(input()).toHaveAttribute('aria-activedescendant', 'command-palette-o-0');
  });

  it('navigates with arrows and commits with Enter', async () => {
    render(<CommandPalette isOpen onClose={vi.fn()} />);
    await userEvent.keyboard('{ArrowDown}{Enter}');
    expect(navigateMock).toHaveBeenCalledOnce();
    expect(navigateMock.mock.calls[0][0]).toHaveProperty('to');
  });

  it('tracks the active row through aria-activedescendant', async () => {
    render(<CommandPalette isOpen onClose={vi.fn()} />);
    const first = input().getAttribute('aria-activedescendant');
    await userEvent.keyboard('{ArrowDown}');
    expect(input().getAttribute('aria-activedescendant')).not.toBe(first);
    expect(selected()).toHaveLength(1);
  });

  it('closes on Escape', async () => {
    const onClose = vi.fn();
    render(<CommandPalette isOpen onClose={onClose} />);
    await userEvent.keyboard('{Escape}');
    expect(onClose).toHaveBeenCalled();
  });

  it('never leaves the palette with nothing selected after filtering', async () => {
    render(<CommandPalette isOpen onClose={vi.fn()} />);
    await userEvent.type(input(), 'HOME');
    expect(options().length).toBeGreaterThan(0);
    expect(selected()).toHaveLength(1);
  });
});

describe('content', () => {
  it('groups rows with a labelled heading each', () => {
    historyMock.mockReturnValue({ data: [{ historyId: 'h1', query: 'sunset', filters: {} }] });
    render(<CommandPalette isOpen onClose={vi.fn()} />);
    expect(screen.getByTestId('command-palette-group-recent')).toBeInTheDocument();
    expect(screen.getByTestId('command-palette-group-action')).toBeInTheDocument();
    expect(screen.getByTestId('command-palette-group-navigation')).toBeInTheDocument();
  });

  it('re-runs a recent search through the search route', async () => {
    historyMock.mockReturnValue({ data: [{ historyId: 'h1', query: 'sunset', filters: {} }] });
    render(<CommandPalette isOpen onClose={vi.fn()} />);
    await userEvent.click(screen.getByTestId('command-palette-entry-recent-h1'));
    expect(navigateMock).toHaveBeenCalledWith({ to: '/search', search: { q: 'sunset' } });
  });

  it('shows a recent query verbatim, never through t()', () => {
    // A query that looks like an i18n key would otherwise render as something else.
    historyMock.mockReturnValue({ data: [{ historyId: 'h1', query: 'NAV.HOME', filters: {} }] });
    render(<CommandPalette isOpen onClose={vi.fn()} />);
    expect(screen.getByTestId('command-palette-entry-recent-h1')).toHaveTextContent('NAV.HOME');
  });

  it('hides an entry the user has no permission for', () => {
    canMock.mockImplementation(((_a: string, subject: string) => subject !== 'Setting') as never);
    render(<CommandPalette isOpen onClose={vi.fn()} />);
    expect(screen.queryByTestId('command-palette-entry-nav-settings')).not.toBeInTheDocument();
    expect(screen.getByTestId('command-palette-entry-nav-home')).toBeInTheDocument();
  });

  it('narrows to actions with the > scope', async () => {
    render(<CommandPalette isOpen onClose={vi.fn()} />);
    await userEvent.type(input(), '>');
    expect(screen.getByTestId('command-palette-group-action')).toBeInTheDocument();
    expect(screen.queryByTestId('command-palette-group-navigation')).not.toBeInTheDocument();
  });
});

describe('the dead end has a way out', () => {
  it('offers to search everything when nothing matches', async () => {
    render(<CommandPalette isOpen onClose={vi.fn()} />);
    await userEvent.type(input(), 'zzzzzz');
    expect(screen.getByTestId('command-palette-empty')).toBeInTheDocument();
    await userEvent.click(screen.getByTestId('command-palette-search-everything'));
    expect(navigateMock).toHaveBeenCalledWith({ to: '/search', search: { q: 'zzzzzz' } });
  });
});

describe('the assistant box row', () => {
  const row = (label: string) => options().find((o) => o.textContent?.includes(label));

  it('says what it will do: hide while shown, show while hidden', () => {
    const { unmount } = render(<CommandPalette isOpen onClose={vi.fn()} />);
    expect(row('chat:DOCK.HIDE_ACTION')).toBeTruthy();
    unmount();
    dockToggle.shown = false;
    render(<CommandPalette isOpen onClose={vi.fn()} />);
    expect(row('chat:DOCK.SHOW_ACTION')).toBeTruthy();
    expect(row('chat:DOCK.HIDE_ACTION')).toBeFalsy();
  });

  it('runs the toggle in place instead of navigating, then closes', async () => {
    dockToggle.shown = false;
    const onClose = vi.fn();
    render(<CommandPalette isOpen onClose={onClose} />);
    await userEvent.click(row('chat:DOCK.SHOW_ACTION')!);
    expect(dockToggle.toggle).toHaveBeenCalledTimes(1);
    expect(navigateMock).not.toHaveBeenCalled();
    expect(onClose).toHaveBeenCalled();
  });
});
