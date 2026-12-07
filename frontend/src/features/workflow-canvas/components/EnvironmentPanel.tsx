/**
 * Environment Panel
 *
 * UI for managing environment-specific variable overrides. The Pipeline Variable
 * System has a 4-layer resolution hierarchy:
 *   1. Runtime override
 *   2. Pipeline-level environment override (managed here)
 *   3. Workspace-level environment override
 *   4. Default value
 */

import { useState, useCallback, useMemo } from 'react';
import { useQueryClient, useQuery, useMutation } from '@tanstack/react-query';
import {
  Surface,
  Button,
  Input,
  Badge,
  Separator,
  Tabs,
  TabList,
  Tab,
  TabPanel,
} from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import { logger } from '@/utils/logger';
import { api } from '@/shared/api';
import type { ApiResponse } from '@/shared/api';
import { pipelineKeys } from '@/features/pipelines/api';
import type {
  VariableDefinition,
  PipelineEnvironment,
  EnvironmentOverride,
  ResolutionLayer,
} from '@/features/pipelines/types';

// Types

interface ResolvedVariable {
  name: string;
  type: VariableDefinition['type'];
  value: string | number | boolean | undefined;
  layer: ResolutionLayer;
  overrideValue?: string | number | boolean;
}

export interface EnvironmentPanelProps {
  /** Pipeline ID to load/save environments */
  pipelineId: string;
}

// Layer indicator styling

const LAYER_BADGE_VARIANT: Record<ResolutionLayer, 'default' | 'primary' | 'success' | 'warning'> =
  {
    runtime: 'warning',
    pipeline_env: 'primary',
    workspace_env: 'success',
    default: 'default',
  };

const LAYER_I18N_KEY: Record<ResolutionLayer, string> = {
  runtime: 'PIPELINES.ENVIRONMENTS.RUNTIME_OVERRIDE',
  pipeline_env: 'PIPELINES.ENVIRONMENTS.PIPELINE_OVERRIDE',
  workspace_env: 'PIPELINES.ENVIRONMENTS.WORKSPACE_OVERRIDE',
  default: 'PIPELINES.ENVIRONMENTS.DEFAULT_INDICATOR',
};

// Hooks

function useEnvironments(pipelineId: string) {
  return useQuery({
    queryKey: pipelineKeys.custom(pipelineId, 'environments'),
    queryFn: async () => {
      const response = await api.get<ApiResponse<PipelineEnvironment[]>>(
        `pipelines/${pipelineId}/environments`
      );
      return response.data;
    },
    enabled: !!pipelineId,
  });
}

function useVariables(pipelineId: string) {
  return useQuery({
    queryKey: pipelineKeys.custom(pipelineId, 'variables'),
    queryFn: async () => {
      const response = await api.get<ApiResponse<VariableDefinition[]>>(
        `pipelines/${pipelineId}/variables`
      );
      return response.data;
    },
    enabled: !!pipelineId,
  });
}

function useSaveEnvironment(pipelineId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (env: PipelineEnvironment) => {
      await api.put(`pipelines/${pipelineId}/environments/${env.slug}`, env);
      return env;
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: pipelineKeys.custom(pipelineId, 'environments') });
    },
  });
}

// Component

