/**
 * The segmentation editor: definition cards (id, description with
 * `<@image>` reference chips, coverage, a field table or a Schema block binding,
 * reference images), the time source with its instructions body for
 * `transcript_cues`, segment durations, and the cost hint — each definition is a
 * full pass over the video.
 */

import { useI18n } from '@/i18n';
import { Plus, Trash2 } from 'lucide-react';
import {
  Button,
  Checkbox,
  Input,
  Select,
  SelectItem,
  Switch,
  TextArea,
} from '@/shared/components/ui/primitives';
import type {
  Coverage,
  DefinitionField,
  PromptContent,
  PromptVariable,
  SegmentDefinition,
  TimeSource,
  VariableType,
} from '../../types';
import { BodyEditor } from './BodyEditor';

const FIELD_TYPES = ['string', 'number', 'integer', 'boolean', 'array', 'timestamp', 'time_array'];
const MAX_DEFINITIONS = 10;
const MAX_FIELDS = 20;

export interface SegmentationEditorProps {
  content: PromptContent;
  onChange: (patch: Partial<PromptContent>) => void;
  onDeclareVariable?: (name: string, type: VariableType) => void;
  readOnly?: boolean;
}

function newDefinition(existing: SegmentDefinition[]): SegmentDefinition {
  const taken = new Set(existing.map((d) => d.id));
  let id = 'segment';
  let n = 2;
  while (taken.has(id)) id = `segment_${n++}`;
  return {
    id,
    description: '',
    coverage: 'sparse',
    timeRanges: [],
    referenceImages: [],
    fields: [],
    schemaBinding: null,
    fieldGuidance: {},
  };
}

