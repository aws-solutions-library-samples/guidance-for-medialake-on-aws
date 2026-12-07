/**
 * OutputContractEditor — the prompt's output-conformance contract.
 *
 * Three rules from `domain/validation.py` are enforced in the UI rather than left to
 * a save-time error, because each is a *structural* choice the author has to
 * understand to make the next one:
 *
 *  1. **schemaRef XOR jsonSchema.** Exactly one. A pinned ref and an inline copy
 *     drift apart, so the editor makes it a radio choice instead of two fields the
 *     author can fill in together and then be told off for.
 *  2. **`segmentDefinitions` only with `enforcementMode=segment_definition_array`.**
 *     The panel is hidden otherwise; there is nothing an author can do with
 *     definitions the destination will never receive.
 *  3. **`passCount` must equal `segmentDefinitions.length`** in that mode — each
 *     definition is billed as an independent full pass over the media. So the field
 *     stops being editable and reports the derived count; letting it disagree hides
 *     a real cost from the person choosing it.
 */

import { useI18n } from '@/i18n';
import {
  Button,
  Input,
  Radio,
  RadioGroup,
  Surface,
  Switch,
} from '@/shared/components/ui/primitives';
import type {
  EnforcementMode,
  OnUnsupported,
  SegmentCoverage,
  SegmentDefinition,
  SegmentTimeSource,
} from '../types';
import {
  ENFORCEMENT_MODES,
  enforcementModeLabelKey,
  ON_UNSUPPORTED,
  onUnsupportedLabelKey,
} from '../utils/labels';
import {
  appendRow,
  blankSegmentDefinition,
  newContract,
  newKey,
  type EditorOutputContract,
  type Keyed,
} from '../utils/editorModel';
import { EnumSelect } from './EnumSelect';
import { JsonField } from './JsonField';
import { NumberField } from './SlotsEditor';
import { SchemaRefPicker } from './SchemaRefPicker';

const MAX_SEGMENT_DEFINITIONS = 20;
const COVERAGES: readonly SegmentCoverage[] = ['sparse', 'partition'];
const COVERAGE_LABEL: Record<SegmentCoverage, string> = {
  sparse: 'EDITOR.COVERAGE_SPARSE',
  partition: 'EDITOR.COVERAGE_PARTITION',
};
const MAX_FIELDS_PER_SEGMENT = 20;

type BindingKind = 'schemaRef' | 'jsonSchema';

interface OutputContractEditorProps {
  contract: EditorOutputContract | null;
  onChange: (contract: EditorOutputContract | null) => void;
  onJsonValidityChange: (fieldKey: string, isValid: boolean) => void;
  isDisabled?: boolean;
}

