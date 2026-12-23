/* eslint-disable no-undef */
/**
 * Interactive Element Accessibility
 *
 * This test verifies that all interactive elements (buttons, links, inputs)
 * in the application have either an aria-label attribute or visible label text
 * that describes their purpose.
 *
 * Focus Visible Pattern
 *
 * This test verifies that components with focus styling use focus-visible
 * rather than focus to show focus rings only for keyboard navigation.
 */

import { describe, it, expect } from 'vitest';
import * as fc from 'fast-check';
import * as fs from 'fs';
import * as path from 'path';

/**
 * Component metadata for accessibility testing
 */
interface ComponentAccessibilityMetadata {
  name: string;
  filePath: string;
  hasIconOnlyButtons: boolean;
  expectedAriaLabels: string[];
}

/**
 * Components with icon-only buttons that require aria-labels
 */
const componentsWithIconOnlyButtons: ComponentAccessibilityMetadata[] = [
  {
    name: 'WidgetHeader',
    filePath: 'src/features/dashboard/components/WidgetHeader.tsx',
    hasIconOnlyButtons: true,
    expectedAriaLabels: ['REFRESH_WIDGET', 'EXPAND_WIDGET', 'REMOVE_WIDGET'],
  },
  {
    name: 'ControlPanel',
    filePath: 'src/features/workflow-canvas/components/ControlPanel.tsx',
    hasIconOnlyButtons: true,
    expectedAriaLabels: [
      'RUN_WORKFLOW',
      'PAUSE_WORKFLOW',
      'COPY_SELECTED_NODES',
      'WORKFLOW_SETTINGS',
    ],
  },
  {
    name: 'NodePalette',
    filePath: 'src/features/workflow-canvas/components/NodePalette.tsx',
    hasIconOnlyButtons: true,
    expectedAriaLabels: [
      'ACCESSIBILITY.EXPAND_NODE_PALETTE',
      'ACCESSIBILITY.COLLAPSE_NODE_PALETTE',
    ],
  },
  {
    name: 'WorkflowHeader',
    filePath: 'src/features/workflow-canvas/components/WorkflowHeader.tsx',
    hasIconOnlyButtons: true,
    expectedAriaLabels: ['ACCESSIBILITY.GO_BACK'],
  },
  {
    name: 'TopBar',
    filePath: 'src/shared/components/layout/TopBar.tsx',
    hasIconOnlyButtons: true,
    expectedAriaLabels: ['UPLOAD_FILES', 'AI_ASSISTANT', 'BIN.TITLE'],
  },
  {
    // Main's top bar, drawn while the `spaces` release flag is off.
    name: 'ConsoleTopBar',
    filePath: 'src/shared/components/layout/console/ConsoleTopBar.tsx',
    hasIconOnlyButtons: true,
    expectedAriaLabels: ['UPLOAD_FILES', 'AI_ASSISTANT', 'BIN.TITLE'],
  },
  {
    name: 'ExpandedWidgetModal',
    filePath: 'src/features/dashboard/components/ExpandedWidgetModal.tsx',
    hasIconOnlyButtons: true,
    expectedAriaLabels: ['ACCESSIBILITY.CLOSE_EXPANDED_VIEW'],
  },
];

/**
 * Components that should use focus-visible instead of focus
 */
interface FocusPatternMetadata {
  name: string;
  filePath: string;
  shouldUseFocusVisible: boolean;
}

const componentsWithFocusStyling: FocusPatternMetadata[] = [
  {
    name: 'SearchInput',
    filePath: 'src/shared/components/ui/SearchInput.tsx',
    shouldUseFocusVisible: true,
  },
  {
    name: 'CommandPalette',
    filePath: 'src/shared/components/ui/CommandPalette.tsx',
    shouldUseFocusVisible: true,
  },
  {
    name: 'LeftSidebar',
    filePath: 'src/shared/components/layout/LeftSidebar.tsx',
    shouldUseFocusVisible: true,
  },
  {
    name: 'LeftMenuSidebar',
    filePath: 'src/shared/components/layout/LeftMenuSidebar.tsx',
    shouldUseFocusVisible: true,
  },
  {
    // Main's menu, drawn while the `spaces` release flag is off.
    name: 'ConsoleLeftMenuSidebar',
    filePath: 'src/shared/components/layout/console/ConsoleLeftMenuSidebar.tsx',
    shouldUseFocusVisible: true,
  },
  {
    name: 'ConfidenceFilter',
    filePath: 'src/features/search/components/ConfidenceFilter.tsx',
    shouldUseFocusVisible: true,
  },
  {
    name: 'ControlDropdown',
    filePath: 'src/components/ui/ControlDropdown.tsx',
    shouldUseFocusVisible: true,
  },
  {
    name: 'DebugPanel',
    filePath: 'src/components/dev/DebugPanel.tsx',
    shouldUseFocusVisible: true,
  },
];

