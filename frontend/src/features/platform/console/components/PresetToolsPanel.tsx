/**
 * PresetToolsPanel — one-click read-only diagnostic tools for a service.
 */

import { useCallback, useState } from 'react';
import { Play } from 'lucide-react';
import { useI18n } from '@/i18n';
import { Button, Input, Spinner, Surface } from '@/shared/components/ui/primitives';
import { useRunPresetTool, useServiceTools } from '../api';
import type { PresetTool, ServiceId } from '../types';
import { ResultViewer } from './ResultViewer';

interface PresetToolsPanelProps {
  service: ServiceId;
}

export function PresetToolsPanel({ service }: PresetToolsPanelProps) {
  const { t } = useI18n('settings');
  const { data: tools, isLoading } = useServiceTools(service);
  const runTool = useRunPresetTool(service);

  const [activeToolId, setActiveToolId] = useState<string | null>(null);
  const [paramValues, setParamValues] = useState<Record<string, string>>({});

  const setParam = useCallback((name: string, value: string) => {
    setParamValues((prev) => ({ ...prev, [name]: value }));
  }, []);

  const missingRequired = useCallback(
    (tool: PresetTool) =>
      tool.parameters.some((param) => param.required && !(paramValues[param.name] ?? '').trim()),
    [paramValues]
  );

  const handleRun = useCallback(
    (tool: PresetTool) => {
      setActiveToolId(tool.id);
      const parameters = tool.parameters.length
        ? Object.fromEntries(tool.parameters.map((param) => [param.name, paramValues[param.name]]))
        : undefined;
      runTool.mutate({ toolId: tool.id, parameters });
    },
    [paramValues, runTool]
  );

  if (isLoading) {
    return (
      <div className="flex items-center justify-center py-10">
        <Spinner size="md" label={t('SERVICE_CONSOLE.PRESETS.TITLE')} />
      </div>
    );
  }

  if (!tools || tools.length === 0) {
    return (
      <p className="py-6 text-center text-sm text-text-secondary">
        {t('SERVICE_CONSOLE.PRESETS.NONE')}
      </p>
    );
  }

  return (
    <div className="space-y-4">
      <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
        {tools.map((tool) => {
          const isRunningThis = runTool.isPending && activeToolId === tool.id;
          return (
            <Surface key={tool.id} variant="card">
              <Surface.Body>
                <div className="flex items-start justify-between gap-3">
                  <div className="min-w-0">
                    <h4 className="font-medium text-text">{tool.name}</h4>
                    <p className="mt-0.5 text-xs text-text-secondary">{tool.description}</p>
                  </div>
                  <Button
                    variant="primary"
                    size="sm"
                    onPress={() => handleRun(tool)}
                    isDisabled={isRunningThis || missingRequired(tool)}
                  >
                    <Play className="mr-1 h-3.5 w-3.5" />
                    {isRunningThis
                      ? t('SERVICE_CONSOLE.PRESETS.RUNNING')
                      : t('SERVICE_CONSOLE.PRESETS.RUN')}
                  </Button>
                </div>

                {tool.parameters.length > 0 && (
                  <div className="mt-3 space-y-2">
                    {tool.parameters.map((param) => (
                      <Input
                        key={param.name}
                        label={param.label}
                        size="sm"
                        value={paramValues[param.name] ?? ''}
                        onChange={(value) => setParam(param.name, value)}
                        aria-label={param.label}
                      />
                    ))}
                  </div>
                )}
              </Surface.Body>
            </Surface>
          );
        })}
      </div>

      {activeToolId && (
        <Surface variant="card">
          <Surface.Body>
            <ResultViewer
              result={runTool.data}
              isLoading={runTool.isPending}
              error={runTool.error}
            />
          </Surface.Body>
        </Surface>
      )}
    </div>
  );
}
