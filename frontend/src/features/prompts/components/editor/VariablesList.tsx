/**
 * The Variables list: name, type, purpose, count and description — the
 * only detail an author adds. The purpose picker speaks plain language ("the image
 * to edit", "a reference the model should keep looking like") because a purpose is
 * what tells a generation model which field the media belongs to.
 */

import { useI18n } from '@/i18n';
import { Trash2, Plus } from 'lucide-react';
import {
  Button,
  Checkbox,
  Input,
  Select,
  SelectItem,
  TextArea,
} from '@/shared/components/ui/primitives';
import {
  LIBRARY_VARIABLE_TYPES,
  MEDIA_VARIABLE_TYPES,
  type MediaPurpose,
  type PromptVariable,
  type VariableType,
} from '../../types';

const VARIABLE_TYPES: VariableType[] = [
  'text',
  'number',
  'boolean',
  'list',
  'json',
  'image',
  'video',
  'audio',
  'file',
  'voice',
  'character',
  'style',
];

/** The purposes a media type can carry; a library type has its own purpose. */
const PURPOSES_BY_TYPE: Partial<Record<VariableType, MediaPurpose[]>> = {
  image: [
    'context',
    'source',
    'reference',
    'subject',
    'style',
    'mask',
    'control',
    'first_frame',
    'last_frame',
  ],
  video: ['context', 'source', 'reference', 'control'],
  audio: ['context', 'source', 'voice', 'driving_audio'],
  file: ['context', 'source'],
};

export interface VariablesListProps {
  variables: PromptVariable[];
  onChange: (next: PromptVariable[]) => void;
  /** Names the body references, so an undeclared one can be flagged. */
  referenced: string[];
  readOnly?: boolean;
  /** Library types are offered only when the tenant's flag is on. */
  enabledLibraryTypes: VariableType[];
}

export function newVariable(name: string, type: VariableType): PromptVariable {
  const media = MEDIA_VARIABLE_TYPES.includes(type);
  return {
    name,
    type,
    required: true,
    description: '',
    ...(media ? { purpose: 'context', count: { min: 1, max: 1 } } : {}),
  };
}

