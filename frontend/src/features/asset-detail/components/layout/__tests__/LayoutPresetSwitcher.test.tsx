/**
 * LayoutPresetSwitcher — the keyboard contract of a `radiogroup`.
 *
 * The role is the reason this suite exists. Announcing `radiogroup` promises a
 * composite widget: ONE tab stop, arrows moving within it, selection following
 * focus. A review found the group advertising that contract while behaving like
 * three ordinary buttons, so these tests pin the promise rather than the markup.
 *
 * The tooltip case is here for the same reason — it guards a single interpolated
 * i18n key against someone re-gluing translated fragments in JSX, which reads
 * fine in English and cannot be reordered in any other language.
 */
import { describe, it, expect, vi, afterEach } from 'vitest';
import { render, screen, cleanup } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, vars?: Record<string, unknown>) =>
      vars ? `${key} ${Object.values(vars).join('|')}` : key,
  }),
}));

import { LayoutPresetSwitcher } from '../LayoutPresetSwitcher';

afterEach(() => cleanup());

describe('LayoutPresetSwitcher', () => {
  it('exposes exactly one tab stop, on the checked preset', () => {
    render(<LayoutPresetSwitcher activePreset="metadata" onSelect={vi.fn()} />);

    expect(screen.getByTestId('layout-preset-balanced')).toHaveAttribute('tabindex', '-1');
    expect(screen.getByTestId('layout-preset-metadata')).toHaveAttribute('tabindex', '0');
    expect(screen.getByTestId('layout-preset-theater')).toHaveAttribute('tabindex', '-1');
  });

  it('stays reachable when custom checks nothing', () => {
    // A dragged divider lands on `custom`. With roving tabindex keyed purely off
    // `aria-checked` the group would have NO tab stop and drop out of the tab
    // order entirely — the switcher would become mouse-only after one drag.
    render(<LayoutPresetSwitcher activePreset="custom" onSelect={vi.fn()} />);

    expect(screen.getByTestId('layout-preset-balanced')).toHaveAttribute('tabindex', '0');
    expect(screen.queryAllByRole('radio', { checked: true })).toHaveLength(0);
  });

  it('moves and selects with the arrow keys, wrapping at both ends', async () => {
    const user = userEvent.setup();
    const onSelect = vi.fn();
    render(<LayoutPresetSwitcher activePreset="balanced" onSelect={onSelect} />);

    const balanced = screen.getByTestId('layout-preset-balanced');
    balanced.focus();

    await user.keyboard('{ArrowRight}');
    expect(onSelect).toHaveBeenLastCalledWith('metadata');
    expect(screen.getByTestId('layout-preset-metadata')).toHaveFocus();

    // Selection follows focus, so the preset applies on arrival — but the parent
    // owns `activePreset`, and this render is static. Drive from the real focus.
    await user.keyboard('{ArrowRight}');
    expect(onSelect).toHaveBeenLastCalledWith('theater');

    await user.keyboard('{ArrowRight}');
    expect(onSelect).toHaveBeenLastCalledWith('balanced'); // wraps forward

    await user.keyboard('{ArrowLeft}');
    expect(onSelect).toHaveBeenLastCalledWith('theater'); // wraps backward
  });

  it('honours ArrowUp / ArrowDown as well as the horizontal pair', async () => {
    const user = userEvent.setup();
    const onSelect = vi.fn();
    render(<LayoutPresetSwitcher activePreset="balanced" onSelect={onSelect} />);

    screen.getByTestId('layout-preset-balanced').focus();
    await user.keyboard('{ArrowDown}');
    expect(onSelect).toHaveBeenLastCalledWith('metadata');
    await user.keyboard('{ArrowUp}');
    expect(onSelect).toHaveBeenLastCalledWith('balanced');
  });

  it('jumps to the ends with Home and End', async () => {
    const user = userEvent.setup();
    const onSelect = vi.fn();
    render(<LayoutPresetSwitcher activePreset="metadata" onSelect={onSelect} />);

    screen.getByTestId('layout-preset-metadata').focus();

    await user.keyboard('{End}');
    expect(onSelect).toHaveBeenLastCalledWith('theater');
    expect(screen.getByTestId('layout-preset-theater')).toHaveFocus();

    await user.keyboard('{Home}');
    expect(onSelect).toHaveBeenLastCalledWith('balanced');
    expect(screen.getByTestId('layout-preset-balanced')).toHaveFocus();
  });

  it('leaves other keys to the browser', async () => {
    const user = userEvent.setup();
    const onSelect = vi.fn();
    render(<LayoutPresetSwitcher activePreset="balanced" onSelect={onSelect} />);

    screen.getByTestId('layout-preset-balanced').focus();
    await user.keyboard('{Escape}');
    await user.keyboard('x');
    expect(onSelect).not.toHaveBeenCalled();
  });

  it('builds the tooltip from ONE interpolated key, not glued fragments', () => {
    render(<LayoutPresetSwitcher activePreset="balanced" onSelect={vi.fn()} />);

    // The mock echoes `key value|value|value`, so a single `t()` call with three
    // placeholders is distinguishable from three separate calls concatenated in
    // JSX (which would have produced the resolved strings with a literal em dash).
    expect(screen.getByTestId('layout-preset-metadata')).toHaveAttribute(
      'title',
      'DETAIL.LAYOUT.TOOLTIP DETAIL.LAYOUT.METADATA|DETAIL.LAYOUT.METADATA_HINT|2'
    );
  });

  it('names each control after its preset, without the keyboard hint', () => {
    // The shortcut belongs in `title`, not the accessible name: a screen reader
    // should say "Metadata focus", not read a key legend mid-label.
    render(<LayoutPresetSwitcher activePreset="balanced" onSelect={vi.fn()} />);

    expect(screen.getByRole('radio', { name: 'DETAIL.LAYOUT.METADATA' })).toBeInTheDocument();
  });
});
