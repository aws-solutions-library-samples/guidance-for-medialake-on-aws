/**
 * useWidgetConfig Hook
 *
 * Provides resolved filter/config values for a specific widget instance.
 * Resolution order (highest priority first):
 * 1. Session-only filters (governance tier — `widgetFilters` in Zustand)
 * 2. Persisted config.filters from the draft (personal dashboard in edit mode)
 * 3. Top-level widget.config keys (persisted on the widget instance)
 * 4. Server definition's filterSchema defaults
 * 5. Server definition's defaultConfig
 *
 * This ensures `maxItems` and filter-field values like `status` / `assetType`
 * are all honored regardless of where they were set.
 */

import { useMemo } from 'react';
import { useWidgetFilters, useDraft } from '../store/dashboardStore';
import { useActiveDashboard, useWidgetDefinitions } from '../api';
import { normalizeFilterSchema } from '../utils/normalizeFilterSchema';
import type { FilterFieldSchema } from '../api/types';

interface WidgetConfig {
  filters: Record<string, unknown>;
  getFilter: <T = unknown>(key: string) => T | undefined;
  filterSchema: Record<string, FilterFieldSchema> | undefined;
}

export function useWidgetConfig(widgetId: string): WidgetConfig {
  const sessionFilters = useWidgetFilters();
  const draft = useDraft();
  const { data: activeDashboard } = useActiveDashboard();
  const { data: definitions } = useWidgetDefinitions();

  return useMemo(() => {
    const widget =
      draft?.widgets.find((w) => w.id === widgetId) ??
      activeDashboard?.widgets.find((w) => w.id === widgetId);

    const widgetType = widget?.type;
    const serverDef = definitions?.find((d) => d.type === widgetType);
    const filterSchema = serverDef?.filterSchema
      ? normalizeFilterSchema(serverDef.filterSchema)
      : undefined;

    // Layer 5: Server definition's defaultConfig (lowest priority)
    const defaultConfig: Record<string, unknown> = serverDef?.defaultConfig ?? {};

    // Layer 4: Filter-schema field defaults
    const schemaDefaults: Record<string, unknown> = {};
    if (filterSchema) {
      for (const [key, field] of Object.entries(filterSchema)) {
        if (field.default !== undefined) {
          schemaDefaults[key] = field.default;
        }
      }
    }

    // Layer 3: Top-level widget.config (includes maxItems, etc.)
    const widgetConfig: Record<string, unknown> = widget?.config ?? {};

    // Layer 2: Persisted config.filters nested override
    const persistedFilters = (widgetConfig.filters as Record<string, unknown>) ?? {};

    // Layer 1: Session-only filters (highest priority)
    const session = sessionFilters[widgetId] ?? {};

    // Merge in precedence order: defaultConfig < schemaDefaults < widgetConfig < persistedFilters < session
    const filters: Record<string, unknown> = {
      ...defaultConfig,
      ...schemaDefaults,
      ...widgetConfig,
      ...persistedFilters,
      ...session,
    };

    const getFilter = <T = unknown>(key: string): T | undefined => {
      return filters[key] as T | undefined;
    };

    return { filters, getFilter, filterSchema };
  }, [widgetId, sessionFilters, draft, activeDashboard, definitions]);
}
