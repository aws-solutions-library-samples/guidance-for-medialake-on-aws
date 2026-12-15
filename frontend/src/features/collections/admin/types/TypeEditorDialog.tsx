/**
 * Create or edit a collection type. A system type opens read-only. The block binding is picked
 * from the collection-scoped blocks of the Schema service; the actions come from the slot
 * editor. A refusal from the API (a failed block check, an invalid action) is shown as the
 * server wrote it, because it names the failing path.
 */

import { useState } from 'react';
import {
  Button,
  Checkbox,
  Dialog,
  Input,
  Select,
  SelectItem,
  Switch,
  TextArea,
  toast,
} from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import { useSchemaBlocksInfinite } from '@/features/schema/api';
import { useCreateCollectionType, useUpdateCollectionType } from '../../api';
import type { CollectionType, ItemKind } from '../../types';
import { ActionSlotsEditor } from './ActionSlotsEditor';
import {
  emptyForm,
  formFromType,
  ITEM_KINDS,
  toCreateInput,
  toUpdateInput,
  validateForm,
  type TypeFormState,
} from './model';

export interface TypeEditorDialogProps {
  isOpen: boolean;
  onClose: () => void;
  /** Omit to create. */
  type?: CollectionType | null;
}

export function TypeEditorDialog(props: TypeEditorDialogProps) {
  // Remount on open and per type so the form always starts from the record.
  return <TypeEditorBody key={`${props.isOpen}-${props.type?.typeId ?? 'new'}`} {...props} />;
}