export function VariablesList({
  variables,
  onChange,
  referenced,
  readOnly,
  enabledLibraryTypes,
}: VariablesListProps) {
  const { t } = useI18n(['prompts', 'common']);

  const update = (index: number, patch: Partial<PromptVariable>) => {
    const next = variables.slice();
    const current = { ...next[index], ...patch };
    // A type change resets what only media or library types carry.
    if (patch.type && patch.type !== variables[index].type) {
      const media = MEDIA_VARIABLE_TYPES.includes(patch.type);
      current.purpose = media ? 'context' : null;
      current.count = media ? { min: 1, max: 1 } : null;
      current.controlType = null;
      current.strength = null;
      current.accepts = null;
    }
    if (patch.purpose && patch.purpose !== 'control') current.controlType = null;
    next[index] = current;
    onChange(next);
  };

  const remove = (index: number) => onChange(variables.filter((_, i) => i !== index));
  const add = () => {
    const taken = new Set(variables.map((v) => v.name));
    let name = 'variable';
    let n = 2;
    while (taken.has(name)) name = `variable_${n++}`;
    onChange([...variables, newVariable(name, 'text')]);
  };

  const types = VARIABLE_TYPES.filter(
    (type) => !LIBRARY_VARIABLE_TYPES.includes(type) || enabledLibraryTypes.includes(type)
  );
  const referencedSet = new Set(referenced);

  return (
    <div className="flex flex-col gap-3" data-testid="prompt-variables">
      {variables.length === 0 && (
        <p className="text-sm text-text-secondary">{t('VARIABLES.EMPTY')}</p>
      )}
      {variables.map((variable, index) => {
        const isMedia = MEDIA_VARIABLE_TYPES.includes(variable.type);
        const isLibrary = LIBRARY_VARIABLE_TYPES.includes(variable.type);
        const purposes = PURPOSES_BY_TYPE[variable.type] ?? [];
        const unused = !referencedSet.has(variable.name) && variable.type !== 'json';
        return (
          <div
            key={index}
            className="rounded-lg border border-border bg-surface p-3"
            data-testid={`prompt-variable-${variable.name}`}
          >
            <div className="grid grid-cols-1 gap-3 md:grid-cols-[1fr_10rem_auto]">
              <Input
                aria-label={t('VARIABLES.NAME')}
                label={t('VARIABLES.NAME')}
                value={variable.name}
                isDisabled={readOnly}
                onChange={(name) => update(index, { name: name.replace(/[^\w]/g, '_') })}
                size="sm"
              />
              <Select
                aria-label={t('VARIABLES.TYPE')}
                label={t('VARIABLES.TYPE')}
                items={types.map((type) => ({ id: type }))}
                selectedKey={variable.type}
                isDisabled={readOnly}
                onSelectionChange={(key) => key && update(index, { type: key as VariableType })}
              >
                {(item) => (
                  <SelectItem id={item.id}>
                    {t(`VARIABLE_TYPE.${item.id.toUpperCase()}`)}
                  </SelectItem>
                )}
              </Select>
              {!readOnly && (
                <Button
                  variant="ghost"
                  size="sm"
                  aria-label={t('common:DELETE')}
                  className="self-end"
                  onPress={() => remove(index)}
                >
                  <Trash2 className="h-4 w-4" aria-hidden="true" />
                </Button>
              )}
            </div>
            {(isMedia || isLibrary) && (
              <div className="mt-3 grid grid-cols-1 gap-3 md:grid-cols-3">
                {isMedia && (
                  <Select
                    aria-label={t('VARIABLES.PURPOSE')}
                    label={t('VARIABLES.PURPOSE')}
                    items={purposes.map((purpose) => ({ id: purpose }))}
                    selectedKey={variable.purpose ?? 'context'}
                    isDisabled={readOnly}
                    onSelectionChange={(key) =>
                      key && update(index, { purpose: key as MediaPurpose })
                    }
                  >
                    {(item) => (
                      <SelectItem id={item.id}>{t(`PURPOSE.${item.id.toUpperCase()}`)}</SelectItem>
                    )}
                  </Select>
                )}
                {isMedia && (
                  <div className="grid grid-cols-2 gap-2">
                    <Input
                      label={t('VARIABLES.COUNT_MIN')}
                      type="number"
                      size="sm"
                      isDisabled={readOnly}
                      value={String(variable.count?.min ?? 1)}
                      onChange={(v) =>
                        update(index, {
                          count: { min: Number(v) || 0, max: variable.count?.max ?? 1 },
                        })
                      }
                    />
                    <Input
                      label={t('VARIABLES.COUNT_MAX')}
                      type="number"
                      size="sm"
                      isDisabled={readOnly}
                      value={String(variable.count?.max ?? 1)}
                      onChange={(v) =>
                        update(index, {
                          count: {
                            min: variable.count?.min ?? 1,
                            max: Math.max(1, Number(v) || 1),
                          },
                        })
                      }
                    />
                  </div>
                )}
                {variable.purpose === 'control' && (
                  <Select
                    label={t('VARIABLES.CONTROL_TYPE')}
                    items={['depth', 'edges', 'pose', 'segmentation', 'other'].map((id) => ({
                      id,
                    }))}
                    selectedKey={variable.controlType ?? 'other'}
                    isDisabled={readOnly}
                    onSelectionChange={(key) =>
                      key && update(index, { controlType: key as PromptVariable['controlType'] })
                    }
                  >
                    {(item) => <SelectItem id={item.id}>{item.id}</SelectItem>}
                  </Select>
                )}
                {(variable.purpose === 'style' || variable.type === 'style') && (
                  <Input
                    label={t('VARIABLES.STRENGTH')}
                    type="number"
                    size="sm"
                    isDisabled={readOnly}
                    value={
                      variable.strength === null || variable.strength === undefined
                        ? ''
                        : String(variable.strength)
                    }
                    onChange={(v) =>
                      update(index, {
                        strength: v === '' ? null : Math.min(1, Math.max(0, Number(v))),
                      })
                    }
                  />
                )}
                {isMedia && (
                  <Select
                    label={t('VARIABLES.ACCEPTS')}
                    items={[{ id: 'default' }, { id: 'proxy' }, { id: 'original' }]}
                    selectedKey={variable.accepts ?? 'default'}
                    isDisabled={readOnly}
                    onSelectionChange={(key) =>
                      update(index, {
                        accepts:
                          key === 'default' || !key ? null : (key as PromptVariable['accepts']),
                      })
                    }
                  >
                    {(item) => (
                      <SelectItem id={item.id}>{t(`ACCEPTS.${item.id.toUpperCase()}`)}</SelectItem>
                    )}
                  </Select>
                )}
              </div>
            )}
            <div className="mt-3 flex flex-col gap-2">
              <TextArea
                label={t('VARIABLES.DESCRIPTION')}
                rows={1}
                size="sm"
                isDisabled={readOnly}
                value={variable.description}
                onChange={(description) => update(index, { description })}
              />
              <div className="flex flex-wrap items-center gap-4 text-sm">
                <Checkbox
                  isSelected={variable.required}
                  isDisabled={readOnly}
                  onChange={(required) => update(index, { required })}
                >
                  {t('VARIABLES.REQUIRED')}
                </Checkbox>
                {unused && (
                  <span className="text-status-warning-text">{t('VARIABLES.UNUSED')}</span>
                )}
              </div>
            </div>
          </div>
        );
      })}
      {!readOnly && (
        <Button variant="secondary" size="sm" onPress={add} data-testid="prompt-add-variable">
          <Plus className="h-4 w-4" aria-hidden="true" />
          {t('VARIABLES.ADD')}
        </Button>
      )}
    </div>
  );
}