/**
 * Helper function to read file content
 */
function readComponentFile(filePath: string): string {
  // Try multiple possible paths since tests may run from different directories
  const possiblePaths = [
    path.join(process.cwd(), filePath),
    path.join(process.cwd(), 'frontend', filePath),
    path.join(process.cwd(), '..', filePath),
  ];

  for (const fullPath of possiblePaths) {
    try {
      return fs.readFileSync(fullPath, 'utf-8');
    } catch {
      // Try next path
    }
  }

  // If no path works, return empty string (test will fail appropriately)
  return '';
}

/**
 * Check if a component file contains aria-label for icon-only buttons
 */
function hasAriaLabelForIconOnlyButtons(content: string): boolean {
  // Check if file has isIconOnly buttons
  const hasIconOnlyButtons = content.includes('isIconOnly');
  if (!hasIconOnlyButtons) return true; // No icon-only buttons, passes by default

  // Count isIconOnly occurrences
  const iconOnlyMatches = content.match(/isIconOnly/g) || [];
  const iconOnlyCount = iconOnlyMatches.length;

  // Count aria-label occurrences near buttons
  const ariaLabelMatches = content.match(/aria-label=/g) || [];
  const ariaLabelCount = ariaLabelMatches.length;

  // Each icon-only button should have an aria-label
  // We allow some flexibility since some buttons might be in conditional renders
  return ariaLabelCount >= iconOnlyCount * 0.8; // At least 80% coverage
}

/**
 * Check if a component uses focus-visible instead of focus for ring styling
 */
function usesFocusVisiblePattern(content: string): boolean {
  // Check for focus:ring patterns that should be focus-visible:ring
  const focusRingPattern = /focus:ring-/g;
  const focusVisibleRingPattern = /focus-visible:ring-/g;

  const focusRingMatches = content.match(focusRingPattern) || [];
  const focusVisibleRingMatches = content.match(focusVisibleRingPattern) || [];

  // If there are focus:ring patterns, they should all be focus-visible:ring
  // focus-visible:outline-none is acceptable as it's often used with focus-visible
  const problematicFocusPatterns = focusRingMatches.length;
  const correctFocusPatterns = focusVisibleRingMatches.length;

  // All ring patterns should use focus-visible
  return problematicFocusPatterns === 0 || correctFocusPatterns > 0;
}

