/**
 * User Query Keys
 *
 * Query key factory for user-related React Query cache management.
 */

import { createQueryKeys } from '@/shared/api';

export interface UserAdminFilters {
  limit?: number;
  nextToken?: string;
}

export const userAdminKeys = createQueryKeys<UserAdminFilters>('users-admin');
