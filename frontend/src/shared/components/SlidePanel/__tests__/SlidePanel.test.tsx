/**
 * SlidePanel — Component Tests.
 *
 * Locks the panel's escape from its opener's subtree. The panel is anchored to
 * the viewport (`fixed`, 2rem below `--shell-top`), so being laid out inside a
 * `backdrop-filter` surface — which establishes a containing block for fixed
 * descendants — offset it by the surface's origin and let the surface's
 * `overflow: hidden` clip it. That is exactly how the asset metadata version
 * history came up 81px too low and 71px past the bottom of the viewport, with its
 * oldest versions and their promote/rollback buttons unreachable.
 */
import { describe, it, expect, vi, afterEach } from 'vitest';
import { render, screen, cleanup } from '@testing-library/react';

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, vars?: Record<string, unknown>) =>
      vars ? `${key} ${Object.values(vars).join(' ')}` : key,
  }),
}));
vi.mock('@/hooks/useResizable', () => ({
  useResizable: () => ({ width: 380, isResizing: false, resizeHandleProps: {} }),
}));
vi.mock('@/hooks/useKeyboard', () => ({ useKeyboard: () => {} }));

import { SlidePanel } from '../SlidePanel';

/** A surface styled the way the app's elevated panels are: a fixed-position
 *  containing block (backdrop-filter) that also clips (overflow: hidden). */
function ElevatedSurface({ children }: { children: React.ReactNode }) {
  return (
    <div
      data-testid="elevated-surface"
      style={{ backdropFilter: 'blur(16px)', overflow: 'hidden', position: 'relative' }}
    >
      {children}
    </div>
  );
}

const open = (extra?: Partial<React.ComponentProps<typeof SlidePanel>>) => (
  <ElevatedSurface>
    <SlidePanel isOpen onClose={() => {}} title="History" {...extra}>
      <p>panel body</p>
    </SlidePanel>
  </ElevatedSurface>
);

describe('SlidePanel', () => {
  afterEach(cleanup);

  it('renders nothing when closed', () => {
    render(
      <SlidePanel isOpen={false} onClose={() => {}} title="History">
        <p>panel body</p>
      </SlidePanel>
    );
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  });

  it('escapes the opener subtree so no ancestor can offset or clip it', () => {
    render(open());

    const panel = screen.getByRole('dialog');
    const surface = screen.getByTestId('elevated-surface');

    // The bug: laid out inside the surface, `fixed` resolved against it.
    expect(surface).not.toContainElement(panel);
    expect(panel.parentElement).toBe(document.body);
  });

  it('keeps its viewport-relative geometry', () => {
    render(open());

    const panel = screen.getByRole('dialog');
    expect(panel.className).toContain('fixed');
    // 2rem below the shell bar and the banner; 48px (the bar alone) where nothing publishes it.
    expect(panel.className).toContain('top-[calc(var(--shell-top,48px)+2rem)]');
    // Height measured against the viewport, which only holds once the panel is
    // not inside a containing block.
    expect(panel.className).toContain('h-[calc(100vh-var(--shell-top,48px)-42px)]');
  });

  it('caps a fit-content panel to the viewport instead of spanning it', () => {
    render(open({ fitContent: true }));

    const panel = screen.getByRole('dialog');
    expect(panel.classList.contains('max-h-[calc(100vh-var(--shell-top,48px)-42px)]')).toBe(true);
    // Exact token match: `max-h-…` contains `h-…` as a substring.
    expect(panel.classList.contains('h-[calc(100vh-var(--shell-top,48px)-42px)]')).toBe(false);
  });

  it('still renders its content, header and footer through the portal', () => {
    render(open({ subtitle: 'descriptive', footer: <span>footer bit</span> }));

    expect(screen.getByText('panel body')).toBeInTheDocument();
    expect(screen.getByRole('heading', { name: 'History' })).toBeInTheDocument();
    expect(screen.getByText('descriptive')).toBeInTheDocument();
    expect(screen.getByText('footer bit')).toBeInTheDocument();
  });
});
