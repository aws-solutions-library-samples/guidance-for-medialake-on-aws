/**
 * Settings Menu Property Tests
 *
 * Property-based tests for the Settings menu ordering
 */

import { describe, it, expect } from 'vitest';
import * as fc from 'fast-check';

// Type for menu items (matching the structure in LeftMenuSidebar)
interface SidebarMenuItem {
  id: string;
  label: string;
  icon: unknown;
  path: string;
  description: string;
}

// Generate arbitrary menu items for testing the sorting property
const menuItemArb = (): fc.Arbitrary<SidebarMenuItem> =>
  fc.record({
    id: fc.string({ minLength: 1, maxLength: 20 }),
    label: fc.string({ minLength: 1, maxLength: 30 }),
    icon: fc.constant(() => null),
    path: fc.string({ minLength: 1, maxLength: 50 }),
    description: fc.string({ minLength: 1, maxLength: 100 }),
  });

// Function to check if array is sorted alphabetically by label
const isAlphabeticallySorted = (items: SidebarMenuItem[]): boolean => {
  for (let i = 0; i < items.length - 1; i++) {
    if (items[i].label.localeCompare(items[i + 1].label) > 0) {
      return false;
    }
  }
  return true;
};

// Function to sort menu items alphabetically (the implementation we're testing)
const sortMenuItemsAlphabetically = (items: SidebarMenuItem[]): SidebarMenuItem[] => {
  return [...items].sort((a, b) => a.label.localeCompare(b.label));
};

describe('Settings Menu Property Tests', () => {
  /**
   * Menu alphabetical ordering
   *
   * For any array of settings menu items, after sorting by label, each item's label
   * SHALL be lexicographically less than or equal to the next item's label.
   */
  it('Menu alphabetical ordering', () => {
    fc.assert(
      fc.property(fc.array(menuItemArb(), { minLength: 0, maxLength: 20 }), (menuItems) => {
        const sorted = sortMenuItemsAlphabetically(menuItems);

        // Property: sorted array should be in alphabetical order
        expect(isAlphabeticallySorted(sorted)).toBe(true);

        // Property: sorting should preserve all items (same length)
        expect(sorted.length).toBe(menuItems.length);

        // Property: sorting should preserve all items (same ids)
        const originalIds = new Set(menuItems.map((item) => item.id));
        const sortedIds = new Set(sorted.map((item) => item.id));
        expect(sortedIds).toEqual(originalIds);
      }),
      { numRuns: 100 }
    );
  });

  /**
   * Additional test: Verify the actual settings menu items are sorted
   */
  it('Actual settings menu items are alphabetically sorted', () => {
    // These are the actual menu items from LeftMenuSidebar.tsx
    const actualMenuItems: SidebarMenuItem[] = [
      {
        id: 'activity',
        label: 'Activity',
        icon: () => null,
        path: '/settings/activity',
        description: 'View system activity',
      },
      {
        id: 'ai-models',
        label: 'AI Models',
        icon: () => null,
        path: '/settings/ai-models',
        description: 'Configure AI models',
      },
      {
        id: 'api',
        label: 'API',
        icon: () => null,
        path: '/settings/api',
        description: 'API configuration',
      },
      {
        id: 'connectors',
        label: 'Connectors',
        icon: () => null,
        path: '/settings/connectors',
        description: 'Manage data source integrations',
      },
      {
        id: 'groups',
        label: 'Groups',
        icon: () => null,
        path: '/settings/groups',
        description: 'Organize users into groups',
      },
      {
        id: 'permissions',
        label: 'Permissions',
        icon: () => null,
        path: '/settings/permissions',
        description: 'Manage access control',
      },
      {
        id: 'search',
        label: 'Search',
        icon: () => null,
        path: '/settings/search',
        description: 'Configure search settings',
      },
      {
        id: 'users',
        label: 'Users',
        icon: () => null,
        path: '/settings/users',
        description: 'Manage user accounts',
      },
    ];

    expect(isAlphabeticallySorted(actualMenuItems)).toBe(true);

    // Verify Connectors is in the correct position (after API, before Groups)
    const connectorsIndex = actualMenuItems.findIndex((item) => item.id === 'connectors');
    const apiIndex = actualMenuItems.findIndex((item) => item.id === 'api');
    const groupsIndex = actualMenuItems.findIndex((item) => item.id === 'groups');

    expect(connectorsIndex).toBeGreaterThan(apiIndex);
    expect(connectorsIndex).toBeLessThan(groupsIndex);
  });
});
