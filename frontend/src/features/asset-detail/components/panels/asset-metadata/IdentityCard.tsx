/**
 * IdentityCard — what the asset is called and how it is described.
 *
 * Title ✎ renames the asset (`PATCH /assets/{id}`, core identity). Description ✎ and
 * the tag chips edit its `descriptive.base` metadata (`PATCH /assets/{id}/base`), which
 * also needs the metadata write grant on that namespace; a refusal surfaces as the save
 * error. Edits gated by CASL `useAssetPermissions().canUpdate`; read-only renders the
 * values without affordances.
 */

import { memo, useState, type FormEvent } from 'react';
import { clsx } from 'clsx';
import { ChevronDown, Pencil, Plus, X } from 'lucide-react';
import { useI18n } from '@/i18n';
import { Button, toast } from '@/shared/components/ui/primitives';
import { useDisclosureCommand, type DisclosureCommand } from '@/shared/components/panel';
import { useAssetPermissions } from '@/authorization';
import { logger } from '@/utils/logger';
import { useUpdateAssetBase, useUpdateAssetCore } from '../../../api/metadata';
import type { Asset } from '../../../types';

export interface IdentityCardProps {
  asset: Asset;
  /** Collapse-all / expand-all command from the section toolbar. */
  disclosure?: DisclosureCommand | null;
}

/** Inline single-field editor: text renders until ✎, then input + save/cancel. */
function EditableField({
  label,
  value,
  canEdit,
  multiline = false,
  onSave,
}: {
  label: string;
  value: string;
  canEdit: boolean;
  multiline?: boolean;
  onSave: (next: string) => void;
}) {
  const { t } = useI18n(['assets', 'common']);
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState(value);

  const submit = (event: FormEvent) => {
    event.preventDefault();
    setEditing(false);
    if (draft !== value) onSave(draft);
  };

  return (
    <div className="flex flex-col gap-0.5">
      <span className="text-[9px] font-semibold uppercase tracking-wide text-text-tertiary">
        {label}
      </span>
      {!editing && (
        <span className="group/field flex items-start gap-1.5 text-[12px] text-text">
          <span className={clsx('min-w-0', multiline ? 'whitespace-pre-wrap' : 'truncate')}>
            {value || <span className="text-text-tertiary">—</span>}
          </span>
          {canEdit && (
            <button
              type="button"
              onClick={() => {
                setDraft(value);
                setEditing(true);
              }}
              aria-label={t('DETAIL.SHELL.METADATA.EDIT_FIELD', { field: label })}
              className={clsx(
                'flex-shrink-0 text-text-tertiary opacity-0 transition-opacity duration-150',
                'group-hover/field:opacity-100 focus-visible:opacity-100',
                'hover:text-primary focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-primary rounded-sm'
              )}
            >
              <Pencil size={11} aria-hidden="true" />
            </button>
          )}
        </span>
      )}
      {editing && (
        <form onSubmit={submit} className="flex flex-col gap-1">
          {multiline ? (
            <textarea
              value={draft}
              onChange={(e) => setDraft(e.target.value)}
              rows={3}
              maxLength={4096}
              autoFocus
              className={clsx(
                'w-full rounded-lg border border-border bg-surface px-2 py-1.5 text-[12px] text-text',
                'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary'
              )}
            />
          ) : (
            <input
              value={draft}
              onChange={(e) => setDraft(e.target.value)}
              autoFocus
              className={clsx(
                'w-full rounded-lg border border-border bg-surface px-2 py-1.5 text-[12px] text-text',
                'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary'
              )}
            />
          )}
          <span className="flex items-center gap-1">
            <Button type="submit" variant="primary" size="sm" className="h-6 px-2 text-[10px]">
              {t('DETAIL.SHELL.METADATA.SAVE')}
            </Button>
            <Button
              variant="ghost"
              size="sm"
              onPress={() => setEditing(false)}
              className="h-6 px-2 text-[10px]"
            >
              {t('DETAIL.SHELL.METADATA.CANCEL')}
            </Button>
          </span>
        </form>
      )}
    </div>
  );
}

