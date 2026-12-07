/**
 * Users Service Types
 */

import type { BaseEntity } from '@/shared/api/types';

export interface UserSummary extends BaseEntity {
  userId: string;
  email: string;
  givenName?: string | null;
  familyName?: string | null;
  userStatus: string;
  enabled: boolean;
}

/** A team the user belongs to, in the caller's tenant. */
export interface UserTeam {
  teamId: string;
  teamName: string;
}

export interface UserDetail extends UserSummary {
  lastModified?: string | null;
}

export type { MemberRole } from '@/shared/types/memberRole';
import type { MemberRole } from '@/shared/types/memberRole';

export interface CreateUserInput {
  email: string;
  /** Target tenant. Omitted → the API defaults to the caller's token tenant
   * an explicit different tenant requires platform authority. */
  tenantId?: string;
  givenName?: string;
  familyName?: string;
  /** Baseline access. Defaults to ``viewer`` on the API. */
  role?: MemberRole;
}

/** Simplified tenant info returned by /users/available-tenants */
export interface AvailableTenant {
  tenantId: string;
  name: string;
}

/** A team as listed by the Teams API (GET /teams). */
export interface AvailableTeam {
  teamId: string;
  name: string;
  department: string;
}

export interface UpdateUserInput {
  givenName?: string;
  familyName?: string;
}

export interface BatchUserIdsInput {
  userIds: string[];
}

export interface BatchDeleteInput {
  userIds: string[];
  confirm: boolean;
}

export interface BatchResult {
  total: number;
  /** Matches the API field name. */
  successful: number;
  failed: number;
  results: Array<{
    userId: string;
    status: 'success' | 'error';
    error?: { reason: string };
  }>;
}
