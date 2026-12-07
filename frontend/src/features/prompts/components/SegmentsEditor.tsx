/**
 * SegmentsEditor — the ordered segment list that *is* the prompt body.
 *
 * A v2 prompt is not a system/user/assistant triple; it is an ordered list of typed
 * segments, and the type is what decides which fields matter. So each row renders
 * only the fields its `contentType` can carry: a `text` segment has a template
 * body, an `image_ref` has a media URL, a `schema_ref` needs both a ref and a
 * `renderAs`, an `entity_ref` carries named anchors. Showing all of them at once
 * would invite an author to fill in a field the backend then rejects as
 * inapplicable.
 *
 * Ordering is by position, not by a hand-typed `order` integer — the field is
 * re-stamped from list index on save (see `../utils/editorModel`), which is what
 * the move buttons mean.
 */

import { useI18n } from '@/i18n';
import {
  Accordion,
  AccordionItem,
  Button,
  Chip,
  Input,
  Switch,
  TextArea,
} from '@/shared/components/ui/primitives';
import type { EntityRef, PromptSegment, SegmentContentType, SegmentRole } from '../types';
import {
  contentTypeLabelKey,
  isMediaContentType,
  renderAsLabelKey,
  roleLabelKey,
  SCHEMA_RENDER_AS,
  SEGMENT_CONTENT_TYPES,
  SEGMENT_ROLES,
} from '../utils/labels';
import { type Keyed } from '../utils/editorModel';
import { EnumSelect } from './EnumSelect';
import { JsonField } from './JsonField';
import { SchemaRefPicker } from './SchemaRefPicker';

/** Server-side caps (`domain/validation.py`) mirrored so the UI stops before a 422. */
const MAX_SEGMENTS = 100;
const MAX_ENTITY_REFS_PER_SEGMENT = 10;
const MAX_SEGMENT_BODY_LEN = 100_000;
/** `^[a-zA-Z0-9_-]{1,64}$` — the backend's entity-name rule. */
const ENTITY_NAME_PATTERN = /^[a-zA-Z0-9_-]{1,64}$/;

interface SegmentsEditorProps {
  segments: Keyed<PromptSegment>[];
  onPatch: (key: string, patch: Partial<PromptSegment>) => void;
  onRemove: (key: string) => void;
  onMove: (key: string, delta: number) => void;
  onAdd: () => void;
  /** Set while a JSON field in any row is unparseable, so the caller blocks saving. */
  onJsonValidityChange: (fieldKey: string, isValid: boolean) => void;
  isDisabled?: boolean;
}

export function SegmentsEditor({
  segments,
  onPatch,
  onRemove,
  onMove,
  onAdd,
  onJsonValidityChange,
  isDisabled = false,
}: SegmentsEditorProps) {
  const { t } = useI18n('prompts');

  const duplicateIds = findDuplicateSegmentIds(segments);

  return (
    <div className="space-y-3">
      <div className="flex items-center justify-between">
        <div>
          <h3 className="text-sm font-semibold text-text">{t('EDITOR.SEGMENTS')}</h3>
          <p className="text-xs text-text-secondary">{t('EDITOR.SEGMENTS_HINT')}</p>
        </div>
        <Button
          variant="secondary"
          size="sm"
          onPress={onAdd}
          isDisabled={isDisabled || segments.length >= MAX_SEGMENTS}
        >
          {t('EDITOR.ADD_SEGMENT')}
        </Button>
      </div>

      {segments.length === 0 ? (
        <p className="rounded-lg border border-dashed border-border px-4 py-6 text-center text-sm text-text-secondary">
          {t('EDITOR.NO_SEGMENTS')}
        </p>
      ) : (
        // `allowsMultipleExpanded` because segments are edited against each other —
        // collapsing the segment you were comparing to in order to open the next one
        // makes an ordered list of prose impossible to work with.
        <Accordion allowsMultipleExpanded>
          {segments.map((row, index) => (
            <AccordionItem
              key={row.key}
              id={row.key}
              title={
                <span className="flex flex-wrap items-center gap-2">
                  <span className="text-xs text-text-secondary">{index + 1}</span>
                  <span className="text-sm font-medium text-text">
                    {row.value.segmentId || t('EDITOR.UNNAMED_SEGMENT')}
                  </span>
                  <Chip size="sm" className="bg-surface text-text-secondary">
                    {t(roleLabelKey(row.value.role))}
                  </Chip>
                  <Chip size="sm" className="bg-surface text-text-secondary">
                    {t(contentTypeLabelKey(row.value.contentType))}
                  </Chip>
                  {duplicateIds.has(row.value.segmentId) ? (
                    <Chip size="sm" className="bg-status-error-bg text-status-error-text">
                      {t('EDITOR.DUPLICATE_ID')}
                    </Chip>
                  ) : null}
                </span>
              }
            >
              <SegmentRow
                rowKey={row.key}
                segment={row.value}
                index={index}
                total={segments.length}
                isDisabled={isDisabled}
                onPatch={onPatch}
                onRemove={onRemove}
                onMove={onMove}
                onJsonValidityChange={onJsonValidityChange}
              />
            </AccordionItem>
          ))}
        </Accordion>
      )}
    </div>
  );
}