export function SegmentationEditor({
  content,
  onChange,
  onDeclareVariable,
  readOnly,
}: SegmentationEditorProps) {
  const { t } = useI18n(['prompts', 'common']);
  const definitions = content.definitions;
  const referenceCandidates = content.variables.filter(
    (v: PromptVariable) => v.type === 'image' && v.purpose === 'reference'
  );

  const updateDefinition = (index: number, patch: Partial<SegmentDefinition>) => {
    const next = definitions.slice();
    next[index] = { ...next[index], ...patch };
    onChange({ definitions: next });
  };
  const updateField = (dIndex: number, fIndex: number, patch: Partial<DefinitionField>) => {
    const fields = definitions[dIndex].fields.slice();
    fields[fIndex] = { ...fields[fIndex], ...patch };
    updateDefinition(dIndex, { fields });
  };

  return (
    <div className="flex flex-col gap-4" data-testid="segmentation-editor">
      <div className="rounded-lg border border-border bg-surface p-3">
        <div className="flex flex-wrap items-end gap-4">
          <Select
            label={t('SEGMENTATION.TIME_SOURCE')}
            items={[{ id: 'video_model' }, { id: 'transcript_cues' }]}
            selectedKey={content.timeSource}
            isDisabled={readOnly}
            onSelectionChange={(key) =>
              key &&
              onChange({
                timeSource: key as TimeSource,
                // Pegasus rejects free text in segmentation mode.
                ...(key === 'video_model' ? { instructions: null } : {}),
              })
            }
          >
            {(item) => (
              <SelectItem id={item.id}>{t(`TIME_SOURCE.${item.id.toUpperCase()}`)}</SelectItem>
            )}
          </Select>
          <p className="text-xs text-text-secondary">{t('SEGMENTATION.TIME_SOURCE_HELP')}</p>
          <Input
            label={t('SEGMENTATION.MIN_DURATION')}
            type="number"
            size="sm"
            isDisabled={readOnly}
            value={content.segmentDuration?.min == null ? '' : String(content.segmentDuration.min)}
            onChange={(v) =>
              onChange({
                segmentDuration: {
                  ...(content.segmentDuration ?? {}),
                  min: v === '' ? null : Number(v),
                },
              })
            }
          />
          <Input
            label={t('SEGMENTATION.MAX_DURATION')}
            type="number"
            size="sm"
            isDisabled={readOnly}
            value={content.segmentDuration?.max == null ? '' : String(content.segmentDuration.max)}
            onChange={(v) =>
              onChange({
                segmentDuration: {
                  ...(content.segmentDuration ?? {}),
                  max: v === '' ? null : Number(v),
                },
              })
            }
          />
        </div>
        <p className="mt-2 text-sm text-status-warning-text" data-testid="segmentation-cost-hint">
          {t('SEGMENTATION.COST_HINT', { count: definitions.length })}
        </p>
      </div>

      {content.timeSource === 'transcript_cues' && (
        <BodyEditor
          label={t('SEGMENTATION.INSTRUCTIONS')}
          value={content.instructions ?? ''}
          onChange={(instructions) => onChange({ instructions })}
          variables={content.variables}
          onDeclareVariable={onDeclareVariable}
          readOnly={readOnly}
          rows={10}
          data-testid="segmentation-instructions"
        />
      )}

      {definitions.map((definition, dIndex) => (
        <div
          key={dIndex}
          className="rounded-lg border border-border bg-surface p-3"
          data-testid={`definition-${definition.id}`}
        >
          <div className="grid grid-cols-1 gap-3 md:grid-cols-[1fr_10rem_auto]">
            <Input
              label={t('SEGMENTATION.DEFINITION_ID')}
              size="sm"
              isDisabled={readOnly}
              value={definition.id}
              onChange={(id) => updateDefinition(dIndex, { id: id.replace(/[^\w-]/g, '_') })}
            />
            <Select
              label={t('SEGMENTATION.COVERAGE')}
              items={[{ id: 'sparse' }, { id: 'partition' }]}
              selectedKey={definition.coverage}
              isDisabled={readOnly}
              onSelectionChange={(key) =>
                key && updateDefinition(dIndex, { coverage: key as Coverage })
              }
            >
              {(item) => (
                <SelectItem id={item.id}>{t(`COVERAGE.${item.id.toUpperCase()}`)}</SelectItem>
              )}
            </Select>
            {!readOnly && (
              <Button
                variant="ghost"
                size="sm"
                className="self-end"
                aria-label={t('common:DELETE')}
                onPress={() =>
                  onChange({ definitions: definitions.filter((_, i) => i !== dIndex) })
                }
              >
                <Trash2 className="h-4 w-4" aria-hidden="true" />
              </Button>
            )}
          </div>
          <TextArea
            label={t('SEGMENTATION.DESCRIPTION')}
            rows={3}
            isDisabled={readOnly}
            value={definition.description}
            onChange={(description) => updateDefinition(dIndex, { description })}
            className="mt-3"
          />
          <p className="text-xs text-text-secondary">{t('SEGMENTATION.DESCRIPTION_HELP')}</p>
          {referenceCandidates.length > 0 && (
            <div className="mt-3 flex flex-wrap items-center gap-3 text-sm">
              <span className="text-text-secondary">{t('SEGMENTATION.REFERENCE_IMAGES')}</span>
              {referenceCandidates.map((v) => (
                <Checkbox
                  key={v.name}
                  isDisabled={
                    readOnly ||
                    (!definition.referenceImages.includes(v.name) &&
                      definition.referenceImages.length >= 4)
                  }
                  isSelected={definition.referenceImages.includes(v.name)}
                  onChange={(on) =>
                    updateDefinition(dIndex, {
                      referenceImages: on
                        ? [...definition.referenceImages, v.name]
                        : definition.referenceImages.filter((n) => n !== v.name),
                    })
                  }
                >
                  <span className="font-mono">{`<@${v.name}>`}</span>
                </Checkbox>
              ))}
            </div>
          )}
          <div className="mt-3 flex items-center justify-between">
            <span className="text-sm font-medium text-text">{t('SEGMENTATION.FIELDS')}</span>
            <Switch
              isSelected={Boolean(definition.schemaBinding)}
              isDisabled={readOnly}
              onChange={(on) =>
                updateDefinition(dIndex, {
                  schemaBinding: on
                    ? { namespace: definition.schemaBinding?.namespace ?? '' }
                    : null,
                })
              }
            >
              {t('SEGMENTATION.USE_SCHEMA_BLOCK')}
            </Switch>
          </div>
          {definition.schemaBinding ? (
            <div className="mt-2 grid grid-cols-1 gap-3 md:grid-cols-2">
              <Input
                label={t('SEGMENTATION.SCHEMA_NAMESPACE')}
                size="sm"
                isDisabled={readOnly}
                value={definition.schemaBinding.namespace}
                onChange={(namespace) =>
                  updateDefinition(dIndex, {
                    schemaBinding: { ...definition.schemaBinding!, namespace },
                  })
                }
              />
              <p className="text-xs text-text-secondary">
                {t('SEGMENTATION.SCHEMA_NAMESPACE_HELP')}
              </p>
              <Input
                label={t('SEGMENTATION.SCHEMA_MAJOR')}
                type="number"
                size="sm"
                isDisabled={readOnly}
                value={
                  definition.schemaBinding.major == null
                    ? ''
                    : String(definition.schemaBinding.major)
                }
                onChange={(v) =>
                  updateDefinition(dIndex, {
                    schemaBinding: {
                      ...definition.schemaBinding!,
                      major: v === '' ? null : Number(v),
                    },
                  })
                }
              />
            </div>
          ) : (
            <div className="mt-2 flex flex-col gap-2">
              {definition.fields.map((field, fIndex) => (
                <div
                  key={fIndex}
                  className="grid grid-cols-1 gap-2 md:grid-cols-[10rem_8rem_1fr_auto]"
                >
                  <Input
                    aria-label={t('SEGMENTATION.FIELD_NAME')}
                    size="sm"
                    isDisabled={readOnly}
                    value={field.name}
                    onChange={(name) =>
                      updateField(dIndex, fIndex, { name: name.replace(/[^\w]/g, '_') })
                    }
                  />
                  <Select
                    aria-label={t('SEGMENTATION.FIELD_TYPE')}
                    items={FIELD_TYPES.map((id) => ({ id }))}
                    selectedKey={field.type}
                    isDisabled={readOnly}
                    onSelectionChange={(key) =>
                      key && updateField(dIndex, fIndex, { type: String(key) })
                    }
                  >
                    {(item) => <SelectItem id={item.id}>{item.id}</SelectItem>}
                  </Select>
                  <Input
                    aria-label={t('SEGMENTATION.FIELD_DESCRIPTION')}
                    size="sm"
                    isDisabled={readOnly}
                    value={field.description}
                    onChange={(description) => updateField(dIndex, fIndex, { description })}
                  />
                  {!readOnly && (
                    <Button
                      variant="ghost"
                      size="sm"
                      aria-label={t('common:DELETE')}
                      onPress={() =>
                        updateDefinition(dIndex, {
                          fields: definition.fields.filter((_, i) => i !== fIndex),
                        })
                      }
                    >
                      <Trash2 className="h-4 w-4" aria-hidden="true" />
                    </Button>
                  )}
                </div>
              ))}
              {!readOnly && definition.fields.length < MAX_FIELDS && (
                <Button
                  variant="secondary"
                  size="sm"
                  onPress={() =>
                    updateDefinition(dIndex, {
                      fields: [
                        ...definition.fields,
                        {
                          name: `field_${definition.fields.length + 1}`,
                          type: 'string',
                          description: '',
                        },
                      ],
                    })
                  }
                >
                  <Plus className="h-4 w-4" aria-hidden="true" />
                  {t('SEGMENTATION.ADD_FIELD')}
                </Button>
              )}
            </div>
          )}
        </div>
      ))}
      {!readOnly && definitions.length < MAX_DEFINITIONS && (
        <Button
          variant="secondary"
          onPress={() => onChange({ definitions: [...definitions, newDefinition(definitions)] })}
          data-testid="add-definition"
        >
          <Plus className="h-4 w-4" aria-hidden="true" />
          {t('SEGMENTATION.ADD_DEFINITION')}
        </Button>
      )}
    </div>
  );
}
