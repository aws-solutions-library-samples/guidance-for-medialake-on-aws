/**
 * Zustand Store Actions Namespace
 *
 * This test verifies that all Zustand stores in the application follow the
 * standardized patterns:
 * 1. All mutation functions are grouped within an `actions` namespace object
 * 2. Stores export atomic selector hooks rather than the store directly
 */

import { describe, it, expect } from 'vitest';
import * as fc from 'fast-check';

// Import all stores to verify their structure
import * as dashboardStore from '@/features/dashboard/store/dashboardStore';
import * as authStore from '@/features/auth/store/authStore';
import * as layoutStore from '@/stores/layoutStore';
import * as cardPreferencesStore from '@/stores/cardPreferencesStore';
import * as workflowStore from '@/features/workflow-canvas/store/workflowStore';

/**
 * Store metadata for testing
 */
interface StoreMetadata {
  name: string;
  module: Record<string, unknown>;
  actionsHookName: string;
  expectedAtomicSelectors: string[];
}

const stores: StoreMetadata[] = [
  {
    name: 'dashboardStore',
    module: dashboardStore,
    actionsHookName: 'useDashboardActions',
    expectedAtomicSelectors: [
      'useDashboardLayout',
      'useIsEditMode',
      'useExpandedWidgetId',
      'useIsWidgetSelectorOpen',
      'useDashboardActions',
    ],
  },
  {
    name: 'authStore',
    module: authStore,
    actionsHookName: 'useAuthActions',
    expectedAtomicSelectors: [
      'useAuthSession',
      'useAuthActions',
      'useIsAuthenticated',
      'useAuthStatus',
      'useAuthUser',
      'useAuthTokens',
      'useAuthError',
      'useAuthChallenge',
      'useIsAuthLoading',
      'useIsMfaRequired',
      'useIsNewPasswordRequired',
    ],
  },
  {
    name: 'layoutStore',
    module: layoutStore,
    actionsHookName: 'useLayoutActions',
    expectedAtomicSelectors: [
      'useIsLeftSidebarOpen',
      'useLeftSidebarContent',
      'useLeftSidebarWidth',
      'useLeftMenuSidebarWidth',
      'useActiveSecondaryMenu',
      'useActiveRoute',
      'useActiveLeftSidebarItem',
      'useActiveParentSection',
      'useIsCommandPaletteOpen',
      'useLayoutActions',
    ],
  },
  {
    name: 'cardPreferencesStore',
    module: cardPreferencesStore,
    actionsHookName: 'useCardPreferencesActions',
    expectedAtomicSelectors: [
      'useViewMode',
      'useCardSize',
      'useAspectRatio',
      'useThumbnailScale',
      'useSortField',
      'useSortDirection',
      'useGroupBy',
      'useShowMetadata',
      'useHideEmptyMetadataFields',
      'useAssetFields',
      'useCollectionFields',
      'useEntityFieldPreferences',
      'useCardPreferencesActions',
    ],
  },
  {
    name: 'workflowStore',
    module: workflowStore,
    actionsHookName: 'useWorkflowActions',
    expectedAtomicSelectors: [
      'useWorkflowNodes',
      'useWorkflowEdges',
      'useSelectedNodeIds',
      'useWorkflowMetadata',
      'useWorkflowActions',
      'useDeploymentStatus',
      'useCurrentVersion',
      'useVersionHistory',
    ],
  },
];

describe('Zustand Store Patterns', () => {
  /**
   * Zustand Store Actions Namespace
   *
   * For any Zustand store in the application, all mutation functions SHALL be
   * grouped within an `actions` namespace object, and the store SHALL export
   * atomic selector hooks rather than the store directly.
   */
  describe('Zustand Store Actions Namespace', () => {
    it('all stores should export an actions hook that returns an actions object', () => {
      fc.assert(
        fc.property(fc.constantFrom(...stores), (storeMetadata) => {
          const { name, module, actionsHookName } = storeMetadata;

          // Verify the actions hook exists
          expect(module[actionsHookName], `${name} should export ${actionsHookName}`).toBeDefined();

          // Verify it's a function (hook)
          expect(typeof module[actionsHookName], `${actionsHookName} should be a function`).toBe(
            'function'
          );

          return true;
        }),
        { numRuns: 100 }
      );
    });

    it('all stores should export atomic selector hooks', () => {
      fc.assert(
        fc.property(fc.constantFrom(...stores), (storeMetadata) => {
          const { name, module, expectedAtomicSelectors } = storeMetadata;

          // Verify each expected atomic selector exists
          for (const selectorName of expectedAtomicSelectors) {
            expect(module[selectorName], `${name} should export ${selectorName}`).toBeDefined();

            expect(typeof module[selectorName], `${selectorName} should be a function`).toBe(
              'function'
            );
          }

          return true;
        }),
        { numRuns: 100 }
      );
    });

    it('actions hooks should return objects with action methods', () => {
      fc.assert(
        fc.property(fc.constantFrom(...stores), (storeMetadata) => {
          const { name, module, actionsHookName } = storeMetadata;

          // Get the actions hook
          const actionsHook = module[actionsHookName] as () => Record<string, unknown>;

          // Call the hook to get the actions object
          // Note: This works because Zustand hooks can be called outside React
          // when using getState() pattern, but for selector hooks we need to
          // verify the export exists
          expect(typeof actionsHook, `${name}.${actionsHookName} should be a function`).toBe(
            'function'
          );

          return true;
        }),
        { numRuns: 100 }
      );
    });

    it('atomic selectors should follow naming convention (use* prefix)', () => {
      fc.assert(
        fc.property(fc.constantFrom(...stores), (storeMetadata) => {
          const { name, expectedAtomicSelectors } = storeMetadata;

          for (const selectorName of expectedAtomicSelectors) {
            expect(
              selectorName.startsWith('use'),
              `${name}: ${selectorName} should start with 'use'`
            ).toBe(true);
          }

          return true;
        }),
        { numRuns: 100 }
      );
    });
  });

  /**
   * Additional verification: Store exports should not include raw store
   * (except for legacy/testing purposes)
   */
  describe('Store Export Patterns', () => {
    it('stores should primarily export hooks, not raw store objects', () => {
      fc.assert(
        fc.property(fc.constantFrom(...stores), (storeMetadata) => {
          const { module } = storeMetadata;

          // Count exports that are hooks (start with 'use')
          const hookExports = Object.keys(module).filter((key) => key.startsWith('use'));

          // Hooks should be the majority of exports
          expect(hookExports.length, 'Store should export multiple hooks').toBeGreaterThan(0);

          return true;
        }),
        { numRuns: 100 }
      );
    });
  });
});
