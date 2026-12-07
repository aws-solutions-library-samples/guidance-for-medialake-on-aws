/**
 * Draft editor tab — author the working copy, validate it, preview the IR, publish.
 *
 * The panels follow the v2 content model rather than a chat transcript: authored
 * facets, ordered segments, slots and template variables as two separate lists, the
 * output contract, and the invocation context. Each panel enforces the structural
 * rules its own section of `domain/validation.py` checks, so a save failure is the
 * exception rather than the feedback loop.
 *
 * Saving uses optimistic locking via `If-Unmodified-Since-Version`; a 409 means
 * someone else moved the draft, which is reported rather than silently overwritten.
 */

import { useEffect, useMemo, useState } from 'react';
import { GitCommitVertical, RotateCcw, Save } from 'lucide-react';
import { useI18n } from '@/i18n';
import { Button, Chip, Spinner, Surface, toast } from '@/shared/components/ui/primitives';
import { useDraft, usePublishVersion, useSaveDraft, useValidateDraft } from '../api';
import { usePromptPermissions } from '../hooks/usePromptPermissions';
import { useDraftDirtyGuard } from '../hooks/useDraftDirtyGuard';
import type { DraftValidation, ModalityIo, PromptCategory, ValidationIssue } from '../types';
import {
  appendRow,
  blankSegment,
  blankSlot,
  blankTemplateVariable,
  moveRow,
  patchAt,
  removeAt,
  toDraftContent,
  toEditorState,
  type EditorInvocationContext,
  type EditorOutputContract,
  type EditorState,
} from '../utils/editorModel';
import { collectSlotReferences } from '../utils/slotRefs';
import { FacetsEditor } from './FacetsEditor';
import { InvocationContextEditor } from './InvocationContextEditor';
import { IrPreview } from './IrPreview';
import { OutputContractEditor } from './OutputContractEditor';
import { SegmentDefinitionsSection } from './SegmentDefinitionsSection';
import { PublishVersionDialog } from './PublishVersionDialog';
import { SegmentsEditor } from './SegmentsEditor';
import { SlotsEditor } from './SlotsEditor';
import { TemplateVariablesEditor } from './TemplateVariablesEditor';

interface DraftEditorTabProps {
  promptId: string;
}

