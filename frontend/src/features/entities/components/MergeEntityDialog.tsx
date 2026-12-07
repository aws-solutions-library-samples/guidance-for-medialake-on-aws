/**
 * Merge confirmation.
 *
 * Merging collapses two identities and has no undo, so the dialog says all of it before
 * the action is available: it names both entities, says which one survives, that the
 * merge cannot be undone, and that links to the merged entity will resolve to the
 * survivor. The review that approved the merge is required (a person is deciding, so the
 * API takes a review id).
 */

import { useId, useMemo, useState } from 'react';
import { AlertTriangle } from 'lucide-react';
import {
  Button,
  Dialog,
  Input,
  Label,
  Select,
  SelectItem,
  TextField,
  toast,
} from '@/config/design-system';
import { useI18n } from '@/i18n';
import { useDebouncedValue } from '@/hooks/useDebouncedValue';
import { useEntities, useMergeIdentity } from '../api';
import type { Entity } from '../types';

export interface MergeEntityDialogProps {
  isOpen: boolean;
  onClose: () => void;
  /** The entity that will be merged away (the loser). */
  entity: Pick<Entity, 'id' | 'name' | 'entityTypeId'>;
}

/** The four statements the plan requires, with both entities named. */
export function MergeStatements({ loser, survivor }: { loser: string; survivor: string }) {
  const { t } = useI18n('entities');
  return (
    <ul
      className="list-disc space-y-1 rounded-lg border border-status-warning-border bg-status-warning-bg p-3 pl-7 text-sm text-status-warning-text"
      data-testid="merge-statements"
    >
      <li>{t('MERGE.STATEMENT_NAMES', { loser, survivor })}</li>
      <li>{t('MERGE.STATEMENT_SURVIVES', { survivor })}</li>
      <li>{t('MERGE.STATEMENT_LINKS', { loser, survivor })}</li>
      <li className="font-semibold">{t('MERGE.STATEMENT_IRREVERSIBLE')}</li>
    </ul>
  );
}

export function MergeEntityDialog({ isOpen, onClose, entity }: MergeEntityDialogProps) {
  const { t } = useI18n(['entities', 'common']);
  const titleId = useId();
  const merge = useMergeIdentity(entity.id);
  const [survivor, setSurvivor] = useState<Entity | null>(null);
  const [reviewId, setReviewId] = useState('');
  // The first page of a type holds 50 entities; the one to keep is often not on it, so the
  // picker searches the server (name, aliases, external ids) rather than the loaded page.
  const [search, setSearch] = useState('');
  const q = useDebouncedValue(search.trim(), 250);
  const { data: entities = [], isFetching } = useEntities(
    { type: entity.entityTypeId, ...(q ? { q } : {}) },
    { enabled: isOpen }
  );

  // Only live entities of the same type can survive; a merged one points elsewhere already.
  const candidates = useMemo(() => {
    const live = entities.filter(
      (e) =>
        e.id !== entity.id &&
        e.entityTypeId === entity.entityTypeId &&
        e.status === 'active' &&
        e.lifecycleState !== 'merged'
    );
    // The chosen survivor stays listed while the search moves on, so the Select keeps it.
    return survivor && !live.some((e) => e.id === survivor.id) ? [survivor, ...live] : live;
  }, [entities, entity.id, entity.entityTypeId, survivor]);
  const survivorId = survivor?.id ?? '';
  const searching = search.trim() !== '' && (isFetching || q !== search.trim());
  const ready = Boolean(survivor) && reviewId.trim() !== '' && !merge.isPending;

  const close = () => {
    setSurvivor(null);
    setSearch('');
    setReviewId('');
    onClose();
  };

  const submit = () => {
    if (!survivor || !reviewId.trim()) return;
    merge.mutate(
      { mergedInto: survivor.id, authorization: { reviewId: reviewId.trim() } },
      {
        onSuccess: () => {
          toast.success(t('MERGE.SUCCESS', { loser: entity.name, survivor: survivor.name }));
          close();
        },
        onError: () => toast.error(t('MERGE.ERROR')),
      }
    );
  };

  return (
    <Dialog isOpen={isOpen} onClose={close} size="md" aria-labelledby={titleId}>
      <h2 id={titleId} className="text-lg font-semibold text-text">
        {t('MERGE.TITLE', { name: entity.name })}
      </h2>
      <div className="mt-4 space-y-4">
        <TextField value={search} onChange={setSearch} autoComplete="off">
          <Label>{t('MERGE.SEARCH_LABEL')}</Label>
          <Input placeholder={t('MERGE.SEARCH_PLACEHOLDER')} data-testid="merge-search" />
        </TextField>
        {candidates.length === 0 && !searching ? (
          <p className="text-sm text-text-secondary" data-testid="merge-no-candidates">
            {search.trim()
              ? t('MERGE.NO_MATCHES', { query: search.trim() })
              : t('MERGE.NO_CANDIDATES')}
          </p>
        ) : (
          <Select
            label={t('MERGE.SURVIVOR_LABEL')}
            placeholder={t('MERGE.SURVIVOR_PLACEHOLDER')}
            items={candidates}
            selectedKey={survivorId || null}
            onSelectionChange={(key) => setSurvivor(candidates.find((e) => e.id === key) ?? null)}
          >
            {(item) => <SelectItem id={item.id}>{item.name}</SelectItem>}
          </Select>
        )}
        <TextField value={reviewId} onChange={setReviewId} autoComplete="off">
          <Label>{t('MERGE.REVIEW_LABEL')}</Label>
          <Input placeholder={t('MERGE.REVIEW_PLACEHOLDER')} />
        </TextField>
        {survivor ? (
          <>
            <div className="flex items-center gap-2 text-sm font-semibold text-status-warning-text">
              <AlertTriangle aria-hidden="true" className="size-4" />
              {t('MERGE.WARNING_HEADING')}
            </div>
            <MergeStatements loser={entity.name} survivor={survivor.name} />
          </>
        ) : null}
      </div>
      <div className="flex justify-end gap-2 pt-4">
        <Button variant="ghost" onPress={close} isDisabled={merge.isPending}>
          {t('common:ACTIONS.CANCEL')}
        </Button>
        <Button variant="danger" onPress={submit} isDisabled={!ready} data-testid="merge-confirm">
          {t('MERGE.ACTION')}
        </Button>
      </div>
    </Dialog>
  );
}
