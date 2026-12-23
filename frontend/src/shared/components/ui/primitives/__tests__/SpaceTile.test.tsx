import { render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { SpaceTile, type TileAccent } from '../SpaceTile';

const icon = <svg data-testid="icon" />;

describe('SpaceTile', () => {
  it('is one button holding the name and the short line', () => {
    const onPress = vi.fn();
    render(
      <SpaceTile name="Library" tagline="Search" accent="blue" icon={icon} onPress={onPress} />
    );
    const button = screen.getByRole('button', { name: /Library/ });
    expect(button).toHaveAttribute('data-accent', 'blue');
    expect(button).toHaveTextContent('Search');
    button.click();
    expect(onPress).toHaveBeenCalledTimes(1);
  });

  it('draws a 72px square with a top-to-bottom gradient made from the accent token', () => {
    render(<SpaceTile name="A" accent="teal" icon={icon} />);
    const square = screen.getByTestId('icon').parentElement!;
    expect(square.className).toContain('h-[72px]');
    expect(square.className).toContain('w-[72px]');
    expect(square.className).toContain('linear-gradient(to_bottom');
    expect(square.className).toContain('linear-gradient(to_bottom,var(--tile-color),color-mix');
    expect(square.className).toContain('black');
  });

  it('falls back to slate for an accent it does not know', () => {
    render(<SpaceTile name="A" accent={'nope' as TileAccent} icon={icon} />);
    const button = screen.getByRole('button');
    expect(button.style.getPropertyValue('--tile-color')).toBe(
      'var(--tile-nope, var(--tile-slate))'
    );
  });

  it('lifts on hover only when motion is allowed', () => {
    render(<SpaceTile name="A" accent="teal" icon={icon} />);
    const cls = screen.getByRole('button').className;
    expect(cls).toContain('motion-safe:hover:-translate-y-0.5');
    expect(cls).not.toMatch(/(^|\s)hover:-translate/);
  });

  it('lets a long name wrap to two lines and a tagline too', () => {
    render(<SpaceTile name="Rights & Clearances" tagline="t" accent="rose" icon={icon} />);
    expect(screen.getByText('Rights & Clearances')).toHaveClass('line-clamp-2');
  });

  it('draws without a tagline', () => {
    render(<SpaceTile name="Only" accent="green" icon={icon} />);
    expect(screen.getByRole('button')).toHaveTextContent(/^Only$/);
  });
});