export const IdentityCard = memo(function IdentityCard({
  asset,
  disclosure = null,
}: IdentityCardProps) {
  const { t } = useI18n(['assets']);
  const { isOpen: open, toggle: toggleOpen } = useDisclosureCommand(disclosure, true);
  const [addingTag, setAddingTag] = useState(false);
  const [tagDraft, setTagDraft] = useState('');

  const { canUpdate } = useAssetPermissions();
  const updateCore = useUpdateAssetCore(asset.assetId);
  const updateBase = useUpdateAssetBase(asset.assetId);

  const saveFailed = (what: string) => (error: unknown) => {
    logger.error(`[IdentityCard] ${what} update failed`, { error });
    toast.error(t('DETAIL.SHELL.METADATA.SAVE_FAILED'));
  };

  const saveTitle = (title: string) => {
    updateCore.mutate(
      { title },
      {
        onSuccess: () => toast.success(t('DETAIL.SHELL.METADATA.SAVED_TOAST')),
        onError: saveFailed('title'),
      }
    );
  };

  const saveDescription = (description: string) => {
    updateBase.mutate(
      { description },
      {
        onSuccess: () => toast.success(t('DETAIL.SHELL.METADATA.SAVED_TOAST')),
        onError: saveFailed('description'),
      }
    );
  };

  const mutateTags = (operation: 'add' | 'remove', tag: string) => {
    updateBase.mutate(operation === 'add' ? { addTags: [tag] } : { removeTags: [tag] }, {
      onError: saveFailed('tag'),
    });
  };

  const submitTag = (event: FormEvent) => {
    event.preventDefault();
    const tag = tagDraft.trim();
    setAddingTag(false);
    setTagDraft('');
    if (tag) mutateTags('add', tag);
  };

  return (
    <section
      className="rounded-xl border border-border bg-surface/60 px-3 py-2.5"
      aria-label={t('DETAIL.SHELL.METADATA.IDENTITY')}
      data-testid="identity-card"
      id="am-identity"
    >
      <button
        type="button"
        onClick={toggleOpen}
        aria-expanded={open}
        className={clsx(
          'flex w-full items-center gap-2 text-left',
          'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary rounded-sm'
        )}
      >
        <span className="text-sm font-bold text-text">{t('DETAIL.SHELL.METADATA.IDENTITY')}</span>
        <span className="ml-auto font-mono text-[9px] text-text-tertiary">
          {t('DETAIL.SHELL.METADATA.IDENTITY_HINT')}
        </span>
        <ChevronDown
          size={12}
          aria-hidden="true"
          className={clsx(
            'flex-shrink-0 text-text-tertiary transition-transform duration-150',
            !open && '-rotate-90'
          )}
        />
      </button>

      {open && (
        <div className="mt-2 flex flex-col gap-2.5">
          <EditableField
            label={t('DETAIL.SHELL.METADATA.TITLE')}
            value={asset.name ?? ''}
            canEdit={canUpdate}
            onSave={saveTitle}
          />
          <EditableField
            label={t('DETAIL.SHELL.METADATA.DESCRIPTION')}
            value={asset.description ?? ''}
            canEdit={canUpdate}
            multiline
            onSave={saveDescription}
          />
          <div className="flex flex-col gap-1">
            <span className="text-[9px] font-semibold uppercase tracking-wide text-text-tertiary">
              {t('DETAIL.SHELL.METADATA.TAGS')}
            </span>
            <span className="flex flex-wrap items-center gap-1.5">
              {(asset.tags ?? []).length === 0 && !canUpdate && (
                <span className="text-[11px] text-text-tertiary">
                  {t('DETAIL.SHELL.METADATA.NO_TAGS')}
                </span>
              )}
              {(asset.tags ?? []).map((tag) => (
                <span
                  key={tag}
                  className={clsx(
                    'inline-flex items-center gap-1 rounded-full border border-border bg-surface',
                    'px-2 py-0.5 text-[10px] font-semibold text-text-secondary'
                  )}
                >
                  {tag}
                  {canUpdate && (
                    <button
                      type="button"
                      onClick={() => mutateTags('remove', tag)}
                      aria-label={t('DETAIL.SHELL.METADATA.REMOVE_TAG', { tag })}
                      className="text-text-tertiary hover:text-danger focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-primary rounded-sm"
                    >
                      <X size={9} aria-hidden="true" />
                    </button>
                  )}
                </span>
              ))}
              {canUpdate && !addingTag && (
                <Button
                  variant="ghost"
                  size="sm"
                  onPress={() => setAddingTag(true)}
                  aria-label={t('DETAIL.SHELL.METADATA.ADD_TAG')}
                  className="h-5 min-w-0 rounded-full px-1.5 text-text-tertiary"
                >
                  <Plus size={10} aria-hidden="true" />
                </Button>
              )}
              {addingTag && (
                <form onSubmit={submitTag} className="inline-flex">
                  <input
                    value={tagDraft}
                    onChange={(e) => setTagDraft(e.target.value)}
                    onBlur={submitTag}
                    autoFocus
                    aria-label={t('DETAIL.SHELL.METADATA.ADD_TAG')}
                    className={clsx(
                      'w-24 rounded-full border border-border bg-surface px-2 py-0.5 text-[10px] text-text',
                      'focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-primary'
                    )}
                  />
                </form>
              )}
            </span>
          </div>
        </div>
      )}
    </section>
  );
});
