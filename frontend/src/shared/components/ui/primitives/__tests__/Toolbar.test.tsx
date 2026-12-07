/**
 * Toolbar — class composition.
 *
 * One property, and it is the one that was broken: a caller's Tailwind utility must
 * REPLACE the primitive's, not sit beside it. Under bare `clsx` both classes reached
 * the element and Tailwind's own scale ordering picked the winner — `gap-2` — so an
 * override looked applied and did nothing. Two call sites worked around it with an
 * inline `style={{ gap }}`, the only thing that outranks a class.
 *
 * Asserted as an ABSENCE as well as a presence: "the override is in the class list"
 * is satisfied by a list that also still contains the default, which is exactly the
 * state that shipped.
 */

import { describe, it, expect, afterEach } from 'vitest';
import { render, screen, cleanup } from '@testing-library/react';
import { Toolbar } from '../Toolbar';

afterEach(cleanup);

describe('Toolbar', () => {
  it('renders a named toolbar', () => {
    render(<Toolbar aria-label="Filters" data-testid="tb" />);
    expect(screen.getByRole('toolbar', { name: 'Filters' })).toBeInTheDocument();
  });

  it('keeps its default gap when the caller passes none', () => {
    render(<Toolbar aria-label="Filters" data-testid="tb" />);
    expect(screen.getByTestId('tb').className).toContain('gap-2');
  });

  it('lets a caller REPLACE the gap, dropping the default', () => {
    render(<Toolbar aria-label="Filters" className="gap-0" data-testid="tb" />);
    const classes = screen.getByTestId('tb').className;
    expect(classes).toContain('gap-0');
    // The half that was broken: `gap-2` must be GONE, not merely outnumbered.
    expect(classes).not.toContain('gap-2');
  });

  it('replaces a fractional gap too', () => {
    // `gap-1.5` is what `AssetChrome` needs, and it is a different scale token —
    // tailwind-merge has to recognise it as the same property.
    render(<Toolbar aria-label="Filters" className="gap-1.5" data-testid="tb" />);
    const classes = screen.getByTestId('tb').className;
    expect(classes).toContain('gap-1.5');
    expect(classes).not.toContain('gap-2');
  });

  it('leaves non-conflicting caller classes alone', () => {
    render(
      <Toolbar aria-label="Filters" className="scrollbar-thin overflow-x-auto" data-testid="tb" />
    );
    const classes = screen.getByTestId('tb').className;
    expect(classes).toContain('scrollbar-thin');
    expect(classes).toContain('overflow-x-auto');
    // Still flex, still gapped — merging must not eat the base layout.
    expect(classes).toContain('flex');
    expect(classes).toContain('gap-2');
  });
});
