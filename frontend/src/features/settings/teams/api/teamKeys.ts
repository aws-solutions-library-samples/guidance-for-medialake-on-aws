/**
 * Team Query Keys
 *
 * Query key factory for team-related React Query cache management.
 */

import { createQueryKeys } from '@/shared/api';
import type { TeamFilters } from '../types';

export const teamKeys = createQueryKeys<TeamFilters>('teams');