export function OutputContractEditor({
  contract,
  onChange,
  onJsonValidityChange,
  isDisabled = false,
}: OutputContractEditorProps) {
  const { t } = useI18n('prompts');

  if (!contract) {
    return (
      <div className="space-y-2">
        <div className="flex items-start justify-between gap-3">
          <div>
            <h3 className="text-sm font-semibold text-text">{t('EDITOR.OUTPUT_CONTRACT')}</h3>
            <p className="text-xs text-text-secondary">{t('EDITOR.OUTPUT_CONTRACT_HINT')}</p>
          </div>
          <Switch
            isSelected={false}
            onChange={() => onChange(newContract())}
            isDisabled={isDisabled}
          >
            {t('EDITOR.ENABLE')}
          </Switch>
        </div>
        <p className="rounded-lg border border-dashed border-border px-4 py-6 text-center text-sm text-text-secondary">
          {t('EDITOR.NO_OUTPUT_CONTRACT')}
        </p>
      </div>
    );
  }

  const isPegasus = contract.enforcementMode === 'segment_definition_array';
  // Transcript timelines: the answer schema is generated from the definitions.
  const isTranscript =
    contract.timeSource === 'transcript_cues' && contract.segmentDefinitions.length > 0;
  const allBound =
    isPegasus &&
    contract.segmentDefinitions.length > 0 &&
    contract.segmentDefinitions.every((row) => Boolean(row.value.schemaBinding?.namespace));
  const bindingKind: BindingKind = contract.schemaRef ? 'schemaRef' : 'jsonSchema';

  const patch = (next: Partial<EditorOutputContract>) => onChange({ ...contract, ...next });

  /**
   * Switching binding kind clears the other side, keeping the XOR true at all times
   * rather than letting the author build an invalid pair and discover it on save.
   */
  const handleBindingKind = (kind: string) => {
    if (kind === 'schemaRef') patch({ jsonSchema: null });
    else patch({ schemaRef: null });
  };

  /**
   * Leaving Pegasus mode drops the definitions and resets `passCount` to 1: they are
   * rejected outright in any other mode, and a stale `passCount` of 4 would multiply
   * the cost of a single-pass prompt.
   */
  const handleEnforcementMode = (enforcementMode: EnforcementMode) => {
    if (enforcementMode === 'segment_definition_array') {
      const definitions =
        contract.segmentDefinitions.length > 0
          ? contract.segmentDefinitions
          : [{ key: newKey('segdef'), value: blankSegmentDefinition() }];
      patch({ enforcementMode, segmentDefinitions: definitions, passCount: definitions.length });
      return;
    }
    patch({ enforcementMode, segmentDefinitions: [], passCount: 1 });
  };

  return (
    <div className="space-y-4">
      <div className="flex items-start justify-between gap-3">
        <div>
          <h3 className="text-sm font-semibold text-text">{t('EDITOR.OUTPUT_CONTRACT')}</h3>
          <p className="text-xs text-text-secondary">{t('EDITOR.OUTPUT_CONTRACT_HINT')}</p>
        </div>
        <Switch isSelected onChange={() => onChange(null)} isDisabled={isDisabled}>
          {t('EDITOR.ENABLE')}
        </Switch>
      </div>

      <div className="grid gap-3 sm:grid-cols-2">
        <EnumSelect<EnforcementMode>
          label={t('EDITOR.ENFORCEMENT_MODE')}
          value={contract.enforcementMode}
          options={ENFORCEMENT_MODES}
          labelKey={enforcementModeLabelKey}
          onChange={handleEnforcementMode}
          isDisabled={isDisabled}
        />
        <EnumSelect<OnUnsupported>
          label={t('EDITOR.ON_UNSUPPORTED')}
          value={contract.onUnsupported}
          options={ON_UNSUPPORTED}
          labelKey={onUnsupportedLabelKey}
          onChange={(onUnsupported) => patch({ onUnsupported })}
          isDisabled={isDisabled}
        />
      </div>
      <p className="text-xs text-text-secondary">{t('EDITOR.ON_UNSUPPORTED_HINT')}</p>

      {/* --- schemaRef XOR jsonSchema -------------------------------------- */}
      <div className="space-y-3 rounded-lg border border-border p-3">
        <RadioGroup
          label={t('EDITOR.SCHEMA_BINDING')}
          value={bindingKind}
          onChange={handleBindingKind}
          isDisabled={isDisabled}
        >
          <Radio value="schemaRef">{t('EDITOR.BINDING_SCHEMA_REF')}</Radio>
          <Radio value="jsonSchema">{t('EDITOR.BINDING_INLINE')}</Radio>
        </RadioGroup>

        {isTranscript ? (
          <p className="text-xs text-text-secondary" data-testid="output-schema-generated">
            {t('EDITOR.OUTPUT_SCHEMA_TRANSCRIPT')}
          </p>
        ) : bindingKind === 'schemaRef' ? (
          <SchemaRefPicker
            label={t('EDITOR.OUTPUT_SCHEMA_REF')}
            value={contract.schemaRef}
            onChange={(schemaRef) => patch({ schemaRef, jsonSchema: null })}
            description={t('EDITOR.OUTPUT_SCHEMA_REF_HINT')}
            isDisabled={isDisabled}
          />
        ) : allBound && !contract.jsonSchema ? (
          // Every definition names its lane's block: publish derives the schema from
          // them, so an empty inline box here is not a missing input.
          <p className="text-xs text-text-secondary" data-testid="output-schema-derived">
            {t('EDITOR.OUTPUT_SCHEMA_DERIVED')}
          </p>
        ) : (
          <JsonField
            label={t('EDITOR.OUTPUT_JSON_SCHEMA')}
            value={contract.jsonSchema}
            onChange={(jsonSchema, isValid) => {
              onJsonValidityChange('outputContract:jsonSchema', isValid);
              if (isValid) patch({ jsonSchema, schemaRef: null });
            }}
            isDisabled={isDisabled}
            description={t('EDITOR.OUTPUT_JSON_SCHEMA_HINT')}
          />
        )}
      </div>

      {/* --- passCount ----------------------------------------------------- */}
      {isPegasus ? (
        <div className="rounded-lg bg-status-info-bg px-3 py-2">
          <p className="text-xs text-status-info-text">
            {t('EDITOR.PASS_COUNT_DERIVED', { count: contract.segmentDefinitions.length })}
          </p>
        </div>
      ) : (
        <div className="max-w-[12rem]">
          <NumberField
            label={t('EDITOR.PASS_COUNT')}
            value={contract.passCount}
            min={1}
            onChange={(passCount) => patch({ passCount: passCount ?? 1 })}
            isDisabled={isDisabled}
          />
        </div>
      )}

      {/* --- Pegasus segment definitions ----------------------------------- */}
      {/* Edited in their own section under the prompt segments, because under this mode
          they ARE what Pegasus receives; this card keeps only the enforcement settings. */}
      {isPegasus || isTranscript ? (
        <p className="text-xs text-text-secondary" data-testid="segment-definitions-pointer">
          {t('EDITOR.SEGMENT_DEFINITIONS_ELSEWHERE', {
            count: contract.segmentDefinitions.length,
          })}
        </p>
      ) : null}
    </div>
  );
}

