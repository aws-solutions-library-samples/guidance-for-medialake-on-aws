/**
 * Dashboard API Types
 *
 * Type definitions matching the camelCase backend API response shapes.
 */

import type { BaseEntity } from '@/shared/api';

/**
 * Source tier describing where a dashboard configuration originates.
 */
export type DashboardSourceType = 'user' | 'tenant-standard' | 'platform-default';

/**
 * The source object on a dashboard entity, describing the origin of the config.
 */
export interface DashboardSource {
  type: DashboardSourceType;
  id?: string;
  version?: number;
}

/**
 * Enforcement rules governing what users/tenants can do with dashboards.
 */
export interface DashboardEnforcement {
  allowUserCustomization: boolean;
  allowTenantStandard: boolean;
}

/**
 * When the governing tier has published a new version that this dashboard
 * hasn't adopted yet. Present only when there IS an update available.
 */
export interface GoverningUpdate {
  tier: 'tenant-standard' | 'platform-default';
  currentVersion: number;
  copiedVersion: number;
}

/**
 * Layout item representing a widget's position and size in the grid.
 * Compatible with react-grid-layout's LayoutItem type.
 */
export interface ApiLayoutItem {
  i: string;
  x: number;
  y: number;
  w: number;
  h: number;
  minW?: number;
  minH?: number;
  maxW?: number;
  maxH?: number;
  static?: boolean;
}

/**
 * Widget instance in the API payload.
 */
export interface ApiWidgetInstance {
  id: string;
  type: string;
  config?: Record<string, unknown>;
}

/**
 * Dashboard entity as returned by the API.
 */
export interface Dashboard extends BaseEntity {
  dashboardId: string;
  name: string;
  description?: string;
  widgets: ApiWidgetInstance[];
  layouts: {
    lg: ApiLayoutItem[];
    md: ApiLayoutItem[];
    sm: ApiLayoutItem[];
  };
  source: DashboardSource;
  version: number;
  isDefault: boolean;
}

/**
 * Active dashboard response — the resolved dashboard the user sees.
 *
 * Unlike `Dashboard`, `source` here is the resolved tier string returned by
 * `GET /dashboards/active` (not the provenance object on a stored dashboard).
 * The backend only returns `allowUserCustomization` in the enforcement payload
 * for this endpoint; `allowTenantStandard` lives on the platform-default /
 * tenant-standard records and is queried separately when needed.
 */
export interface ActiveDashboard extends Omit<Dashboard, 'source'> {
  source: DashboardSourceType;
  enforcement: Pick<DashboardEnforcement, 'allowUserCustomization'>;
  governingUpdate: GoverningUpdate | null;
}

/**
 * Schema for a single filter field within a widget definition's filterSchema.
 *
 * Note: the backend stores `filter_schema` in snake_case but `json_response`
 * auto-converts to camelCase, so the frontend sees `filterSchema`.
 *
 * The server catalog exposes filterSchema as a full JSON Schema object:
 *   `{ type: "object", properties: { fieldKey: FilterFieldSchema, ... } }`
 * Use `normalizeFilterSchema()` before rendering to extract the flat field map.
 */
/**
 * A single filter field from a widget definition's filterSchema.
 *
 * Filters are multi-select: an enum array. There is no single-select shape —
 * every widget header renders the same control.
 */
export interface FilterFieldSchema {
  type: 'array';
  items?: { type: string; enum?: string[] };
  default?: unknown;
  label?: string;
}

/**
 * Raw filterSchema shape as it arrives from the server. May be either a
 * JSON Schema with `{ type: "object", properties: {...} }` or already
 * a flat `Record<string, FilterFieldSchema>`.
 */
export type RawFilterSchema = Record<string, unknown>;

/**
 * Widget definition from the server catalog.
 */
export interface ServerWidgetDefinition {
  type: string;
  title: string;
  description: string;
  icon: string;
  defaultSize: { w: number; h: number };
  minSize: { w: number; h: number };
  maxSize: { w: number; h: number };
  category?: string;
  filterSchema?: RawFilterSchema;
  configSchema?: Record<string, unknown>;
  dataSourcePermission?: string | null;
  available?: boolean;
  defaultConfig?: Record<string, unknown>;
}

/**
 * Payload for creating a new dashboard.
 */
export interface CreateDashboardInput {
  name: string;
  description?: string;
  widgets?: ApiWidgetInstance[];
  layouts?: Dashboard['layouts'];
  copyFrom?: DashboardSourceType | string;
  setDefault?: boolean;
}

/**
 * Payload for updating an existing dashboard.
 */
export interface UpdateDashboardInput {
  name?: string;
  description?: string;
  widgets?: ApiWidgetInstance[];
  layouts?: Dashboard['layouts'];
  version: number;
}

/**
 * Tenant standard configuration payload.
 *
 * NOTE: the backend request model is strict (extra fields are rejected with
 * 400 VALIDATION_ERROR) and the tenant standard is a per-tenant singleton
 * with no name/description — only send what the API accepts.
 */
export interface TenantStandardInput {
  widgets?: ApiWidgetInstance[];
  layouts?: Dashboard['layouts'];
  enforcement?: Partial<DashboardEnforcement>;
  /** Optimistic concurrency guard — pass the existing record's version when updating. */
  version?: number;
}

/**
 * Tenant standard response.
 */
export interface TenantStandard {
  dashboardId: string;
  name: string;
  description?: string;
  widgets: ApiWidgetInstance[];
  layouts: Dashboard['layouts'];
  version: number;
  enforcement: DashboardEnforcement;
}

/**
 * Filters for the dashboard list endpoint.
 */
export interface DashboardFilters {
  source?: DashboardSourceType;
}
