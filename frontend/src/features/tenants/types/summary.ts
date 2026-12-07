/**
 * Tenant Summary Types
 *
 * Types for the tenant summary endpoint used by the Platform Admin Dashboard.
 */

export type TenantSummaryStatus = 'active' | 'inactive' | 'suspended';

export interface TenantSummary {
  tenantId: string;
  name: string;
  status: TenantSummaryStatus;
  userCount: number;
  teamCount: number;
}
