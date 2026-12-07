/**
 * Variables Panel
 *
 * Pipeline settings panel for defining global pipeline variables with CRUD.
 * Variables defined here can be referenced as `{{vars.variableName}}` in any node.
 */

import { useState, useCallback, useMemo } from 'react';
import { useQueryClient, useQuery, useMutation } from '@tanstack/react-query';
import {
  Surface,
  Button,
  Input,
  Select,
  SelectItem,
  Badge,
  Separator,
} from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import { LearnMoreLink } from '@/features/help';
import { logger } from '@/utils/logger';
import { api } from '@/shared/api';
import type { ApiResponse } from '@/shared/api';
import { pipelineKeys } from '@/features/pipelines/api';
import type { VariableDefinition } from '@/features/pipelines/types';

// Types

type VariableType = VariableDefinition['type'];

const VARIABLE_TYPES: VariableType[] = ['string', 'number', 'boolean'];

const VARIABLE_TYPE_ITEMS = VARIABLE_TYPES.map((vt) => ({ id: vt, name: vt }));

const TYPE_BADGE_VARIANT: Record<VariableType, 'default' | 'primary' | 'success'> = {
  string: 'default',
  number: 'primary',
  boolean: 'success',
};

interface EditingVariable extends VariableDefinition {
  /** Stable React identity while the user edits the mutable name field. */
  _rowKey: string;
  _isNew?: boolean;
}

let variableRowSequence = 0;
function withRowKey(variable: VariableDefinition): EditingVariable {
  variableRowSequence += 1;
  return { ...variable, _rowKey: `variable-row-${variableRowSequence}` };
}

export interface VariablesPanelProps {
  /** Pipeline ID to load/save variables */
  pipelineId: string;
}

// Hooks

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

function useSaveVariables(pipelineId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (variables: VariableDefinition[]) => {
      await api.put(`pipelines/${pipelineId}/variables`, variables);
      return variables;
    },
    onSuccess: (variables) => {
      const key = pipelineKeys.custom(pipelineId, 'variables');
      // Replace the cached list before invalidating. Otherwise clearing the
      // local draft after a successful save briefly reveals the old server
      // rows — and deleting the final variable appears to undo itself until
      // the refetch finishes.
      queryClient.setQueryData(key, variables);
      void queryClient.invalidateQueries({ queryKey: key });
    },
  });
}

// Validation

function validateDefaultValue(
  type: VariableType,
  value: string | number | boolean | undefined
): boolean {
  if (value === undefined || value === '') return true;
  switch (type) {
    case 'number':
      return !isNaN(Number(value));
    case 'boolean':
      return value === true || value === false || value === 'true' || value === 'false';
    case 'string':
      return typeof value === 'string';
    default:
      return true;
  }
}

function coerceDefaultValue(
  type: VariableType,
  raw: string
): string | number | boolean | undefined {
  if (raw === '') return undefined;
  switch (type) {
    case 'number':
      return Number(raw);
    case 'boolean':
      return raw === 'true';
    case 'string':
      return raw;
    default:
      return raw;
  }
}

// Component