// Segment definitions (Pegasus)

interface SegmentDefinitionsEditorProps {
  definitions: Keyed<SegmentDefinition>[];
  onChange: (definitions: Keyed<SegmentDefinition>[]) => void;
  onJsonValidityChange: (fieldKey: string, isValid: boolean) => void;
  isDisabled: boolean;
  /** Omit the heading when a surrounding section already names the list. */
  hideHeading?: boolean;
  /** Transcript timelines have no per-definition token budget: they share one call. */
  timeSource?: SegmentTimeSource;
}

/**
 * Pegasus-style decomposition, one definition per pass over the media.
 *
 * The consolidation rule — two definitions with identical field shapes must be
 * merged into one carrying a `type` enum — is checked server-side and surfaced here
 * as a warning rather than a block, since the fix (choosing a discriminator) is an
 * authoring decision the UI cannot make. Flagging it early still matters: each
 * duplicate shape doubles the cost for no extra information.
 */
export function SegmentDefinitionsEditor({
  definitions,
  onChange,
  onJsonValidityChange,
  isDisabled,
  hideHeading = false,
  timeSource = 'video_model',
}: SegmentDefinitionsEditorProps) {
  const { t } = useI18n('prompts');

  const patch = (key: string, next: Partial<SegmentDefinition>) =>
    onChange(
      definitions.map((row) =>
        row.key === key ? { ...row, value: { ...row.value, ...next } } : row
      )
    );

  const duplicateShapes = findDuplicateFieldShapes(definitions);

  return (
    <div className="space-y-3">
      <div className="flex items-start justify-between gap-3">
        <div>
          {hideHeading ? null : (
            <h4 className="text-sm font-semibold text-text">{t('EDITOR.SEGMENT_DEFINITIONS')}</h4>
          )}
          <p className="text-xs text-text-secondary">
            {t(
              timeSource === 'video_model'
                ? 'EDITOR.SEGMENT_DEFINITIONS_HINT'
                : 'EDITOR.SEGMENT_DEFINITIONS_HINT_TRANSCRIPT'
            )}
          </p>
        </div>
        <Button
          variant="secondary"
          size="sm"
          isDisabled={isDisabled || definitions.length >= MAX_SEGMENT_DEFINITIONS}
          onPress={() => onChange(appendRow(definitions, blankSegmentDefinition(), 'segdef'))}
        >
          {t('EDITOR.ADD_SEGMENT_DEFINITION')}
        </Button>
      </div>

      {duplicateShapes.length > 0 ? (
        <div className="rounded-lg bg-status-warning-bg px-3 py-2">
          <p className="text-xs text-status-warning-text">
            {t('EDITOR.DUPLICATE_SHAPES', { names: duplicateShapes.join(', ') })}
          </p>
        </div>
      ) : null}

      {definitions.map((row) => (
        <Surface key={row.key} variant="raised" className="space-y-3 p-3">
          <div className="grid gap-3 sm:grid-cols-2">
            <Input
              label={t('EDITOR.DEFINITION_NAME')}
              size="sm"
              value={row.value.name}
              onChange={(name) => patch(row.key, { name })}
              isDisabled={isDisabled}
              maxLength={100}
              placeholder="scene_change"
            />
            <EnumSelect<SegmentCoverage>
              label={t('EDITOR.COVERAGE')}
              value={row.value.coverage ?? 'sparse'}
              options={COVERAGES}
              labelKey={(value) => COVERAGE_LABEL[value]}
              onChange={(coverage) => patch(row.key, { coverage })}
              isDisabled={isDisabled}
            />
            {timeSource === 'video_model' ? (
              <NumberField
                label={t('EDITOR.MAX_TOKENS')}
                value={row.value.maxTokens}
                min={1}
                onChange={(maxTokens) => patch(row.key, { maxTokens })}
                isDisabled={isDisabled}
              />
            ) : null}
          </div>

          <Input
            label={t('EDITOR.DEFINITION_PROMPT')}
            size="sm"
            value={row.value.prompt}
            onChange={(prompt) => patch(row.key, { prompt })}
            isDisabled={isDisabled}
            maxLength={10_000}
          />

          <Input
            label={t('EDITOR.DEFINITION_SCHEMA_NAMESPACE')}
            size="sm"
            value={row.value.schemaBinding?.namespace ?? ''}
            onChange={(namespace) =>
              patch(row.key, {
                // Clearing the namespace unbinds the definition; a changed namespace
                // drops any major pinned against the old block.
                schemaBinding: namespace.trim() ? { namespace: namespace.trim() } : null,
              })
            }
            isDisabled={isDisabled}
            maxLength={200}
            placeholder="editorial.stories"
          />
          <p className="-mt-2 text-xs text-text-secondary">
            {t('EDITOR.DEFINITION_SCHEMA_NAMESPACE_HINT')}
          </p>

          {row.value.schemaBinding?.namespace ? (
            <JsonField
              label={t('EDITOR.DEFINITION_FIELD_GUIDANCE')}
              value={row.value.fieldGuidance}
              onChange={(fieldGuidance, isValid) => {
                onJsonValidityChange(`segdef:${row.key}:guidance`, isValid);
                if (isValid)
                  patch(row.key, {
                    fieldGuidance: (fieldGuidance ?? {}) as SegmentDefinition['fieldGuidance'],
                  });
              }}
              isDisabled={isDisabled}
              rows={8}
              description={t('EDITOR.DEFINITION_FIELD_GUIDANCE_HINT', {
                max: MAX_FIELDS_PER_SEGMENT,
              })}
            />
          ) : (
            <JsonField
              label={t('EDITOR.DEFINITION_FIELDS')}
              value={row.value.fields}
              onChange={(fields, isValid) => {
                onJsonValidityChange(`segdef:${row.key}:fields`, isValid);
                if (isValid) patch(row.key, { fields: fields ?? {} });
              }}
              isDisabled={isDisabled}
              rows={6}
              description={t('EDITOR.DEFINITION_FIELDS_HINT', { max: MAX_FIELDS_PER_SEGMENT })}
            />
          )}

          <Button
            variant="ghost"
            size="sm"
            className="text-status-error-text"
            onPress={() => onChange(definitions.filter((item) => item.key !== row.key))}
            isDisabled={isDisabled}
          >
            {t('EDITOR.REMOVE')}
          </Button>
        </Surface>
      ))}
    </div>
  );
}

/**
 * Names of definitions sharing a field shape with another.
 *
 * The shape is the sorted field-name list, matching the backend's `_field_shape`
 * closely enough to catch the case that matters (two definitions differing only in
 * their prose) without duplicating its normalisation.
 */
function findDuplicateFieldShapes(definitions: readonly Keyed<SegmentDefinition>[]): string[] {
  const byShape = new Map<string, string[]>();
  for (const { value } of definitions) {
    if (!value.name) continue;
    const shape = Object.keys(
      value.schemaBinding?.namespace ? (value.fieldGuidance ?? {}) : (value.fields ?? {})
    )
      .sort()
      .join('|');
    if (!shape) continue;
    const names = byShape.get(shape) ?? [];
    names.push(value.name);
    byShape.set(shape, names);
  }
  return [...byShape.values()].filter((names) => names.length > 1).flat();
}
