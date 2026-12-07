/**
 * Dashboard Query Keys
 *
 * Centralized query key factory for all dashboard-related queries.
 */

import { createQueryKeys } from '@/shared/api';
import type { DashboardFilters } from './types';

export const dashboardKeys = createQueryKeys<DashboardFilters>('dashboards');

/**
 * Extended keys for dashboard-specific queries that don't fit the standard
 * list/detail pattern.
 */
export const dashboardQueryKeys = {
  ...dashboardKeys,
  activePrefix: () => [...dashboardKeys.all, 'active'] as const,
  active: (userId: string, tenantId: string) =>
    [...dashboardKeys.all, 'active', { userId: userId.trim(), tenantId: tenantId.trim() }] as const,
  definitions: () => [...dashboardKeys.all, 'definitions'] as const,
  tenantStandard: () => [...dashboardKeys.all, 'tenant-standard'] as const,
};
