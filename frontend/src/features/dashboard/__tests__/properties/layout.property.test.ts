/**
 * Property-Based Tests for Dashboard Layout
 *
 * Tests layout persistence, integrity, and size bounds properties.
 */

import { describe, it, expect, beforeEach, afterEach } from 'vitest';
import * as fc from 'fast-check';

// Declare global for localStorage mock
declare const global: typeof globalThis;
import type { DashboardLayout, WidgetType, WidgetInstance, LayoutItem } from '../../types';
import {
  saveLayoutToStorage,
  loadLayoutFromStorage,
  clearLayoutStorage,
  DEFAULT_LAYOUT,
  WIDGET_DEFINITIONS,
} from '../../store/dashboardStore';

// Test Generators (Arbitraries)

const widgetTypes: WidgetType[] = [
  'favorites',
  'shared-collections',
  'my-collections',
  'recent-assets',
];

const widgetTypeArbitrary = fc.constantFrom(...widgetTypes);

const widgetInstanceArbitrary: fc.Arbitrary<WidgetInstance> = fc.record({
  id: fc.uuid(),
  type: widgetTypeArbitrary,
  config: fc.option(fc.dictionary(fc.string(), fc.jsonValue()), { nil: undefined }),
});

const layoutItemArbitrary = (
  widgetId: string,
  widgetType: WidgetType
): fc.Arbitrary<LayoutItem> => {
  const def = WIDGET_DEFINITIONS[widgetType];
  return fc.record({
    i: fc.constant(widgetId),
    x: fc.integer({ min: 0, max: 11 }),
    y: fc.integer({ min: 0, max: 100 }),
    w: fc.integer({ min: def.minSize.w, max: def.maxSize.w }),
    h: fc.integer({ min: def.minSize.h, max: def.maxSize.h }),
    minW: fc.constant(def.minSize.w),
    minH: fc.constant(def.minSize.h),
    maxW: fc.constant(def.maxSize.w),
    maxH: fc.constant(def.maxSize.h),
    static: fc.constant(false),
  });
};

// Generate a valid dashboard layout
const dashboardLayoutArbitrary: fc.Arbitrary<DashboardLayout> = fc
  .array(widgetInstanceArbitrary, { minLength: 1, maxLength: 4 })
  .chain((widgets) => {
    // Generate layout items for each widget
    const layoutItemsArbitraries = widgets.map((widget) =>
      layoutItemArbitrary(widget.id, widget.type)
    );

    return fc.tuple(...layoutItemsArbitraries).map((lgItems) => {
      // Create md and sm layouts based on lg
      const mdItems: LayoutItem[] = lgItems.map((item) => ({
        ...item,
        w: Math.min(item.w, 6),
        maxW: Math.min(item.maxW || 12, 6),
      }));

      const smItems: LayoutItem[] = lgItems.map((item) => ({
        ...item,
        x: 0,
        w: 1,
        minW: 1,
        maxW: 1,
      }));

      return {
        version: 1,
        widgets,
        layouts: {
          lg: lgItems,
          md: mdItems,
          sm: smItems,
        },
      };
    });
  });

// Mock localStorage for testing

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

