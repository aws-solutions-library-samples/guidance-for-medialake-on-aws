/**
 * Property Test — ViewModeToggle available modes filtering
 *
 * ViewModeToggle available modes filtering
 *
 * For any non-empty subset of ViewMode values passed as `availableModes`,
 * the rendered toggle group contains exactly those modes and no others.
 */

import { describe, it, expect, vi, afterEach } from 'vitest';
import { render, screen, cleanup } from '@testing-library/react';
import * as fc from 'fast-check';
import type { ViewMode } from '@/stores/cardPreferencesStore';

// Mocks

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string) => key,
  }),
}));

vi.mock('@/utils/logger', () => ({
  logger: { debug: vi.fn(), info: vi.fn(), warn: vi.fn(), error: vi.fn() },
}));

let mockViewMode: ViewMode = 'grid';

vi.mock('@/stores/cardPreferencesStore', () => ({
  useViewMode: () => mockViewMode,
  useCardPreferencesActions: () => ({
    setViewMode: (mode: ViewMode) => {
      mockViewMode = mode;
    },
  }),
}));

afterEach(() => {
  cleanup();
  mockViewMode = 'grid';
});

// Generators

const ALL_MODES: ViewMode[] = ['grid', 'grid-compact', 'list', 'table'];

/** Arbitrary non-empty subset of ViewMode values */
const viewModeSubsetArb = fc.subarray(ALL_MODES, { minLength: 1, maxLength: 4 });

// ViewModeToggle available modes filtering

describe('ViewModeToggle available modes filtering', () => {
  it('renders exactly the modes specified in availableModes', async () => {
    const { ViewModeToggle } = await import('../ViewModeToggle');

    fc.assert(
      fc.property(viewModeSubsetArb, (modes) => {
        cleanup();
        render(<ViewModeToggle availableModes={modes} />);

        const toggleGroup = screen.getByTestId('view-mode-toggle');

        // Each specified mode should have a corresponding button
        for (const mode of modes) {
          const btn = screen.getByTestId(`view-mode-${mode}`);
          expect(btn).toBeTruthy();
        }

        // No extra mode buttons should exist
        for (const mode of ALL_MODES) {
          if (!modes.includes(mode)) {
            expect(screen.queryByTestId(`view-mode-${mode}`)).toBeNull();
          }
        }

        // Total button count matches
        const buttons = toggleGroup.querySelectorAll('[data-testid^="view-mode-"]');
        expect(buttons.length).toBe(modes.length);
      }),
      { numRuns: 100 }
    );
  }, 30_000);
});