// One segment

interface SegmentRowProps {
  rowKey: string;
  segment: PromptSegment;
  index: number;
  total: number;
  isDisabled: boolean;
  onPatch: (key: string, patch: Partial<PromptSegment>) => void;
  onRemove: (key: string) => void;
  onMove: (key: string, delta: number) => void;
  onJsonValidityChange: (fieldKey: string, isValid: boolean) => void;
}

function SegmentRow({
  rowKey,
  segment,
  index,
  total,
  isDisabled,
  onPatch,
  onRemove,
  onMove,
  onJsonValidityChange,
}: SegmentRowProps) {
  const { t } = useI18n('prompts');

  /**
   * Switching content type clears the fields the new type cannot carry.
   *
   * Leaving a stale `mediaUrl` on a segment retyped to `text` is invisible in the
   * UI (the field is gone) but still round-trips to the backend, so the author
   * ends up debugging a value they cannot see.
   */
  const handleContentType = (contentType: SegmentContentType) => {
    onPatch(rowKey, {
      contentType,
      schemaRef: contentType === 'schema_ref' ? segment.schemaRef : null,
      renderAs:
        contentType === 'schema_ref' || contentType === 'output_contract'
          ? (segment.renderAs ?? 'json_schema_verbatim')
          : null,
      jsonSchema: contentType === 'json_schema' ? segment.jsonSchema : null,
      mediaUrl: isMediaContentType(contentType) ? segment.mediaUrl : null,
      entityRefs: contentType === 'entity_ref' ? segment.entityRefs : [],
    });
  };

  const patchEntityRefs = (entityRefs: EntityRef[]) => onPatch(rowKey, { entityRefs });

  return (
    <div className="space-y-4 pt-2">
      <div className="grid gap-3 sm:grid-cols-3">
        <Input
          label={t('EDITOR.SEGMENT_ID')}
          size="sm"
          value={segment.segmentId}
          onChange={(segmentId) => onPatch(rowKey, { segmentId })}
          isDisabled={isDisabled}
          maxLength={100}
          placeholder="Intro"
        />
        <EnumSelect<SegmentRole>
          label={t('EDITOR.ROLE')}
          value={segment.role}
          options={SEGMENT_ROLES}
          labelKey={roleLabelKey}
          onChange={(role) => onPatch(rowKey, { role })}
          isDisabled={isDisabled}
        />
        <EnumSelect<SegmentContentType>
          label={t('EDITOR.CONTENT_TYPE')}
          value={segment.contentType}
          options={SEGMENT_CONTENT_TYPES}
          labelKey={contentTypeLabelKey}
          onChange={handleContentType}
          isDisabled={isDisabled}
        />
      </div>

      {/* --- content-type-specific fields ----------------------------------- */}

      {segment.contentType === 'text' ||
      segment.contentType === 'entity_ref' ||
      segment.contentType === 'output_contract' ? (
        <TextArea
          label={t('EDITOR.TEMPLATE_BODY')}
          value={segment.templateBody}
          onChange={(templateBody) => onPatch(rowKey, { templateBody })}
          rows={6}
          isDisabled={isDisabled}
          maxLength={MAX_SEGMENT_BODY_LEN}
          placeholder={t('EDITOR.TEMPLATE_BODY_PLACEHOLDER')}
        />
      ) : null}

      {isMediaContentType(segment.contentType) ? (
        <div className="space-y-2">
          <Input
            label={t('EDITOR.MEDIA_URL')}
            size="sm"
            value={segment.mediaUrl ?? ''}
            onChange={(mediaUrl) => onPatch(rowKey, { mediaUrl })}
            isDisabled={isDisabled}
            maxLength={2000}
            placeholder="{{image_url}}"
          />
          {/* A media segment satisfies validation with EITHER a mediaUrl or a
              template body that renders one, so the body stays available. */}
          <TextArea
            label={t('EDITOR.MEDIA_TEMPLATE_BODY')}
            value={segment.templateBody}
            onChange={(templateBody) => onPatch(rowKey, { templateBody })}
            rows={2}
            isDisabled={isDisabled}
            maxLength={MAX_SEGMENT_BODY_LEN}
          />
          <p className="text-xs text-text-secondary">{t('EDITOR.MEDIA_URL_HINT')}</p>
        </div>
      ) : null}

      {segment.contentType === 'schema_ref' ? (
        <div className="space-y-3">
          <SchemaRefPicker
            label={t('EDITOR.SCHEMA_REF')}
            value={segment.schemaRef}
            onChange={(schemaRef) => onPatch(rowKey, { schemaRef })}
            isDisabled={isDisabled}
          />
          <EnumSelect
            label={t('EDITOR.RENDER_AS')}
            value={segment.renderAs ?? 'json_schema_verbatim'}
            options={SCHEMA_RENDER_AS}
            labelKey={renderAsLabelKey}
            onChange={(renderAs) => onPatch(rowKey, { renderAs })}
            isDisabled={isDisabled}
          />
          <p className="text-xs text-text-secondary">{t('EDITOR.RENDER_AS_HINT')}</p>
        </div>
      ) : null}

      {segment.contentType === 'output_contract' ? (
        <div className="space-y-3">
          <EnumSelect
            label={t('EDITOR.RENDER_AS')}
            value={segment.renderAs ?? 'json_schema_verbatim'}
            options={SCHEMA_RENDER_AS}
            labelKey={renderAsLabelKey}
            onChange={(renderAs) => onPatch(rowKey, { renderAs })}
            isDisabled={isDisabled}
          />
          <p className="text-xs text-text-secondary">{t('EDITOR.OUTPUT_CONTRACT_SEGMENT_HINT')}</p>
        </div>
      ) : null}

      {segment.contentType === 'json_schema' ? (
        <JsonField
          label={t('EDITOR.JSON_SCHEMA')}
          value={segment.jsonSchema}
          onChange={(jsonSchema, isValid) => {
            onJsonValidityChange(`segment:${rowKey}:jsonSchema`, isValid);
            if (isValid) onPatch(rowKey, { jsonSchema });
          }}
          isDisabled={isDisabled}
          description={t('EDITOR.JSON_SCHEMA_HINT')}
        />
      ) : null}

      {segment.contentType === 'entity_ref' ? (
        <EntityRefsEditor
          entityRefs={segment.entityRefs ?? []}
          onChange={patchEntityRefs}
          isDisabled={isDisabled}
        />
      ) : null}

      {/* --- common tail ---------------------------------------------------- */}

      <div className="grid gap-3 sm:grid-cols-2">
        <Input
          label={t('EDITOR.CONDITIONAL')}
          size="sm"
          value={segment.conditional ?? ''}
          onChange={(text) => onPatch(rowKey, { conditional: text.trim() ? text : null })}
          isDisabled={isDisabled}
          maxLength={500}
          placeholder="has_transcript"
        />
        <div className="flex items-end">
          <Switch
            isSelected={segment.cacheable}
            onChange={(cacheable) => onPatch(rowKey, { cacheable })}
            isDisabled={isDisabled}
          >
            {t('EDITOR.CACHEABLE')}
          </Switch>
        </div>
      </div>
      <p className="text-xs text-text-secondary">{t('EDITOR.CACHEABLE_HINT')}</p>

      <div className="flex items-center gap-2 border-t border-border pt-3">
        <Button
          variant="ghost"
          size="sm"
          onPress={() => onMove(rowKey, -1)}
          isDisabled={isDisabled || index === 0}
        >
          {t('EDITOR.MOVE_UP')}
        </Button>
        <Button
          variant="ghost"
          size="sm"
          onPress={() => onMove(rowKey, 1)}
          isDisabled={isDisabled || index === total - 1}
        >
          {t('EDITOR.MOVE_DOWN')}
        </Button>
        <Button
          variant="ghost"
          size="sm"
          className="ml-auto text-status-error-text"
          onPress={() => onRemove(rowKey)}
          isDisabled={isDisabled}
        >
          {t('EDITOR.REMOVE')}
        </Button>
      </div>
    </div>
  );
}