export function DraftEditorTab({ promptId }: DraftEditorTabProps) {
  const { t } = useI18n('prompts');
  const { canEdit, canExecute, canPublish } = usePromptPermissions();
  const { data: draft, isLoading, refetch } = useDraft(promptId);
  const saveMutation = useSaveDraft(promptId);
  const validateMutation = useValidateDraft(promptId);
  const publishMutation = usePublishVersion(promptId);

  const [state, setState] = useState<EditorState>(() => toEditorState(undefined));
  const [dirty, setDirty] = useState(false);
  // Block Back/route changes/tab close while there are unsaved edits.
  useDraftDirtyGuard(dirty);
  const [validation, setValidation] = useState<DraftValidation | null>(null);
  const [showPublish, setShowPublish] = useState(false);
  /**
   * Field keys whose JSON text is currently unparseable.
   *
   * Saving with one of these outstanding would write `null` over an author's
   * half-typed schema, so the save button waits instead. Keyed by field so two bad
   * schemas in different segments do not mask each other's recovery.
   */
  const [invalidJson, setInvalidJson] = useState<Set<string>>(new Set());

  // Re-seed from the server draft whenever its version changes: initial load, a
  // successful save (which returns the canonical draft), or an explicit reload.
  useEffect(() => {
    if (!draft) return;
    setState(toEditorState(draft));
    setDirty(false);
    setValidation(null);
    setInvalidJson(new Set());
    // Keyed on `updatedAt` alone — a background refetch that returns identical
    // content must not discard in-progress edits.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [draft?.updatedAt]);

  const referencedSlots = useMemo(
    () => collectSlotReferences(state.segments.map((row) => row.value)),
    [state.segments]
  );

  /** Every state mutation goes through here so `dirty` cannot drift from the edits. */
  const update = (mutate: (previous: EditorState) => EditorState) => {
    setState(mutate);
    setDirty(true);
  };

  const handleJsonValidity = (fieldKey: string, isValid: boolean) => {
    setInvalidJson((previous) => {
      const next = new Set(previous);
      if (isValid) next.delete(fieldKey);
      else next.add(fieldKey);
      return next;
    });
    if (isValid) setDirty(true);
  };

  const handleSave = () => {
    saveMutation.mutate(
      { content: toDraftContent(state), expectedUpdatedAt: draft?.updatedAt },
      {
        onSuccess: (result) => {
          setValidation(result.validation);
          setDirty(false);
          toast.success(t('TOAST.DRAFT_SAVED'));
        },
        onError: (error) => {
          const status = (error as { status?: number }).status;
          toast.error(status === 409 ? t('TOAST.DRAFT_CONFLICT') : t('TOAST.DRAFT_SAVE_FAILED'));
        },
      }
    );
  };

  const handleReload = () => {
    void refetch();
    if (draft) {
      setState(toEditorState(draft));
      setDirty(false);
      setInvalidJson(new Set());
    }
  };

  const handlePublish = (releaseNotes: string) => {
    publishMutation.mutate(releaseNotes, {
      onSuccess: () => {
        setShowPublish(false);
        toast.success(t('TOAST.VERSION_PUBLISHED'));
      },
      onError: () => toast.error(t('TOAST.VERSION_PUBLISH_FAILED')),
    });
  };

  if (isLoading) {
    return (
      <div className="flex justify-center py-12">
        <Spinner size="lg" />
      </div>
    );
  }

  const hasInvalidJson = invalidJson.size > 0;

  return (
    <div className="space-y-6 pt-4">
      {/* --- toolbar -------------------------------------------------------- */}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex items-center gap-2">
          <p className="text-sm text-text-secondary">{t('DRAFT.SUBTITLE')}</p>
          {dirty ? (
            <Chip size="sm" className="bg-status-warning-bg text-status-warning-text">
              {t('DRAFT.UNSAVED')}
            </Chip>
          ) : null}
          {hasInvalidJson ? (
            <Chip size="sm" className="bg-status-error-bg text-status-error-text">
              {t('DRAFT.INVALID_JSON_BLOCKS_SAVE')}
            </Chip>
          ) : null}
        </div>
        <div className="flex items-center gap-2">
          <Button
            variant="ghost"
            size="sm"
            onPress={handleReload}
            isDisabled={!dirty || saveMutation.isPending}
          >
            <RotateCcw className="mr-1 h-4 w-4" />
            {t('DRAFT.RELOAD')}
          </Button>
          <Button
            variant="secondary"
            size="sm"
            onPress={() =>
              validateMutation.mutate(undefined, {
                onSuccess: (result) => setValidation(result),
                // Without this a failed validate looks identical to "no issues".
                onError: () => toast.error(t('TOAST.VALIDATE_FAILED')),
              })
            }
            isDisabled={!canEdit || validateMutation.isPending}
            isPending={validateMutation.isPending}
          >
            {t('VALIDATION.VALIDATE')}
          </Button>
          {canEdit ? (
            <Button
              variant="primary"
              size="sm"
              onPress={handleSave}
              isDisabled={!dirty || hasInvalidJson || saveMutation.isPending}
              isPending={saveMutation.isPending}
            >
              <Save className="mr-1 h-4 w-4" />
              {t('DRAFT.SAVE')}
            </Button>
          ) : null}
          {canPublish ? (
            <Button
              variant="secondary"
              size="sm"
              onPress={() => setShowPublish(true)}
              isDisabled={dirty || publishMutation.isPending}
            >
              <GitCommitVertical className="mr-1 h-4 w-4" />
              {t('VERSIONS.PUBLISH')}
            </Button>
          ) : null}
        </div>
      </div>

      {/* --- facets + validation ------------------------------------------- */}
      <div className="grid grid-cols-1 gap-6 lg:grid-cols-2">
        <Surface variant="card" className="p-5">
          <FacetsEditor
            category={state.category}
            modalityIo={state.modalityIo}
            // Derived server-side; the draft response carries the last computed set,
            // so it lags by one save rather than being recomputed in the browser.
            capabilityRequirements={
              draft?.capabilityRequirements ?? {
                needsRoles: false,
                needsToolUse: false,
                needsMultimodal: false,
                needsStreaming: false,
                needsJsonOutput: false,
                needsTimeBasedSegmentation: false,
                needsEntityAnchor: false,
              }
            }
            onCategoryChange={(category: PromptCategory) =>
              update((previous) => ({ ...previous, category }))
            }
            onModalityIoChange={(modalityIo: ModalityIo) =>
              update((previous) => ({ ...previous, modalityIo }))
            }
            isDisabled={!canEdit}
          />
        </Surface>

        <Surface variant="card" className="p-5">
          <ValidationPanel validation={validation} />
        </Surface>
      </div>

      {/* --- segments ------------------------------------------------------- */}
      <Surface variant="card" className="p-5">
        <SegmentsEditor
          segments={state.segments}
          isDisabled={!canEdit}
          onPatch={(key, patch) =>
            update((previous) => ({
              ...previous,
              segments: patchAt(previous.segments, key, patch),
            }))
          }
          onRemove={(key) =>
            update((previous) => ({ ...previous, segments: removeAt(previous.segments, key) }))
          }
          onMove={(key, delta) =>
            update((previous) => ({
              ...previous,
              segments: moveRow(previous.segments, key, delta),
            }))
          }
          onAdd={() =>
            update((previous) => ({
              ...previous,
              segments: appendRow(previous.segments, blankSegment(previous.segments.length), 'seg'),
            }))
          }
          onJsonValidityChange={handleJsonValidity}
        />
      </Surface>

      {/* --- segment definitions (Pegasus time-coded segmentation) ---------- */}
      {state.modalityIo.output.includes('timecoded_segments') ? (
        <Surface variant="card" className="p-5">
          <SegmentDefinitionsSection
            contract={state.outputContract}
            isDisabled={!canEdit}
            onChange={(outputContract: EditorOutputContract | null) =>
              update((previous) => ({ ...previous, outputContract }))
            }
            onJsonValidityChange={handleJsonValidity}
          />
        </Surface>
      ) : null}

      {/* --- slots and template variables (separate) ------------------- */}
      <div className="grid grid-cols-1 gap-6 xl:grid-cols-2">
        <Surface variant="card" className="p-5">
          <SlotsEditor
            slots={state.slots}
            referencedNames={referencedSlots}
            isDisabled={!canEdit}
            onPatch={(key, patch) =>
              update((previous) => ({ ...previous, slots: patchAt(previous.slots, key, patch) }))
            }
            onRemove={(key) =>
              update((previous) => ({ ...previous, slots: removeAt(previous.slots, key) }))
            }
            onAdd={() =>
              update((previous) => ({
                ...previous,
                slots: appendRow(previous.slots, blankSlot(), 'slot'),
              }))
            }
          />
        </Surface>

        <Surface variant="card" className="p-5">
          <TemplateVariablesEditor
            templateVariables={state.templateVariables}
            isDisabled={!canEdit}
            onPatch={(key, patch) =>
              update((previous) => ({
                ...previous,
                templateVariables: patchAt(previous.templateVariables, key, patch),
              }))
            }
            onRemove={(key) =>
              update((previous) => ({
                ...previous,
                templateVariables: removeAt(previous.templateVariables, key),
              }))
            }
            onAdd={() =>
              update((previous) => ({
                ...previous,
                templateVariables: appendRow(
                  previous.templateVariables,
                  blankTemplateVariable(),
                  'tvar'
                ),
              }))
            }
          />
        </Surface>
      </div>

      {/* --- output contract + invocation context --------------------------- */}
      <div className="grid grid-cols-1 gap-6 xl:grid-cols-2">
        <Surface variant="card" className="p-5">
          <OutputContractEditor
            contract={state.outputContract}
            isDisabled={!canEdit}
            onChange={(outputContract: EditorOutputContract | null) =>
              update((previous) => ({ ...previous, outputContract }))
            }
            onJsonValidityChange={handleJsonValidity}
          />
        </Surface>

        <Surface variant="card" className="p-5">
          <InvocationContextEditor
            invocationContext={state.invocationContext}
            isDisabled={!canEdit}
            onChange={(invocationContext: EditorInvocationContext) =>
              update((previous) => ({ ...previous, invocationContext }))
            }
            onJsonValidityChange={handleJsonValidity}
          />
        </Surface>
      </div>

      <IrPreview promptId={promptId} canExecute={canExecute} />

      {showPublish ? (
        <PublishVersionDialog
          isPending={publishMutation.isPending}
          onClose={() => setShowPublish(false)}
          onConfirm={handlePublish}
        />
      ) : null}
    </div>
  );
}

// Validation panel

/**
 * Errors and warnings from the last save or explicit validate.
 *
 * Issues carry a `segmentId` in v2, which is more useful than the old line/column
 * pair — the content is a segment list, not one text blob, so naming the segment
 * points at the panel the author has to open.
 */
function ValidationPanel({ validation }: { validation: DraftValidation | null }) {
  const { t } = useI18n('prompts');

  return (
    <div className="space-y-3">
      <div className="flex items-center gap-2">
        <h3 className="text-sm font-semibold text-text">{t('VALIDATION.TITLE')}</h3>
        {validation ? (
          <Chip
            size="sm"
            className={
              validation.valid
                ? 'bg-status-success-bg text-status-success-text'
                : 'bg-status-error-bg text-status-error-text'
            }
          >
            {validation.valid ? t('VALIDATION.VALID') : t('VALIDATION.INVALID')}
          </Chip>
        ) : null}
      </div>

      {!validation ? (
        <p className="text-sm text-text-secondary">{t('VALIDATION.NOT_RUN')}</p>
      ) : validation.errors.length === 0 && validation.warnings.length === 0 ? (
        <p className="text-sm text-text-secondary">{t('VALIDATION.NO_ISSUES')}</p>
      ) : (
        <div className="space-y-3">
          {validation.errors.length > 0 ? (
            <IssueList
              title={t('VALIDATION.ERRORS')}
              titleClassName="text-status-error-text"
              issues={validation.errors}
            />
          ) : null}
          {validation.warnings.length > 0 ? (
            <IssueList
              title={t('VALIDATION.WARNINGS')}
              titleClassName="text-status-warning-text"
              issues={validation.warnings}
            />
          ) : null}
        </div>
      )}
    </div>
  );
}

interface IssueListProps {
  title: string;
  titleClassName: string;
  issues: ValidationIssue[];
}

function IssueList({ title, titleClassName, issues }: IssueListProps) {
  const { t } = useI18n('prompts');

  return (
    <div>
      <p className={`text-xs font-semibold ${titleClassName}`}>{title}</p>
      <ul className="mt-1 space-y-1">
        {issues.map((issue, index) => (
          <li key={`${issue.code}-${index}`} className="text-sm text-text">
            {issue.message}
            {issue.segmentId ? (
              <span className="ml-1 text-xs text-text-secondary">
                {t('VALIDATION.IN_SEGMENT', { segmentId: issue.segmentId })}
              </span>
            ) : issue.field ? (
              <span className="ml-1 text-xs text-text-secondary">
                {t('VALIDATION.IN_FIELD', { field: issue.field })}
              </span>
            ) : null}
          </li>
        ))}
      </ul>
    </div>
  );
}
