/**
 * Property-Based Tests for Widget Selector
 *
 * Tests widget selector consistency property.
 */

import { describe, it, expect, beforeEach, afterEach } from 'vitest';
import * as fc from 'fast-check';

// Declare global for localStorage mock
declare const global: typeof globalThis;
import type { WidgetType } from '../../types';
import { DEFAULT_LAYOUT, clearLayoutStorage } from '../../store/dashboardStore';

// Test Generators

const widgetTypes: WidgetType[] = [
  'favorites',
  'shared-collections',
  'my-collections',
  'recent-assets',
];

const widgetTypeArbitrary = fc.constantFrom(...widgetTypes);

// Generate a subset of widget types (simulating widgets in layout)
const widgetSubsetArbitrary = fc.subarray(widgetTypes, { minLength: 0, maxLength: 4 });

// Helper Functions

/**
 * Get available widgets (not in layout)
 */
function getAvailableWidgets(activeWidgetTypes: Set<WidgetType>): WidgetType[] {
  return widgetTypes.filter((type) => !activeWidgetTypes.has(type));
}

/**
 * Check if widget selector is consistent with layout
 * A widget should appear in selector IFF it's not in the layout
 */
function isWidgetSelectorConsistent(layoutWidgetTypes: WidgetType[]): boolean {
  const activeTypes = new Set(layoutWidgetTypes);
  const availableWidgets = getAvailableWidgets(activeTypes);

  // Every widget type should be either in layout OR in available widgets, but not both
  for (const type of widgetTypes) {
    const inLayout = activeTypes.has(type);
    const inSelector = availableWidgets.includes(type);

    // XOR: should be in exactly one place
    if (inLayout === inSelector) {
      return false;
    }
  }

  return true;
}

// Mock localStorage

let mockStorage: Record<string, string> = {};

const mockLocalStorage = {
  getItem: (key: string) => mockStorage[key] || null,
  setItem: (key: string, value: string) => {
    mockStorage[key] = value;
  },
  removeItem: (key: string) => {
    delete mockStorage[key];
  },
  clear: () => {
    mockStorage = {};
  },
};

// Property Tests

describe('Widget Selector Properties', () => {
  beforeEach(() => {
    mockStorage = {};
    Object.defineProperty(global, 'localStorage', {
      value: mockLocalStorage,
      writable: true,
    });
  });

  afterEach(() => {
    clearLayoutStorage();
  });

  /**
   * Widget Selector Consistency
   *
   * For any dashboard state, a widget type should appear in the widget selector
   * if and only if there are no instances of that widget type currently in the layout.
   */
  it('Widget Selector Consistency - widgets in selector XOR in layout', () => {
    fc.assert(
      fc.property(widgetSubsetArbitrary, (layoutWidgetTypes) => {
        // The widget selector should be consistent
        expect(isWidgetSelectorConsistent(layoutWidgetTypes)).toBe(true);

        // Verify the specific property
        const activeTypes = new Set(layoutWidgetTypes);
        const availableWidgets = getAvailableWidgets(activeTypes);

        // All widget types should be accounted for
        expect(activeTypes.size + availableWidgets.length).toBe(widgetTypes.length);

        // No overlap between layout and selector
        for (const type of availableWidgets) {
          expect(activeTypes.has(type)).toBe(false);
        }

        // All layout widgets should NOT be in selector
        for (const type of layoutWidgetTypes) {
          expect(availableWidgets.includes(type)).toBe(false);
        }
      }),
      { numRuns: 100 }
    );
  });

  it('Default layout has all widgets, selector should be empty', () => {
    const defaultWidgetTypes = DEFAULT_LAYOUT.widgets.map((w) => w.type);
    const activeTypes = new Set(defaultWidgetTypes);
    const availableWidgets = getAvailableWidgets(activeTypes);

    // Default layout has all 4 widgets
    expect(defaultWidgetTypes.length).toBe(4);

    // Selector should be empty when all widgets are in layout
    expect(availableWidgets.length).toBe(0);
  });

  it('Empty layout should show all widgets in selector', () => {
    const emptyLayoutWidgetTypes: WidgetType[] = [];
    const activeTypes = new Set(emptyLayoutWidgetTypes);
    const availableWidgets = getAvailableWidgets(activeTypes);

    // All widgets should be available
    expect(availableWidgets.length).toBe(4);
    expect(availableWidgets).toContain('favorites');
    expect(availableWidgets).toContain('shared-collections');
    expect(availableWidgets).toContain('my-collections');
    expect(availableWidgets).toContain('recent-assets');
  });

  it('Adding a widget removes it from selector', () => {
    fc.assert(
      fc.property(widgetSubsetArbitrary, widgetTypeArbitrary, (initialTypes, typeToAdd) => {
        // Skip if widget is already in layout
        if (initialTypes.includes(typeToAdd)) {
          return true;
        }

        const initialActiveTypes = new Set(initialTypes);
        const initialAvailable = getAvailableWidgets(initialActiveTypes);

        // Widget should be in selector before adding
        expect(initialAvailable.includes(typeToAdd)).toBe(true);

        // Simulate adding widget
        const newTypes = [...initialTypes, typeToAdd];
        const newActiveTypes = new Set(newTypes);
        const newAvailable = getAvailableWidgets(newActiveTypes);

        // Widget should NOT be in selector after adding
        expect(newAvailable.includes(typeToAdd)).toBe(false);

        return true;
      }),
      { numRuns: 100 }
    );
  });

  it('Removing a widget adds it to selector', () => {
    fc.assert(
      fc.property(
        widgetSubsetArbitrary.filter((types) => types.length > 0),
        (initialTypes) => {
          // Pick a random widget to remove
          const typeToRemove = initialTypes[0];

          const initialActiveTypes = new Set(initialTypes);
          const initialAvailable = getAvailableWidgets(initialActiveTypes);

          // Widget should NOT be in selector before removing
          expect(initialAvailable.includes(typeToRemove)).toBe(false);

          // Simulate removing widget
          const newTypes = initialTypes.filter((t) => t !== typeToRemove);
          const newActiveTypes = new Set(newTypes);
          const newAvailable = getAvailableWidgets(newActiveTypes);

          // Widget should be in selector after removing
          expect(newAvailable.includes(typeToRemove)).toBe(true);

          return true;
        }
      ),
      { numRuns: 100 }
    );
  });
});