export function EnvironmentPanel({ pipelineId }: EnvironmentPanelProps) {
  const { t } = useI18n('workflows');
  const { data: environments = [], isLoading: envsLoading } = useEnvironments(pipelineId);
  const { data: variables = [], isLoading: varsLoading } = useVariables(pipelineId);
  const saveEnvironment = useSaveEnvironment(pipelineId);

  const [selectedTab, setSelectedTab] = useState<string>('');
  const [isAddingEnv, setIsAddingEnv] = useState(false);
  const [newEnvName, setNewEnvName] = useState('');
  const [localOverrides, setLocalOverrides] = useState<Record<string, EnvironmentOverride[]>>({});

  // Auto-select first tab when environments load
  const activeTab = selectedTab || (environments.length > 0 ? environments[0].slug : '');

  const selectedEnv = useMemo(
    () => environments.find((e) => e.slug === activeTab),
    [environments, activeTab]
  );

  // Resolve variables for the selected environment
  const resolvedVariables: ResolvedVariable[] = useMemo(() => {
    if (!selectedEnv) return [];

    const envOverrides = localOverrides[selectedEnv.slug] ?? selectedEnv.overrides;

    return variables.map((v) => {
      const override = envOverrides.find((o) => o.variableName === v.name);

      if (override) {
        return {
          name: v.name,
          type: v.type,
          value: override.value,
          layer: 'pipeline_env' as ResolutionLayer,
          overrideValue: override.value,
        };
      }

      return {
        name: v.name,
        type: v.type,
        value: v.defaultValue,
        layer: 'default' as ResolutionLayer,
        overrideValue: undefined,
      };
    });
  }, [selectedEnv, variables, localOverrides]);

  const handleOverrideChange = useCallback(
    (variableName: string, value: string) => {
      if (!selectedEnv) return;
      const slug = selectedEnv.slug;
      const current = localOverrides[slug] ?? [...selectedEnv.overrides];

      const existingIdx = current.findIndex((o) => o.variableName === variableName);
      const variable = variables.find((v) => v.name === variableName);

      if (value === '') {
        // Remove override
        const updated = current.filter((o) => o.variableName !== variableName);
        setLocalOverrides((prev) => ({ ...prev, [slug]: updated }));
        return;
      }

      // Coerce value based on type
      let coerced: string | number | boolean = value;
      if (variable?.type === 'number') coerced = Number(value);
      if (variable?.type === 'boolean') coerced = value === 'true';

      const override: EnvironmentOverride = {
        variableName: variableName,
        value: coerced,
      };

      if (existingIdx >= 0) {
        const updated = [...current];
        updated[existingIdx] = override;
        setLocalOverrides((prev) => ({ ...prev, [slug]: updated }));
      } else {
        setLocalOverrides((prev) => ({
          ...prev,
          [slug]: [...current, override],
        }));
      }
    },
    [selectedEnv, localOverrides, variables]
  );

  const handleSaveEnv = useCallback(async () => {
    if (!selectedEnv) return;

    const updatedEnv: PipelineEnvironment = {
      ...selectedEnv,
      overrides: localOverrides[selectedEnv.slug] ?? selectedEnv.overrides,
    };

    try {
      await saveEnvironment.mutateAsync(updatedEnv);
      // Clear local overrides for this env
      setLocalOverrides((prev) => {
        const next = { ...prev };
        delete next[selectedEnv.slug];
        return next;
      });
      logger.info('[EnvironmentPanel] Environment saved', { slug: selectedEnv.slug });
    } catch (error) {
      logger.error('[EnvironmentPanel] Failed to save environment', { error });
    }
  }, [selectedEnv, localOverrides, saveEnvironment]);

  // The slug is the environment's key in the API path and in every override map.
  // It used to be a second field beside the name — an identifier the person had
  // to invent — so it is now derived: the name slugged, suffixed if another
  // environment of this pipeline already holds it. Shown as a hint, never asked.
  const derivedEnvSlug = useMemo(() => {
    const base =
      newEnvName
        .trim()
        .toLowerCase()
        .replace(/[^a-z0-9]+/g, '-')
        .replace(/^-+|-+$/g, '') || 'environment';
    const taken = new Set(environments.map((env) => env.slug));
    if (!taken.has(base)) return base;
    for (let n = 2; ; n += 1) {
      const candidate = `${base}-${n}`;
      if (!taken.has(candidate)) return candidate;
    }
  }, [newEnvName, environments]);

  const handleAddEnvironment = useCallback(async () => {
    if (!newEnvName.trim()) return;

    const newEnv: PipelineEnvironment = {
      name: newEnvName.trim(),
      slug: derivedEnvSlug,
      overrides: [],
      promotionSources: [],
    };

    try {
      await saveEnvironment.mutateAsync(newEnv);
      setIsAddingEnv(false);
      setNewEnvName('');
      setSelectedTab(newEnv.slug);
      logger.info('[EnvironmentPanel] Environment created', { slug: newEnv.slug });
    } catch (error) {
      logger.error('[EnvironmentPanel] Failed to create environment', { error });
    }
  }, [newEnvName, derivedEnvSlug, saveEnvironment]);

  const isLoading = envsLoading || varsLoading;

  if (isLoading) {
    return (
      <Surface variant="panel">
        <Surface.Body>
          <div className="animate-pulse text-text-secondary">{t('LOADING')}</div>
        </Surface.Body>
      </Surface>
    );
  }

  return (
    <Surface variant="panel">
      <Surface.Header className="flex items-center justify-between">
        <h3 className="text-sm font-semibold text-text">{t('PIPELINES.ENVIRONMENTS.TITLE')}</h3>
        <Button variant="primary" size="sm" onPress={() => setIsAddingEnv(true)}>
          {t('PIPELINES.ENVIRONMENTS.ADD')}
        </Button>
      </Surface.Header>

      <Surface.Body className="p-0">
        {/* Add environment form */}
        {isAddingEnv && (
          <div className="space-y-2 border-b border-border px-4 py-3">
            <Input
              label={t('PIPELINES.ENVIRONMENTS.NAME')}
              value={newEnvName}
              onChange={setNewEnvName}
              aria-label={t('PIPELINES.ENVIRONMENTS.NAME')}
              aria-describedby={newEnvName.trim() ? 'env-slug-preview' : undefined}
            />
            {newEnvName.trim() && (
              <p id="env-slug-preview" className="text-xs text-text-secondary">
                {t('PIPELINES.ENVIRONMENTS.SLUG_WILL_BE', { slug: derivedEnvSlug })}
              </p>
            )}
            <div className="flex gap-2">
              <Button
                variant="primary"
                size="sm"
                onPress={handleAddEnvironment}
                isDisabled={!newEnvName.trim() || saveEnvironment.isPending}
              >
                {t('PIPELINES.ENVIRONMENTS.ADD')}
              </Button>
              <Button
                variant="secondary"
                size="sm"
                onPress={() => {
                  setIsAddingEnv(false);
                  setNewEnvName('');
                }}
              >
                {'✕'}
              </Button>
            </div>
          </div>
        )}

        {environments.length === 0 ? (
          <div className="px-4 py-8 text-center text-sm text-text-secondary">
            {t('PIPELINES.ENVIRONMENTS.NO_ENVIRONMENTS')}
          </div>
        ) : (
          <Tabs selectedKey={activeTab} onSelectionChange={(key) => setSelectedTab(String(key))}>
            <TabList aria-label={t('PIPELINES.ENVIRONMENTS.TITLE')}>
              {environments.map((env) => (
                <Tab key={env.slug} id={env.slug}>
                  {env.name}
                </Tab>
              ))}
            </TabList>

            {environments.map((env) => (
              <TabPanel key={env.slug} id={env.slug}>
                <div className="space-y-3 py-3">
                  {/* Promotion sources */}
                  {env.promotionSources.length > 0 && (
                    <div className="px-4">
                      <span className="text-xs font-medium text-text-secondary">
                        {t('PIPELINES.ENVIRONMENTS.PROMOTION_SOURCES')}
                      </span>
                      <div className="mt-1 flex gap-1">
                        {env.promotionSources.map((source) => (
                          <Badge key={source} variant="default">
                            {source}
                          </Badge>
                        ))}
                      </div>
                    </div>
                  )}

                  <Separator />

                  {/* Variable overrides */}
                  <div className="px-4">
                    <h4 className="mb-2 text-xs font-medium text-text-secondary">
                      {t('PIPELINES.ENVIRONMENTS.OVERRIDES')}
                    </h4>

                    {variables.length === 0 ? (
                      <div className="text-xs text-text-secondary">
                        {t('PIPELINES.VARIABLES.EMPTY')}
                      </div>
                    ) : (
                      <div className="space-y-2">
                        {resolvedVariables.map((rv) => (
                          <div
                            key={rv.name}
                            className="flex items-center gap-3 rounded-lg border border-border p-2"
                          >
                            {/* Variable name and type */}
                            <div className="flex min-w-0 flex-1 flex-col gap-1">
                              <div className="flex items-center gap-2">
                                <code className="text-xs text-primary">{rv.name}</code>
                                <Badge variant="default" className="text-xs">
                                  {rv.type}
                                </Badge>
                              </div>

                              {/* Resolution layer indicator */}
                              <Badge variant={LAYER_BADGE_VARIANT[rv.layer]} className="text-xs">
                                {t(LAYER_I18N_KEY[rv.layer])}
                              </Badge>
                            </div>

                            {/* Override input */}
                            <div className="w-40">
                              <Input
                                label={t('PIPELINES.ENVIRONMENTS.OVERRIDE_VALUE')}
                                value={String(rv.overrideValue ?? '')}
                                onChange={(value) => handleOverrideChange(rv.name, value)}
                                aria-label={`${t('PIPELINES.ENVIRONMENTS.OVERRIDE_VALUE')} - ${rv.name}`}
                              />
                            </div>
                          </div>
                        ))}
                      </div>
                    )}
                  </div>
                </div>
              </TabPanel>
            ))}
          </Tabs>
        )}
      </Surface.Body>

      {selectedEnv && (
        <Surface.Footer className="flex justify-end">
          <Button variant="primary" onPress={handleSaveEnv} isDisabled={saveEnvironment.isPending}>
            {saveEnvironment.isPending ? t('LOADING') : t('CANVAS.SAVE')}
          </Button>
        </Surface.Footer>
      )}
    </Surface>
  );
}
