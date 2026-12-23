/**
 * The block's one draft: edit, save, publish or drop.
 *
 * A block has at most one draft. It starts as a copy of the newest live version (or empty on
 * a block never published). The person edits it here and saves it (`PUT .../draft` under
 * `If-Match`); publishing first asks the server for its preview, so the bump, the changes and
 * what depends on the block are read before anything is written. The server refuses a draft
 * that changes nothing (`SCHEMA-072`), a change the bump table does not name (`SCHEMA-071`)
 * and a field whose type changed (`SCHEMA-065`); its text is shown as sent.
 *
 * What is editable depends on the block:
 * * every block: fields (added from the catalog, under a per-block name), required or optional,
 *   an enum member's allowed values, open or closed;
 * * a per-file block: the raw tag each field is read from (`sourceTag`, a patch);
 * * an entity or collection block: the key rule (a major);
 * * a segment block: its granularity (a major);
 * * a relationship block: the relationship rules (endpoints, cardinality).
 */

import { Suspense, lazy, useEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import { Trash2 } from 'lucide-react';

import { useI18n } from '@/i18n';
import {
  Button,
  Checkbox,
  Input,
  NumberField,
  Segment,
  SegmentedGroup,
  Select,
  SelectItem,
  Spinner,
  Surface,
  Switch,
  ignoreCleared,
  toast,
} from '@/shared/components/ui/primitives';
import type { FieldShow } from '@/features/asset-detail/components/panels/asset-metadata/metadata-model';

import {
  schemaErrorMessage,
  schemaErrorStatus,
  useCreateBlockDraft,
  useDropBlockDraft,
  usePreviewBlockDraft,
  usePublishBlockDraft,
  useReplaceBlockDraft,
  useSchemaFieldsInfinite,
  useUpdateSchemaBlock,
} from '../api';
import {
  REFERENCE_NAME_PATTERN,
  displayGroups,
  displaySettings,
  hasKeyRule,
  moveField,
  setFieldJob,
  setFieldShow,
  showOfGroups,
  suggestReferenceName,
  type DisplayPatch,
} from '../domain';
import type { BlockVersion, PublishPlan, SchemaBlock, SchemaField } from '../types';
import {
  parseValues,
  toDraftContent,
  toEditable,
  type EditableDraft,
  type EditableReference,
} from './draft-content';
import { JobPick } from './JobPick';
import { PublishDialog } from './PublishDialog';
import { RelationshipForm } from './RelationshipForm';

// The drag list is a lazy chunk: `@dnd-kit` stays out of the base bundle and loads only for a
// person who can reorder.
const FieldDisplayList = lazy(() => import('./FieldDisplayList'));

const ROW_CLASS = 'flex flex-wrap items-start gap-3 rounded-lg border border-border px-3 py-2';

interface DraftEditorProps {
  block: SchemaBlock;
  draft: BlockVersion | null;
  /** The newest live version, shown read-only when there is no draft. */
  live: BlockVersion | null;
  /** May start, edit, save and drop the draft. */
  canEdit: boolean;
  canPublish: boolean;
  /**
   * May change the block's display settings (the switch per field). Separate from `canEdit`:
   * the settings are saved at once, with no draft, so a block with no draft still has them.
   */
  canChangeDisplay?: boolean;
  /**
   * Draw a grip on each saved row. A reader has none; a person who may update blocks but not
   * this one (a tenant on a platform block) sees it disabled, with the reason. Defaults to
   * `canChangeDisplay`.
   */
  showGrip?: boolean;
  /** Why the display settings are read-only, shown beside them when `canChangeDisplay` is off. */
  displayLockedReason?: string | null;
}

export function DraftEditor({
  block,
  draft,
  live,
  canEdit,
  canPublish,
  canChangeDisplay = false,
  showGrip = canChangeDisplay,
  displayLockedReason = null,
}: DraftEditorProps) {
  const { t } = useI18n(['schema', 'common']);
  const segment = block.plane === 'segment';
  const relationship = block.scope === 'relationship';
  const perFile = block.scope === 'representation';
  const keyed = hasKeyRule(block.scope);

  const [state, setState] = useState<EditableDraft>(() =>
    toEditable(draft ?? live, { segment, relationship })
  );
  const [dirty, setDirty] = useState(false);
  const [plan, setPlan] = useState<PublishPlan | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [publishError, setPublishError] = useState<string | null>(null);

  const create = useCreateBlockDraft(block.blockId);
  const save = useReplaceBlockDraft(block.blockId);
  const drop = useDropBlockDraft(block.blockId);
  const preview = usePreviewBlockDraft(block.blockId);
  const publish = usePublishBlockDraft(block.blockId);

  const fieldsQuery = useSchemaFieldsInfinite({ pageSize: 200 });
  // The catalog is paged and the picker offers any field, so every page is loaded. Reading
  // only the first page hid every field past it from the picker.
  const { hasNextPage, isFetchingNextPage, fetchNextPage } = fieldsQuery;
  useEffect(() => {
    if (hasNextPage && !isFetchingNextPage) void fetchNextPage();
  }, [hasNextPage, isFetchingNextPage, fetchNextPage]);
  const catalog = useMemo<SchemaField[]>(
    () => fieldsQuery.data?.pages.flatMap((page) => page.data.items) ?? [],
    [fieldsQuery.data]
  );
  // A version carries the fields it pinned (`fieldSnapshot`), so its own rows are named from
  // it and never wait on the catalog. A field past the loaded catalog pages used to show its
  // raw id and no type. The catalog fills in a field added to the draft since.
  const byId = useMemo(() => {
    const map = new Map<string, SchemaField>();
    for (const field of (draft ?? live)?.fieldSnapshot ?? []) map.set(field.fieldId, field);
    for (const field of catalog) map.set(field.fieldId, field);
    return map;
  }, [catalog, draft, live]);

  const editable = Boolean(draft) && canEdit;
  const acceptsVersions = block.status === 'active' && !block.supersededBy;

  const update = (patch: Partial<EditableDraft>) => {
    setState((previous) => ({ ...previous, ...patch }));
    setDirty(true);
  };
  const updateReference = (fieldId: string, patch: Partial<EditableReference>) =>
    update({
      references: state.references.map((r) => (r.fieldId === fieldId ? { ...r, ...patch } : r)),
    });

  const available = catalog.filter(
    (field) => !state.references.some((reference) => reference.fieldId === field.fieldId)
  );

  const namesValid = state.references.every((r) => REFERENCE_NAME_PATTERN.test(r.name));
  const namesUnique = new Set(state.references.map((r) => r.name)).size === state.references.length;
  const vocabulariesUnique = state.references.every((r) => {
    const values = parseValues(r.allowedValues);
    return new Set(values).size === values.length;
  });
  const valid = state.references.length > 0 && namesValid && namesUnique && vocabulariesUnique;

  const fail = (fallback: string) => (failure: unknown) => {
    const message = schemaErrorMessage(failure, t(fallback));
    setError(message);
    toast.error(message);
  };

  const startDraft = () => {
    setError(null);
    create.mutate(undefined, {
      onSuccess: () => toast.success(t('MAJORS.CREATED')),
      onError: fail('MAJORS.CREATE_FAILED'),
    });
  };

  const saveDraft = async (): Promise<boolean> => {
    setError(null);
    try {
      await save.mutateAsync(toDraftContent(state, perFile));
      setDirty(false);
      return true;
    } catch (failure) {
      fail('MAJORS.SAVE_FAILED')(failure);
      return false;
    }
  };

  const startPublish = async () => {
    if (dirty && !(await saveDraft())) return;
    setPublishError(null);
    preview.mutate(undefined, {
      onSuccess: (result) => setPlan(result),
      onError: fail('MAJORS.PUBLISH_FAILED'),
    });
  };

  const confirmPublish = () => {
    publish.mutate(undefined, {
      onSuccess: (published) => {
        setPlan(null);
        toast.success(t('MAJORS.PUBLISH_OK', { version: published.version.version }));
      },
      onError: (failure) =>
        setPublishError(schemaErrorMessage(failure, t('MAJORS.PUBLISH_FAILED'))),
    });
  };

  const dropDraft = () => {
    setError(null);
    drop.mutate(undefined, {
      onSuccess: () => toast.success(t('MAJORS.DROP_DRAFT_OK')),
      onError: fail('MAJORS.DROP_DRAFT_FAILED'),
    });
  };

  const busy =
    create.isPending || save.isPending || drop.isPending || preview.isPending || publish.isPending;

  // Which fields a card shows is the block's own setting, saved at once with the block's ETag.
  // It never touches the draft: it does not mark it dirty and a version does not keep it.
  const updateBlock = useUpdateSchemaBlock();
  const [savingName, setSavingName] = useState<string | null>(null);
  const [displayError, setDisplayError] = useState<string | null>(null);
  // What the screen shows after a change and before the block is read again, so a row moves at
  // once and moves back when the save fails. It is tied to the presentation it was made
  // against: a new read of the block replaces that object, which retires the view.
  const [pending, setPending] = useState<{
    patch: DisplayPatch;
    base: SchemaBlock['presentation'];
  } | null>(null);
  const pendingDisplay = pending && pending.base === block.presentation ? pending.patch : null;

  // The names the server knows: the saved draft, else the live version. A field added to the
  // draft and not yet saved has no name there, so it has no switch yet.
  const savedReferences = (draft ?? live)?.fields ?? [];
  const savedNameById = new Map(
    savedReferences.map((reference) => [reference.fieldId, reference.name])
  );
  const fieldDisplay = pendingDisplay
    ? pendingDisplay.fieldDisplay
    : displaySettings(block.presentation).fieldDisplay;
  const groups = displayGroups(
    savedReferences.map((reference) => reference.name),
    fieldDisplay
  );
  const referenceBySavedName = new Map(
    state.references.flatMap((reference) => {
      const name = savedNameById.get(reference.fieldId);
      return name === undefined ? [] : [[name, reference] as const];
    })
  );
  const unsavedReferences = state.references.filter(
    (reference) => !savedNameById.has(reference.fieldId)
  );

  const saveDisplay = async (patch: DisplayPatch, name: string) => {
    setDisplayError(null);
    setSavingName(name);
    setPending({ patch, base: block.presentation });
    try {
      await updateBlock.mutateAsync({ blockId: block.blockId, presentation: patch });
    } catch (failure) {
      setPending(null);
      const message =
        schemaErrorStatus(failure) === 412
          ? t('DISPLAY.STALE')
          : schemaErrorMessage(failure, t('DISPLAY.SAVE_FAILED'));
      setDisplayError(message);
      toast.error(message);
    } finally {
      setSavingName(null);
    }
  };

  const displayDisabled = !canChangeDisplay || savingName !== null;

  // A pick moves its row to another group, which mounts the row again. The keyboard stays on
  // the pick it just changed: the checked radio of that field is focused after the move.
  const focusPick = useRef<string | null>(null);
  useEffect(() => {
    const name = focusPick.current;
    // While the save is in flight the picks are disabled and cannot take focus: wait for it.
    if (name === null || savingName !== null) return;
    focusPick.current = null;
    document
      .querySelector<HTMLInputElement>(`[data-testid="display-pick-${name}"] input:checked`)
      ?.focus();
  });

  /** One field's row: its name, type, reference name, `Required`, its three-way pick, remove. */
  const renderRow = (reference: EditableReference, savedName: string | null): ReactNode => {
    const field = byId.get(reference.fieldId);
    const nameInvalid = !REFERENCE_NAME_PATTERN.test(reference.name);
    return (
      <>
        <div className="min-w-0 flex-1">
          <p className="truncate text-sm font-medium text-text">
            {field?.displayName || reference.fieldId}
          </p>
          <p className="truncate font-mono text-[11px] text-text-secondary">
            {field?.type ?? '—'} · {reference.fieldId}
          </p>
        </div>
        <div className="w-48 space-y-2">
          <Input
            aria-label={t('MAJORS.REFERENCE_NAME_FOR', {
              field: field?.displayName || reference.fieldId,
            })}
            placeholder={t('MAJORS.REFERENCE_NAME')}
            value={reference.name}
            isDisabled={!editable}
            onChange={(value) => updateReference(reference.fieldId, { name: value })}
          />
          {nameInvalid && <p className="text-[11px] text-danger">{t('MAJORS.NAME_INVALID')}</p>}
          {field?.type === 'enum' && (
            <Input
              aria-label={t('MAJORS.ALLOWED_VALUES')}
              placeholder={t('MAJORS.ALLOWED_VALUES')}
              value={reference.allowedValues}
              isDisabled={!editable}
              onChange={(value) => updateReference(reference.fieldId, { allowedValues: value })}
            />
          )}
          {perFile && (
            <Input
              aria-label={t('DRAFT.SOURCE_TAG')}
              placeholder={t('DRAFT.SOURCE_TAG_PLACEHOLDER')}
              value={reference.sourceTag}
              isDisabled={!editable}
              onChange={(value) => updateReference(reference.fieldId, { sourceTag: value })}
            />
          )}
        </div>
        <div className="space-y-1 pt-2">
          <Checkbox
            isSelected={reference.required}
            isDisabled={!editable}
            onChange={(value) => updateReference(reference.fieldId, { required: value })}
          >
            {t('MAJORS.REQUIRED')}
          </Checkbox>
          {savedName !== null && (
            <div className="flex items-center gap-2">
              <SegmentedGroup
                aria-label={t('DISPLAY.PICK_FOR', { field: savedName })}
                data-testid={`display-pick-${savedName}`}
                value={showOfGroups(groups, savedName)}
                isDisabled={displayDisabled}
                onChange={(show) => {
                  focusPick.current = savedName;
                  void saveDisplay(setFieldShow(groups, savedName, show as FieldShow), savedName);
                }}
              >
                <Segment value="card" className="px-2 py-0.5 text-xs">
                  {t('DISPLAY.PICK_CARD')}
                </Segment>
                <Segment value="more" className="px-2 py-0.5 text-xs">
                  {t('DISPLAY.PICK_MORE')}
                </Segment>
                <Segment value="hidden" className="px-2 py-0.5 text-xs">
                  {t('DISPLAY.PICK_HIDDEN')}
                </Segment>
              </SegmentedGroup>
              {savingName === savedName && <Spinner size="sm" aria-label={t('COMMON.SAVING')} />}
            </div>
          )}
          {savedName !== null && (
            <JobPick
              name={savedName}
              type={field?.type}
              scope={block.scope}
              plane={block.plane}
              job={groups.jobs[savedName] ?? null}
              isDisabled={savingName !== null}
              canChange={canChangeDisplay}
              hidden={groups.hidden.includes(savedName)}
              onChange={(job) => void saveDisplay(setFieldJob(groups, savedName, job), savedName)}
            />
          )}
          {savedName !== null && reference.required && groups.hidden.includes(savedName) && (
            <p
              className="text-[11px] text-warning"
              role="status"
              data-testid={`display-required-hidden-${savedName}`}
            >
              {t('DISPLAY.REQUIRED_HIDDEN')}
            </p>
          )}
        </div>
        {editable && (
          <Button
            variant="ghost"
            size="sm"
            onPress={() =>
              update({
                references: state.references.filter((r) => r.fieldId !== reference.fieldId),
              })
            }
            aria-label={t('MAJORS.REMOVE_REFERENCE_NAMED', { name: reference.name })}
          >
            <Trash2 className="h-4 w-4" aria-hidden="true" />
          </Button>
        )}
      </>
    );
  };

  return (
    <section className="space-y-4" aria-label={t('DRAFT.TITLE')}>
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h3 className="text-sm font-semibold text-text">
            {draft
              ? t('DRAFT.EDITING', { base: draft.baseVersion ?? t('DRAFT.NO_BASE') })
              : live
                ? t('DRAFT.LIVE', { version: live.version ?? '' })
                : t('DRAFT.NOTHING_YET')}
          </h3>
          <p className="text-xs text-text-secondary">{t('DRAFT.HINT')}</p>
        </div>
        <div className="flex flex-wrap gap-2">
          {!draft && canEdit && (
            <Button
              variant="primary"
              size="sm"
              onPress={startDraft}
              isDisabled={busy || !acceptsVersions}
            >
              {t('DRAFT.START')}
            </Button>
          )}
          {editable && (
            <>
              <Button variant="ghost" size="sm" onPress={dropDraft} isDisabled={busy}>
                {t('MAJORS.DROP_DRAFT')}
              </Button>
              <Button
                variant="secondary"
                size="sm"
                onPress={() => void saveDraft()}
                isDisabled={busy || !dirty || !valid}
              >
                {save.isPending ? t('COMMON.SAVING') : t('DRAFT.SAVE')}
              </Button>
              {canPublish && (
                <Button
                  variant="primary"
                  size="sm"
                  onPress={() => void startPublish()}
                  isDisabled={busy || !valid}
                >
                  {t('MAJORS.PUBLISH')}
                </Button>
              )}
            </>
          )}
        </div>
      </div>

      {!draft && canEdit && !acceptsVersions && (
        <p className="text-xs text-text-secondary">{t('DRAFT.NO_NEW_VERSIONS')}</p>
      )}

      {error && (
        <p className="rounded-md bg-danger/10 px-3 py-2 text-sm text-danger" role="alert">
          {error}
        </p>
      )}

      <Surface variant="card" className="space-y-4 p-4">
        {editable && (
          <Select
            label={t('MAJORS.ADD_FIELD')}
            items={available.map((field) => ({
              id: field.fieldId,
              label: `${field.displayName || field.fieldId} · ${field.type}`,
            }))}
            selectedKey={null}
            placeholder={t('MAJORS.ADD_FIELD_PLACEHOLDER')}
            onSelectionChange={ignoreCleared((key) => {
              const field = byId.get(String(key));
              if (!field) return;
              update({
                references: [
                  ...state.references,
                  {
                    fieldId: field.fieldId,
                    name: suggestReferenceName(field.displayName),
                    required: false,
                    allowedValues: '',
                    sourceTag: '',
                    otherTightenings: {},
                  },
                ],
              });
            })}
          >
            {(item) => <SelectItem id={item.id}>{item.label}</SelectItem>}
          </Select>
        )}

        {state.references.length === 0 ? (
          <p className="rounded-lg border border-dashed border-border px-3 py-6 text-center text-sm text-text-secondary">
            {t('MAJORS.NO_REFERENCES')}
          </p>
        ) : (
          <div className="space-y-3" role="group" aria-label={t('DRAFT.FIELDS')}>
            <div className="space-y-1">
              <p className="text-xs text-text-secondary" data-testid="display-count">
                {t('DISPLAY.COUNT', {
                  shown: groups.shown.length,
                  more: groups.more.length,
                  hidden: groups.hidden.length,
                })}
              </p>
              <p className="text-xs text-text-secondary" data-testid="display-note">
                {t('DISPLAY.NOT_SECURITY')}
              </p>
              {!canChangeDisplay && displayLockedReason && (
                <p className="text-xs text-text-secondary" data-testid="display-locked">
                  {displayLockedReason}
                </p>
              )}
              {displayError && (
                <p className="text-xs text-danger" role="alert" data-testid="display-error">
                  {displayError}
                </p>
              )}
            </div>
            {(
              [
                ['shown', t('DISPLAY.GROUP_SHOWN')],
                ['more', t('DISPLAY.GROUP_MORE')],
                ['hidden', t('DISPLAY.GROUP_HIDDEN')],
              ] as const
            ).map(([group, heading]) => {
              const rows = groups[group].flatMap((name) => {
                const reference = referenceBySavedName.get(name);
                return reference ? [{ reference, savedName: name }] : [];
              });
              const unsaved = group === 'shown' ? unsavedReferences : [];
              if (rows.length === 0 && unsaved.length === 0 && group !== 'shown') return null;
              const staticRows = (list: typeof rows) =>
                list.map(({ reference, savedName }) => (
                  <li key={reference.fieldId} className={ROW_CLASS} data-field={savedName}>
                    {renderRow(reference, savedName)}
                  </li>
                ));
              return (
                <div key={group} className="space-y-2" data-testid={`display-group-${group}`}>
                  <h4 className="text-xs font-semibold uppercase tracking-wide text-text-secondary">
                    {heading}
                  </h4>
                  {/* A hidden row has no grip: its place in the list means nothing. */}
                  {showGrip && group !== 'hidden' && rows.length > 0 ? (
                    <Suspense
                      fallback={
                        <ul className="space-y-2" aria-label={heading}>
                          {staticRows(rows)}
                        </ul>
                      }
                    >
                      <FieldDisplayList
                        label={heading}
                        rowClassName={ROW_CLASS}
                        isDisabled={displayDisabled}
                        disabledReason={displayLockedReason ?? undefined}
                        items={rows.map(({ reference, savedName }) => ({
                          id: savedName,
                          label: savedName,
                          content: renderRow(reference, savedName),
                        }))}
                        onMove={(from, to, name) =>
                          void saveDisplay(moveField(groups, group, from, to), name)
                        }
                      />
                    </Suspense>
                  ) : (
                    rows.length > 0 && (
                      <ul className="space-y-2" aria-label={heading}>
                        {staticRows(rows)}
                      </ul>
                    )
                  )}
                  {unsaved.length > 0 && (
                    <ul className="space-y-2" aria-label={heading} data-testid="display-unsaved">
                      {unsaved.map((reference) => (
                        <li key={reference.fieldId} className={ROW_CLASS}>
                          {renderRow(reference, null)}
                        </li>
                      ))}
                    </ul>
                  )}
                </div>
              );
            })}
          </div>
        )}

        {!namesUnique && <p className="text-xs text-danger">{t('MAJORS.NAMES_NOT_UNIQUE')}</p>}
        {!vocabulariesUnique && (
          <p className="text-xs text-danger">{t('MAJORS.VALUES_NOT_UNIQUE')}</p>
        )}
        {perFile && <p className="text-xs text-text-secondary">{t('DRAFT.SOURCE_TAG_HINT')}</p>}

        <div className="space-y-1">
          <Switch
            isSelected={state.open}
            isDisabled={!editable}
            onChange={(open) => update({ open })}
          >
            {t('DRAFT.OPEN')}
          </Switch>
          <p className="text-xs text-text-secondary">{t('DRAFT.OPEN_HINT')}</p>
        </div>

        {keyed && (
          <div>
            <Input
              label={t('DRAFT.KEY_RULE')}
              placeholder={t('DRAFT.KEY_RULE_PLACEHOLDER')}
              value={state.keyPolicy}
              isDisabled={!editable}
              onChange={(keyPolicy) => update({ keyPolicy })}
            />
            <p className="mt-1 text-xs text-text-secondary">{t('DRAFT.KEY_RULE_HINT')}</p>
          </div>
        )}

        {segment && state.granularity && (
          <fieldset className="space-y-2 rounded-lg border border-border p-3">
            <legend className="px-1 text-sm font-medium text-text">{t('DRAFT.GRANULARITY')}</legend>
            <p className="text-xs text-text-secondary">{t('DRAFT.GRANULARITY_HINT')}</p>
            <Switch
              isSelected={state.granularity.enabled}
              isDisabled={!editable}
              onChange={(enabled) => update({ granularity: { ...state.granularity!, enabled } })}
            >
              {t('DRAFT.GRANULARITY_ENABLED')}
            </Switch>
            {state.granularity.enabled && (
              <div className="grid grid-cols-2 gap-3">
                {(
                  [
                    ['targetDurationMs', 'DRAFT.GRANULARITY_TARGET'],
                    ['minimumDurationMs', 'DRAFT.GRANULARITY_MIN'],
                    ['maximumDurationMs', 'DRAFT.GRANULARITY_MAX'],
                    ['phrasePaddingMs', 'DRAFT.GRANULARITY_PADDING'],
                  ] as const
                ).map(([key, label]) => (
                  <NumberField
                    key={key}
                    label={t(label)}
                    minValue={0}
                    value={Math.round(state.granularity![key] / 1000)}
                    isDisabled={!editable}
                    onChange={(seconds) =>
                      update({
                        granularity: {
                          ...state.granularity!,
                          [key]: Math.max(0, Math.round((seconds || 0) * 1000)),
                        },
                      })
                    }
                  />
                ))}
                <div className="col-span-2">
                  <Input
                    label={t('DRAFT.GRANULARITY_TEXT_FIELDS')}
                    value={state.granularity.textFields.join(', ')}
                    isDisabled={!editable}
                    onChange={(value) =>
                      update({
                        granularity: {
                          ...state.granularity!,
                          textFields: value
                            .split(',')
                            .map((item) => item.trim())
                            .filter(Boolean),
                        },
                      })
                    }
                  />
                </div>
              </div>
            )}
          </fieldset>
        )}

        {relationship && state.relationship && (
          <RelationshipForm
            value={state.relationship}
            isDisabled={!editable}
            onChange={(next) => update({ relationship: next })}
          />
        )}
      </Surface>

      <PublishDialog
        blockId={block.blockId}
        plan={plan}
        isPending={publish.isPending}
        error={publishError}
        onConfirm={confirmPublish}
        onClose={() => setPlan(null)}
      />
    </section>
  );
}
