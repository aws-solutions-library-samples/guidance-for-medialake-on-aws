/**
 * Teams Feature Types
 *
 * Core type definitions for the teams management feature.
 */

export interface Team {
  teamId: string;
  tenantId: string;
  name: string;
  description: string;
  department: string;
  visibility: 'public' | 'private';
  assignedPermissionSets: string[];
  memberCount: number;
  status: 'active' | 'deleted';
  createdAt: string;
  createdBy: string;
  updatedAt: string;
  updatedBy: string;
  /**
   * Authoritative count of permission sets assigned to the team, from the
   * permissions-domain reverse lookup (`GET /permissions/teams/{id}/sets`).
   * Folded into the row client-side by TeamsList (NOT part of the API response);
   * absent while the count is still loading, which the grid renders as an em dash
   * rather than falling back to `assignedPermissionSets.length` — that copy lives
   * on the teams table and can disagree with the permissions domain.
   */
  permissionSetCount?: number;
  /**
   * Response-only flag on the CREATE response: true when the team was created
   * but the creator's automatic membership add failed. The UI warns
   * so the admin knows to add the creator manually. Absent on all other reads.
   */
  creatorMembershipFailed?: boolean;
}

export interface TeamMember {
  teamId: string;
  userId: string;
  email: string;
  givenName: string;
  familyName: string;
  addedAt: string;
  addedBy: string;
}

export interface TeamFilters {
  visibility?: 'public' | 'private' | 'all';
  status?: 'active' | 'deleted';
  includeDeleted?: boolean;
}

export interface CreateTeamInput {
  name: string;
  description?: string;
  department?: string;
  visibility?: 'public' | 'private';
  assignedPermissionSets?: string[];
}

export interface UpdateTeamInput {
  name?: string;
  description?: string;
  department?: string;
  visibility?: 'public' | 'private';
  assignedPermissionSets?: string[];
}