// Entity refs

interface EntityRefsEditorProps {
  entityRefs: EntityRef[];
  onChange: (entityRefs: EntityRef[]) => void;
  isDisabled: boolean;
}

/**
 * Named visual anchors for an `entity_ref` segment.
 *
 * The name is the identifier the template body refers to, which is why an invalid
 * one is flagged inline rather than at save: a typo here renders a segment that
 * anchors nothing, and the failure is otherwise only visible in the compiled IR.
 */
function EntityRefsEditor({ entityRefs, onChange, isDisabled }: EntityRefsEditorProps) {
  const { t } = useI18n('prompts');

  const patch = (index: number, next: Partial<EntityRef>) =>
    onChange(entityRefs.map((ref, i) => (i === index ? { ...ref, ...next } : ref)));

  return (
    <div className="space-y-2 rounded-lg border border-border p-3">
      <div className="flex items-center justify-between">
        <span className="text-xs font-semibold text-text">{t('EDITOR.ENTITY_REFS')}</span>
        <Button
          variant="ghost"
          size="sm"
          isDisabled={isDisabled || entityRefs.length >= MAX_ENTITY_REFS_PER_SEGMENT}
          onPress={() =>
            onChange([
              ...entityRefs,
              { name: '', mediaType: 'image', mediaUrl: '', description: '' },
            ])
          }
        >
          {t('EDITOR.ADD_ENTITY_REF')}
        </Button>
      </div>

      {entityRefs.length === 0 ? (
        <p className="text-xs text-text-secondary">{t('EDITOR.NO_ENTITY_REFS')}</p>
      ) : (
        entityRefs.map((ref, index) => {
          const nameInvalid = ref.name.length > 0 && !ENTITY_NAME_PATTERN.test(ref.name);
          return (
            // Index keys are safe here: rows are only appended and removed from
            // the end of a short list, and every field is a controlled value
            // derived from props rather than local state.
            <div key={`entity-${index}`} className="space-y-2 border-t border-border pt-2">
              <div className="grid gap-2 sm:grid-cols-2">
                <Input
                  label={t('EDITOR.ENTITY_NAME')}
                  size="sm"
                  value={ref.name}
                  onChange={(name) => patch(index, { name })}
                  isDisabled={isDisabled}
                  maxLength={64}
                  placeholder="hero_shot"
                />
                <Input
                  label={t('EDITOR.ENTITY_MEDIA_URL')}
                  size="sm"
                  value={ref.mediaUrl}
                  onChange={(mediaUrl) => patch(index, { mediaUrl })}
                  isDisabled={isDisabled}
                  maxLength={2000}
                />
              </div>
              <Input
                label={t('EDITOR.ENTITY_DESCRIPTION')}
                size="sm"
                value={ref.description}
                onChange={(description) => patch(index, { description })}
                isDisabled={isDisabled}
                maxLength={500}
              />
              {nameInvalid ? (
                <p className="text-xs text-status-error-text">{t('EDITOR.ENTITY_NAME_INVALID')}</p>
              ) : null}
              <Button
                variant="ghost"
                size="sm"
                className="text-status-error-text"
                onPress={() => onChange(entityRefs.filter((_, i) => i !== index))}
                isDisabled={isDisabled}
              >
                {t('EDITOR.REMOVE')}
              </Button>
            </div>
          );
        })
      )}
    </div>
  );
}

// Helpers

/**
 * Segment IDs that appear more than once.
 *
 * Uniqueness is enforced server-side, but a duplicate is the kind of mistake that
 * is obvious next to the offending rows and cryptic in a save-time error list.
 * Empty IDs are excluded — the backend defaults those, so they are not conflicts.
 */
function findDuplicateSegmentIds(segments: readonly Keyed<PromptSegment>[]): Set<string> {
  const seen = new Set<string>();
  const duplicates = new Set<string>();
  for (const { value } of segments) {
    const id = value.segmentId;
    if (!id) continue;
    if (seen.has(id)) duplicates.add(id);
    seen.add(id);
  }
  return duplicates;
}