function TypeEditorBody({ isOpen, onClose, type = null }: TypeEditorDialogProps) {
  const { t } = useI18n(['collections', 'common']);
  const isEdit = type !== null;
  const readOnly = Boolean(type?.isSystem);
  const [form, setForm] = useState<TypeFormState>(() => (type ? formFromType(type) : emptyForm()));
  const [submitted, setSubmitted] = useState(false);
  const [serverError, setServerError] = useState<string | null>(null);
  const create = useCreateCollectionType();
  const update = useUpdateCollectionType();
  const blocks = useSchemaBlocksInfinite({ scope: ['collection'], pageSize: 100 });
  const blockList = blocks.data?.pages.flatMap((page) => page.data.items) ?? [];

  const validation = validateForm(form, isEdit ? 'edit' : 'create');
  const isPending = create.isPending || update.isPending;
  const set = (changes: Partial<TypeFormState>) =>
    setForm((current) => ({ ...current, ...changes }));

  const selectedBlock = blockList.find((block) => block.namespace === form.blockNamespace);
  const latest =
    selectedBlock?.resolvableMajor ?? selectedBlock?.latestMajor ?? form.blockMajor ?? 1;
  const majors = Array.from({ length: Math.max(latest, form.blockMajor ?? 0) }, (_, i) => i + 1);

  const problem = (key: string) =>
    submitted && validation.problems.includes(key as never) ? (
      <p role="alert" className="mt-1 text-xs text-[var(--tier-danger-ink)]">
        {t(`collections:TYPES_ADMIN.ERRORS.${key}`)}
      </p>
    ) : null;

  const submit = () => {
    setSubmitted(true);
    setServerError(null);
    if (!validation.isValid || readOnly) return;
    const done = {
      onSuccess: () => {
        toast.success(t('collections:TYPES_ADMIN.SAVED'));
        onClose();
      },
      onError: (error: Error) => setServerError(error.message),
    };
    if (type) {
      update.mutate({ id: type.typeId, data: toUpdateInput(form, type.version) }, done);
    } else {
      create.mutate(toCreateInput(form), done);
    }
  };

  const title = isEdit
    ? t('collections:TYPES_ADMIN.EDIT_TITLE')
    : t('collections:TYPES_ADMIN.CREATE_TITLE');

  return (
    <Dialog isOpen={isOpen} onClose={onClose} size="xl" aria-label={title}>
      <h2 className="text-lg font-semibold text-[var(--color-text)]">{title}</h2>
      {readOnly && (
        <p className="mt-2 text-xs text-text-secondary" data-testid="type-system-note">
          {t('collections:TYPES_ADMIN.SYSTEM_READ_ONLY')}
        </p>
      )}
      <div className="mt-4 max-h-[70vh] space-y-4 overflow-y-auto pr-1">
        {!isEdit && (
          <div>
            <Input
              label={t('collections:TYPES_ADMIN.FIELDS.TYPE_ID')}
              value={form.typeId}
              onChange={(typeId) => set({ typeId })}
              maxLength={128}
              data-testid="type-id"
            />
            {problem('TYPE_ID_REQUIRED')}
            {problem('TYPE_ID_INVALID')}
          </div>
        )}
        <div>
          <Input
            label={t('collections:TYPES_ADMIN.FIELDS.NAME')}
            value={form.name}
            onChange={(name) => set({ name })}
            isDisabled={readOnly}
            data-testid="type-name"
          />
          {problem('NAME_REQUIRED')}
          {problem('NAME_TOO_LONG')}
        </div>
        <TextArea
          label={t('collections:TYPES_ADMIN.FIELDS.DESCRIPTION')}
          value={form.description}
          onChange={(description) => set({ description })}
          isDisabled={readOnly}
          data-testid="type-description"
        />
        <div className="grid grid-cols-2 gap-3">
          <Input
            label={t('collections:TYPES_ADMIN.FIELDS.ICON')}
            value={form.icon}
            onChange={(icon) => set({ icon })}
            isDisabled={readOnly}
            data-testid="type-icon"
          />
          <Input
            label={t('collections:TYPES_ADMIN.FIELDS.COLOR')}
            value={form.color}
            onChange={(color) => set({ color })}
            isDisabled={readOnly}
            data-testid="type-color"
          />
        </div>

        <fieldset className="space-y-2" data-testid="type-item-kinds">
          <legend className="text-sm font-medium text-text">
            {t('collections:TYPES_ADMIN.FIELDS.ITEM_KINDS')}
          </legend>
          <p className="text-xs text-text-secondary">
            {t('collections:TYPES_ADMIN.FIELDS.ITEM_KINDS_HINT')}
          </p>
          <div className="flex flex-wrap gap-4">
            {ITEM_KINDS.map((kind) => (
              <Checkbox
                key={kind}
                isSelected={form.allowedItemKinds.includes(kind)}
                isDisabled={readOnly}
                onChange={(on) =>
                  set({
                    allowedItemKinds: on
                      ? [...form.allowedItemKinds, kind]
                      : form.allowedItemKinds.filter((k: ItemKind) => k !== kind),
                  })
                }
              >
                {t(`collections:TYPES_ADMIN.ITEM_KIND.${kind.toUpperCase()}`)}
              </Checkbox>
            ))}
          </div>
        </fieldset>

        <div>
          <Input
            label={t('collections:TYPES_ADMIN.FIELDS.MEDIA_TYPES')}
            value={form.allowedMediaTypes}
            onChange={(allowedMediaTypes) => set({ allowedMediaTypes })}
            isDisabled={readOnly}
            aria-describedby="type-media-hint"
            data-testid="type-media-types"
          />
          <p id="type-media-hint" className="mt-1 text-xs text-text-secondary">
            {t('collections:TYPES_ADMIN.FIELDS.MEDIA_TYPES_HINT')}
          </p>
        </div>

        <Switch
          isSelected={form.noDuplicateAssets}
          isDisabled={readOnly}
          onChange={(noDuplicateAssets) => set({ noDuplicateAssets })}
        >
          {t('collections:TYPES_ADMIN.FIELDS.NO_DUPLICATES')}
        </Switch>

        <fieldset
          className="space-y-2 rounded-lg border border-border p-3"
          data-testid="type-block"
        >
          <legend className="px-1 text-sm font-medium text-text">
            {t('collections:TYPES_ADMIN.FIELDS.BLOCK')}
          </legend>
          <div className="grid grid-cols-2 gap-3">
            <Select
              label={t('collections:TYPES_ADMIN.FIELDS.BLOCK_NAMESPACE')}
              items={blockList.map((block) => ({
                id: block.namespace,
                label: `${block.displayName} (${block.namespace})`,
              }))}
              selectedKey={form.blockNamespace || null}
              onSelectionChange={(key) =>
                key === null
                  ? set({ blockNamespace: '', blockMajor: null })
                  : set({
                      blockNamespace: key,
                      blockMajor: blockList.find((b) => b.namespace === key)?.resolvableMajor ?? 1,
                    })
              }
              clearAction={{ label: t('collections:TYPES_ADMIN.FIELDS.BLOCK_CLEAR') }}
              isDisabled={readOnly}
              data-testid="type-block-namespace"
            >
              {(item) => <SelectItem id={item.id}>{item.label}</SelectItem>}
            </Select>
            <Select
              label={t('collections:TYPES_ADMIN.FIELDS.BLOCK_MAJOR')}
              items={majors.map((m) => ({ id: String(m), label: `v${m}` }))}
              selectedKey={form.blockMajor ? String(form.blockMajor) : null}
              onSelectionChange={(key) => set({ blockMajor: key ? Number(key) : null })}
              isDisabled={readOnly || !form.blockNamespace}
              data-testid="type-block-major"
            >
              {(item) => <SelectItem id={item.id}>{item.label}</SelectItem>}
            </Select>
          </div>
          {problem('BLOCK_INCOMPLETE')}
          {blocks.isError && (
            <p role="alert" className="text-xs text-[var(--tier-danger-ink)]">
              {t('collections:TYPES_ADMIN.BLOCKS_ERROR')}
            </p>
          )}
        </fieldset>

        <section aria-label={t('collections:TYPES_ADMIN.ACTIONS.TITLE')}>
          <h3 className="mb-2 text-sm font-medium text-text">
            {t('collections:TYPES_ADMIN.ACTIONS.TITLE')}
          </h3>
          <ActionSlotsEditor
            value={form.actions}
            onChange={(actions) => set({ actions })}
            problems={submitted ? validation.actionProblems : []}
            isDisabled={readOnly}
          />
        </section>

        {serverError && (
          <p
            role="alert"
            className="text-sm text-[var(--tier-danger-ink)]"
            data-testid="type-server-error"
          >
            {serverError}
          </p>
        )}
      </div>
      <div className="flex justify-end gap-2 pt-6">
        <Button variant="ghost" onPress={onClose} isDisabled={isPending}>
          {t('common:ACTIONS.CANCEL')}
        </Button>
        {!readOnly && (
          <Button
            variant="primary"
            onPress={submit}
            isDisabled={isPending}
            isPending={isPending}
            data-testid="type-submit"
          >
            {isEdit ? t('common:ACTIONS.SAVE') : t('common:ACTIONS.CREATE')}
          </Button>
        )}
      </div>
    </Dialog>
  );
}