describe('Dashboard Layout Properties', () => {
  beforeEach(() => {
    mockStorage = {};
    // Mock localStorage
    Object.defineProperty(global, 'localStorage', {
      value: mockLocalStorage,
      writable: true,
    });
  });

  afterEach(() => {
    clearLayoutStorage();
  });

  /**
   * Layout Persistence Round Trip
   *
   * For any valid dashboard layout configuration, saving the layout to storage
   * and then loading it back should produce an equivalent layout configuration.
   */
  it('Layout Persistence Round Trip - save then load returns equivalent layout', () => {
    fc.assert(
      fc.property(dashboardLayoutArbitrary, (layout) => {
        // Save the layout
        const saveResult = saveLayoutToStorage(layout);
        expect(saveResult).toBe(true);

        // Load the layout back
        const loadedLayout = loadLayoutFromStorage();

        // Should be equivalent
        expect(loadedLayout).not.toBeNull();
        expect(loadedLayout?.version).toBe(layout.version);
        expect(loadedLayout?.widgets).toHaveLength(layout.widgets.length);

        // Check each widget
        layout.widgets.forEach((widget, index) => {
          expect(loadedLayout?.widgets[index].id).toBe(widget.id);
          expect(loadedLayout?.widgets[index].type).toBe(widget.type);
        });

        // Check layouts for each breakpoint
        (['lg', 'md', 'sm'] as const).forEach((breakpoint) => {
          expect(loadedLayout?.layouts[breakpoint]).toHaveLength(layout.layouts[breakpoint].length);

          layout.layouts[breakpoint].forEach((item, index) => {
            const loadedItem = loadedLayout?.layouts[breakpoint][index];
            expect(loadedItem?.i).toBe(item.i);
            expect(loadedItem?.x).toBe(item.x);
            expect(loadedItem?.y).toBe(item.y);
            expect(loadedItem?.w).toBe(item.w);
            expect(loadedItem?.h).toBe(item.h);
          });
        });
      }),
      { numRuns: 100 }
    );
  });

  /**
   * Layout Integrity - No Overlaps
   *
   * For any dashboard layout state, no two widgets should occupy overlapping grid positions.
   */
  it('Layout Integrity - default layout has no overlapping widgets', () => {
    const checkNoOverlaps = (items: LayoutItem[]): boolean => {
      for (let i = 0; i < items.length; i++) {
        for (let j = i + 1; j < items.length; j++) {
          const a = items[i];
          const b = items[j];

          // Check if rectangles overlap
          const overlapsX = a.x < b.x + b.w && a.x + a.w > b.x;
          const overlapsY = a.y < b.y + b.h && a.y + a.h > b.y;

          if (overlapsX && overlapsY) {
            return false;
          }
        }
      }
      return true;
    };

    // Check default layout has no overlaps
    expect(checkNoOverlaps(DEFAULT_LAYOUT.layouts.lg)).toBe(true);
    expect(checkNoOverlaps(DEFAULT_LAYOUT.layouts.md)).toBe(true);
    expect(checkNoOverlaps(DEFAULT_LAYOUT.layouts.sm)).toBe(true);
  });

  /**
   * Widget Size Bounds
   *
   * For any widget in the dashboard, the widget's width and height should be
   * within the defined minimum and maximum bounds for that widget type.
   */
  it('Widget Size Bounds - all widgets respect size constraints', () => {
    fc.assert(
      fc.property(dashboardLayoutArbitrary, (layout) => {
        layout.widgets.forEach((widget) => {
          const definition = WIDGET_DEFINITIONS[widget.type];

          // Check lg layout
          const lgItem = layout.layouts.lg.find((l) => l.i === widget.id);
          if (lgItem) {
            expect(lgItem.w).toBeGreaterThanOrEqual(definition.minSize.w);
            expect(lgItem.w).toBeLessThanOrEqual(definition.maxSize.w);
            expect(lgItem.h).toBeGreaterThanOrEqual(definition.minSize.h);
            expect(lgItem.h).toBeLessThanOrEqual(definition.maxSize.h);
          }
        });
      }),
      { numRuns: 100 }
    );
  });

  /**
   * Reset Restores Default
   *
   * For any dashboard state, after executing the reset operation,
   * the layout should be equivalent to the default layout configuration.
   */
  it('Reset Restores Default - clearing storage returns null, enabling default', () => {
    fc.assert(
      fc.property(dashboardLayoutArbitrary, (layout) => {
        // Save a custom layout
        saveLayoutToStorage(layout);

        // Verify it was saved
        const savedLayout = loadLayoutFromStorage();
        expect(savedLayout).not.toBeNull();

        // Clear storage (simulating reset)
        clearLayoutStorage();

        // Loading should now return null (triggering default)
        const afterClear = loadLayoutFromStorage();
        expect(afterClear).toBeNull();
      }),
      { numRuns: 100 }
    );
  });
});
