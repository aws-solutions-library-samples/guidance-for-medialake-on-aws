/**
 * The library pane, rendered: every registered widget is a row under a heading, each with a
 * schematic preview and a one-line description, and the row still adds on press.
 */

import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, vars?: Record<string, unknown>) =>
      vars ? `${key}:${Object.values(vars).join(',')}` : key,
  }),
}));

import { COMPONENT_KEYS } from '@/features/entities/view-renderer';
import { LIBRARY_GROUPS, LIBRARY_ITEMS, libraryItemsIn } from '../../model/libraryItems';
import { libraryDescriptionKey, libraryGroupKey } from '../../model/labelKeys';
import { LibraryPane } from '../LibraryPane';

describe('LibraryPane', () => {
  it('draws one row per registered component, each with a preview and its description', () => {
    render(<LibraryPane onAdd={vi.fn()} canAdd />);
    expect(LIBRARY_ITEMS).toHaveLength(COMPONENT_KEYS.length);
    for (const item of LIBRARY_ITEMS) {
      const row = screen.getByTestId(`library-item-${item.id}`);
      const preview = within(row).getByTestId(`library-preview-${item.id}`);
      // Decorative, keyed by the component it draws, and never announced.
      expect(preview).toHaveAttribute('aria-hidden', 'true');
      expect(preview).toHaveAttribute('data-preview', item.component);
      expect(preview.childElementCount).toBeGreaterThan(0);
      expect(within(row).getByTestId(`library-description-${item.id}`)).toHaveTextContent(
        libraryDescriptionKey(item.component)
      );
    }
  });

  it('groups the rows under headings, in order', () => {
    render(<LibraryPane onAdd={vi.fn()} canAdd />);
    const headings = screen.getAllByRole('heading', { level: 3 }).map((node) => node.textContent);
    expect(headings).toEqual(LIBRARY_GROUPS.map((group) => libraryGroupKey(group)));
    for (const group of LIBRARY_GROUPS) {
      const section = screen.getByTestId(`library-group-${group}`);
      expect(within(section).getAllByRole('listitem')).toHaveLength(libraryItemsIn(group).length);
    }
  });

  it('adds the row on press, the keyboard path as well as the pointer path', async () => {
    const onAdd = vi.fn();
    const user = userEvent.setup();
    render(<LibraryPane onAdd={onAdd} canAdd />);
    await user.click(screen.getByTestId('library-item-facts-strip'));
    expect(onAdd).toHaveBeenLastCalledWith(expect.objectContaining({ component: 'facts-strip' }));
    screen.getByTestId('library-item-segment-bar').focus();
    await user.keyboard('{Enter}');
    expect(onAdd).toHaveBeenLastCalledWith(expect.objectContaining({ component: 'segment-bar' }));
  });

  it('disables every row at the ceiling', () => {
    render(<LibraryPane onAdd={vi.fn()} canAdd={false} />);
    for (const item of LIBRARY_ITEMS) {
      expect(screen.getByTestId(`library-item-${item.id}`)).toBeDisabled();
    }
  });
});