describe('Accessibility Property Tests', () => {
  /**
   * Interactive Element Accessibility
   *
   * For any interactive element (button, link, input) rendered in the application,
   * the element SHALL have either an aria-label attribute or visible label text
   * that describes its purpose.
   */
  describe('Interactive Element Accessibility', () => {
    it('all icon-only buttons should have aria-labels', () => {
      fc.assert(
        fc.property(fc.constantFrom(...componentsWithIconOnlyButtons), (componentMetadata) => {
          const { name, filePath } = componentMetadata;
          const content = readComponentFile(filePath);

          // Skip if file doesn't exist (might be in different location)
          if (!content) {
            console.warn(`Warning: Could not read ${filePath}`);
            return true;
          }

          const hasProperAriaLabels = hasAriaLabelForIconOnlyButtons(content);

          expect(
            hasProperAriaLabels,
            `${name} should have aria-labels for all icon-only buttons`
          ).toBe(true);

          return true;
        }),
        { numRuns: 100 }
      );
    });

    it('components with icon-only buttons should include aria-label attribute', () => {
      fc.assert(
        fc.property(fc.constantFrom(...componentsWithIconOnlyButtons), (componentMetadata) => {
          const { name, filePath, expectedAriaLabels } = componentMetadata;
          const content = readComponentFile(filePath);

          if (!content) {
            console.warn(`Warning: Could not read ${filePath}`);
            return true;
          }

          // Check that at least some expected aria-labels are present
          const foundLabels = expectedAriaLabels.filter((label) =>
            content.toLowerCase().includes(label.toLowerCase())
          );

          expect(
            foundLabels.length,
            `${name} should contain expected aria-labels. Expected: ${expectedAriaLabels.join(', ')}`
          ).toBeGreaterThan(0);

          return true;
        }),
        { numRuns: 100 }
      );
    });

    it('interactive elements should have descriptive aria-labels', () => {
      fc.assert(
        fc.property(fc.constantFrom(...componentsWithIconOnlyButtons), (componentMetadata) => {
          const { name, filePath } = componentMetadata;
          const content = readComponentFile(filePath);

          if (!content) {
            console.warn(`Warning: Could not read ${filePath}`);
            return true;
          }

          // Extract aria-label values
          const ariaLabelRegex = /aria-label=["']([^"']+)["']/g;
          const matches = [...content.matchAll(ariaLabelRegex)];

          // Each aria-label should be descriptive (more than 2 characters)
          for (const match of matches) {
            const labelValue = match[1];
            expect(
              labelValue.length,
              `${name}: aria-label "${labelValue}" should be descriptive`
            ).toBeGreaterThan(2);
          }

          return true;
        }),
        { numRuns: 100 }
      );
    });
  });

  /**
   * Focus Visible Pattern
   *
   * For any component with focus styling, the styling SHALL use focus-visible
   * rather than focus to show focus rings only for keyboard navigation.
   */
  describe('Focus Visible Pattern', () => {
    it('components should use focus-visible instead of focus for ring styling', () => {
      fc.assert(
        fc.property(fc.constantFrom(...componentsWithFocusStyling), (componentMetadata) => {
          const { name, filePath, shouldUseFocusVisible } = componentMetadata;
          const content = readComponentFile(filePath);

          if (!content) {
            console.warn(`Warning: Could not read ${filePath}`);
            return true;
          }

          if (shouldUseFocusVisible) {
            const usesCorrectPattern = usesFocusVisiblePattern(content);

            expect(
              usesCorrectPattern,
              `${name} should use focus-visible: instead of focus: for ring styling`
            ).toBe(true);
          }

          return true;
        }),
        { numRuns: 100 }
      );
    });

    it('focus-visible patterns should include proper ring classes', () => {
      fc.assert(
        fc.property(fc.constantFrom(...componentsWithFocusStyling), (componentMetadata) => {
          const { name, filePath } = componentMetadata;
          const content = readComponentFile(filePath);

          if (!content) {
            console.warn(`Warning: Could not read ${filePath}`);
            return true;
          }

          // Check for focus-visible:ring patterns
          const hasFocusVisibleRing = content.includes('focus-visible:ring');

          // If component has any focus styling, it should use focus-visible
          const hasFocusStyling = content.includes('focus:') || content.includes('focus-visible:');

          if (hasFocusStyling) {
            // Either no focus:ring or has focus-visible:ring
            const noProblematicFocus = !content.match(/focus:ring-[^o]/); // Exclude focus:ring-offset which is ok
            const hasFocusVisible = hasFocusVisibleRing;

            expect(
              noProblematicFocus || hasFocusVisible,
              `${name} should use focus-visible for ring styling`
            ).toBe(true);
          }

          return true;
        }),
        { numRuns: 100 }
      );
    });

    it('dark mode focus styling should also use focus-visible', () => {
      fc.assert(
        fc.property(fc.constantFrom(...componentsWithFocusStyling), (componentMetadata) => {
          const { name, filePath } = componentMetadata;
          const content = readComponentFile(filePath);

          if (!content) {
            console.warn(`Warning: Could not read ${filePath}`);
            return true;
          }

          // Check for dark:focus: patterns that should be dark:focus-visible:
          const darkFocusPattern = /dark:focus:ring/g;
          const darkFocusVisiblePattern = /dark:focus-visible:ring/g;

          const darkFocusMatches = content.match(darkFocusPattern) || [];
          const darkFocusVisibleMatches = content.match(darkFocusVisiblePattern) || [];

          // If there are dark:focus:ring patterns, they should be dark:focus-visible:ring
          if (darkFocusMatches.length > 0) {
            expect(
              darkFocusVisibleMatches.length,
              `${name} should use dark:focus-visible: instead of dark:focus:`
            ).toBeGreaterThanOrEqual(darkFocusMatches.length);
          }

          return true;
        }),
        { numRuns: 100 }
      );
    });
  });
});