export function VariablesPanel({ pipelineId }: VariablesPanelProps) {
  const { t } = useI18n('workflows');
  const { data: variables = [], isLoading } = useVariables(pipelineId);
  const saveVariables = useSaveVariables(pipelineId);
  const [localVariables, setLocalVariables] = useState<EditingVariable[] | null>(null);
  const [editingIndex, setEditingIndex] = useState<number | null>(null);
  const [errors, setErrors] = useState<Record<number, string>>({});

  // `null` means no local edit session; [] is a real, intentionally empty
  // draft. Using `length > 0` as the old sentinel made deleting the final
  // server-backed variable immediately fall back to the server array.
  const serverVariables = useMemo(() => variables.map(withRowKey), [variables]);
  const displayVariables = localVariables ?? serverVariables;

  const handleAdd = useCallback(() => {
    const newVar: EditingVariable = {
      ...withRowKey({ name: '', type: 'string' }),
      _isNew: true,
    };
    const updated = [...displayVariables, newVar];
    setLocalVariables(updated);
    setEditingIndex(updated.length - 1);
  }, [displayVariables]);

  const handleUpdateField = useCallback(
    (index: number, field: keyof EditingVariable, value: unknown) => {
      const updated = [...displayVariables];
      updated[index] = { ...updated[index], [field]: value };
      setLocalVariables(updated);

      // Clear errors for this index on edit
      setErrors((prev) => {
        const next = { ...prev };
        delete next[index];
        return next;
      });
    },
    [displayVariables]
  );

  const handleUpdateValidation = useCallback(
    (index: number, field: string, value: unknown) => {
      const updated = [...displayVariables];
      updated[index] = {
        ...updated[index],
        validations: {
          ...updated[index].validations,
          [field]: value,
        },
      };
      setLocalVariables(updated);
    },
    [displayVariables]
  );

  const handleDelete = useCallback(
    (index: number) => {
      const updated = displayVariables.filter((_, i) => i !== index);
      setLocalVariables(updated);
      setEditingIndex(null);
      // Validation errors are indexed by position; after a structural delete
      // every later index moves, so the previous map would annotate the wrong
      // variables. Save recomputes the complete map.
      setErrors({});
    },
    [displayVariables]
  );

  const handleSave = useCallback(async () => {
    // Validate
    const newErrors: Record<number, string> = {};
    const names = new Set<string>();

    displayVariables.forEach((v, i) => {
      if (!v.name.trim()) {
        newErrors[i] = t('PIPELINES.VARIABLES.NAME');
        return;
      }
      if (names.has(v.name)) {
        newErrors[i] = t('PIPELINES.VARIABLES.DUPLICATE_NAME');
        return;
      }
      names.add(v.name);

      if (!validateDefaultValue(v.type, v.defaultValue)) {
        newErrors[i] = t('PIPELINES.VARIABLES.INVALID_DEFAULT');
      }
    });

    if (Object.keys(newErrors).length > 0) {
      setErrors(newErrors);
      return;
    }

    // Strip internal fields and save
    const clean: VariableDefinition[] = displayVariables.map((v) => {
      const { _isNew, _rowKey, ...rest } = v;
      void _isNew;
      void _rowKey;
      return rest;
    });

    try {
      await saveVariables.mutateAsync(clean);
      setEditingIndex(null);
      setLocalVariables(null);
      logger.info('[VariablesPanel] Variables saved', { count: clean.length });
    } catch (error) {
      logger.error('[VariablesPanel] Failed to save variables', { error });
    }
  }, [displayVariables, saveVariables, t]);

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
        <h3 className="text-sm font-semibold text-text">
          {t('PIPELINES.VARIABLES.TITLE')}
          <LearnMoreLink chapter="05-referencing-data" className="ml-2" />
        </h3>
        <Button variant="primary" size="sm" onPress={handleAdd}>
          {t('PIPELINES.VARIABLES.ADD')}
        </Button>
      </Surface.Header>

      <Surface.Body className="space-y-3 p-0">
        {displayVariables.length === 0 ? (
          <div className="px-4 py-8 text-center text-sm text-text-secondary">
            {t('PIPELINES.VARIABLES.EMPTY')}
          </div>
        ) : (
          displayVariables.map((variable, index) => (
            // `_rowKey` survives name edits and follows the variable when an
            // earlier row is removed. An index key reused the removed row's
            // stateful Input/Select instances for the next variable.
            <div key={variable._rowKey}>
              <div className="space-y-2 px-4 py-3">
                {/* Variable header row */}
                <div className="flex items-center justify-between">
                  <div className="flex items-center gap-2">
                    <Badge variant={TYPE_BADGE_VARIANT[variable.type]}>{variable.type}</Badge>
                    {variable.name ? (
                      <code className="text-sm text-primary">{`{{vars.${variable.name}}}`}</code>
                    ) : (
                      <span className="text-sm italic text-text-secondary">
                        {t('PIPELINES.VARIABLES.NAME')}
                      </span>
                    )}
                  </div>
                  <div className="flex gap-1">
                    <Button
                      variant="ghost"
                      size="sm"
                      onPress={() => setEditingIndex(editingIndex === index ? null : index)}
                      aria-label={t('PIPELINES.VARIABLES.EDIT')}
                    >
                      {editingIndex === index ? '✓' : '✎'}
                    </Button>
                    <Button
                      variant="ghost"
                      size="sm"
                      onPress={() => handleDelete(index)}
                      aria-label={t('PIPELINES.VARIABLES.DELETE')}
                    >
                      {'\u2715'}
                    </Button>
                  </div>
                </div>

                {/* Error display */}
                {errors[index] && <div className="text-xs text-danger">{errors[index]}</div>}

                {/* Editing form */}
                {editingIndex === index && (
                  <div className="space-y-2 rounded-md border border-border p-3">
                    <Input
                      label={t('PIPELINES.VARIABLES.NAME')}
                      value={variable.name}
                      onChange={(value) => handleUpdateField(index, 'name', value)}
                      aria-label={t('PIPELINES.VARIABLES.NAME')}
                    />

                    <Select
                      label={t('PIPELINES.VARIABLES.TYPE')}
                      items={VARIABLE_TYPE_ITEMS}
                      selectedKey={variable.type}
                      onSelectionChange={(key) =>
                        handleUpdateField(index, 'type', key as VariableType)
                      }
                    >
                      {(item) => (
                        <SelectItem id={item.id} textValue={item.name}>
                          {item.name}
                        </SelectItem>
                      )}
                    </Select>

                    <Input
                      label={t('PIPELINES.VARIABLES.DEFAULT_VALUE')}
                      value={String(variable.defaultValue ?? '')}
                      onChange={(value) =>
                        handleUpdateField(
                          index,
                          'defaultValue',
                          coerceDefaultValue(variable.type, value)
                        )
                      }
                      aria-label={t('PIPELINES.VARIABLES.DEFAULT_VALUE')}
                    />

                    {/* Validation constraints */}
                    <Separator />
                    <div className="text-xs font-medium text-text-secondary">
                      {t('PIPELINES.VARIABLES.VALIDATIONS')}
                    </div>

                    {variable.type === 'number' && (
                      <div className="flex gap-2">
                        <Input
                          label={t('PIPELINES.VARIABLES.MIN')}
                          value={String(variable.validations?.min ?? '')}
                          onChange={(value) =>
                            handleUpdateValidation(
                              index,
                              'min',
                              value === '' ? undefined : Number(value)
                            )
                          }
                          aria-label={t('PIPELINES.VARIABLES.MIN')}
                        />
                        <Input
                          label={t('PIPELINES.VARIABLES.MAX')}
                          value={String(variable.validations?.max ?? '')}
                          onChange={(value) =>
                            handleUpdateValidation(
                              index,
                              'max',
                              value === '' ? undefined : Number(value)
                            )
                          }
                          aria-label={t('PIPELINES.VARIABLES.MAX')}
                        />
                      </div>
                    )}

                    {variable.type === 'string' && (
                      <>
                        <Input
                          label={t('PIPELINES.VARIABLES.ENUM')}
                          value={(variable.validations?.enum ?? []).join(', ')}
                          onChange={(value) =>
                            handleUpdateValidation(
                              index,
                              'enum',
                              value
                                ? value
                                    .split(',')
                                    .map((s) => s.trim())
                                    .filter(Boolean)
                                : undefined
                            )
                          }
                          aria-label={t('PIPELINES.VARIABLES.ENUM')}
                        />
                        <Input
                          label={t('PIPELINES.VARIABLES.PATTERN')}
                          value={variable.validations?.pattern ?? ''}
                          onChange={(value) =>
                            handleUpdateValidation(index, 'pattern', value || undefined)
                          }
                          aria-label={t('PIPELINES.VARIABLES.PATTERN')}
                        />
                      </>
                    )}
                  </div>
                )}
              </div>
              {index < displayVariables.length - 1 && <Separator />}
            </div>
          ))
        )}
      </Surface.Body>

      {(displayVariables.length > 0 || localVariables !== null) && (
        <Surface.Footer className="flex justify-end">
          <Button variant="primary" onPress={handleSave} isDisabled={saveVariables.isPending}>
            {saveVariables.isPending ? t('LOADING') : t('CANVAS.SAVE')}
          </Button>
        </Surface.Footer>
      )}
    </Surface>
  );
}
