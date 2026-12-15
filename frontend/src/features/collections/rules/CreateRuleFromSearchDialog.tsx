/**
 * CreateRuleFromSearchDialog: "Create collection rule" from the Search page.
 *
 * Two steps in one dialog. First the person picks a collection they can edit (rules need the
 * editor level), by typing part of its name; the list route's `search` parameter finds it on any
 * page. Then the rule editor opens for that collection with the open search's filters already
 * converted, and says what a rule cannot hold (see `convertSearchToRule`).
 */

import { useState } from 'react';
import { clsx } from 'clsx';
import { useDebouncedValue } from '@/hooks/useDebouncedValue';
import { useI18n } from '@/i18n';
import { Button, Dialog, Input, Spinner } from '@/shared/components/ui/primitives';
import { useInfiniteCollections } from '../api';
import { hasLevel } from '../mappers';
import type { Collection } from '../types';
import { RuleEditor } from './RuleEditor';

export interface CreateRuleFromSearchDialogProps {
  isOpen: boolean;
  onClose: () => void;
}

const PAGE = 20;

/** Keyed remount resets the step and the search each time the dialog opens. */
export function CreateRuleFromSearchDialog(props: CreateRuleFromSearchDialogProps) {
  return <Body key={String(props.isOpen)} {...props} />;
}

function Body({ isOpen, onClose }: CreateRuleFromSearchDialogProps) {
  const { t } = useI18n(['collections', 'common']);
  const [chosen, setChosen] = useState<Pick<Collection, 'id' | 'name'> | null>(null);
  const title = chosen
    ? t('RULES.FROM_SEARCH.TITLE_NAMED', { name: chosen.name })
    : t('RULES.FROM_SEARCH.TITLE');

  return (
    <Dialog isOpen={isOpen} onClose={onClose} size="xl" aria-label={title}>
      <h2 className="text-lg font-semibold text-[var(--color-text)]">{title}</h2>
      <div className="mt-4">
        {chosen ? (
          <RuleEditor
            collectionId={chosen.id}
            startFromCurrentSearch
            onDone={onClose}
            onCancel={() => setChosen(null)}
          />
        ) : (
          <EditableCollectionPicker onPick={setChosen} />
        )}
      </div>
      {!chosen && (
        <div className="flex justify-end pt-6">
          <Button variant="ghost" onPress={onClose}>
            {t('common:ACTIONS.CANCEL')}
          </Button>
        </div>
      )}
    </Dialog>
  );
}

function EditableCollectionPicker({
  onPick,
}: {
  onPick: (collection: Pick<Collection, 'id' | 'name'>) => void;
}) {
  const { t } = useI18n(['collections', 'common']);
  const [text, setText] = useState('');
  const search = useDebouncedValue(text.trim(), 300);
  const query = useInfiniteCollections({
    search: search || undefined,
    sort: 'name',
    limit: PAGE,
  });
  const rows = (query.data?.pages.flatMap((page) => page.data.items) ?? []).filter(
    (c) => c.status !== 'deleted' && hasLevel(c.myPermission.level, 'editor')
  );

  return (
    <div className="space-y-2" data-testid="rule-collection-picker">
      <p className="text-sm text-[var(--color-text-secondary)]">{t('RULES.FROM_SEARCH.PICK')}</p>
      <Input
        label={t('MOVE.SEARCH_LABEL')}
        placeholder={t('MOVE.SEARCH_PLACEHOLDER')}
        value={text}
        onChange={setText}
        data-testid="rule-collection-search"
      />
      <ul
        className="max-h-64 overflow-y-auto rounded-md border border-[var(--color-border)] p-1"
        aria-label={t('RULES.FROM_SEARCH.LIST')}
      >
        {query.isLoading && (
          <li className="flex items-center gap-2 p-2 text-sm text-[var(--color-text-secondary)]">
            <Spinner /> {t('LOADING')}
          </li>
        )}
        {query.isError && (
          <li role="alert" className="p-2 text-sm text-[var(--color-danger)]">
            {t('MOVE.LOAD_ERROR')}
          </li>
        )}
        {!query.isLoading && !query.isError && rows.length === 0 && !query.hasNextPage && (
          <li className="p-2 text-sm text-[var(--color-text-secondary)]" data-testid="rule-none">
            {t('RULES.FROM_SEARCH.NONE')}
          </li>
        )}
        {rows.map((c) => (
          <li key={c.id}>
            <Button
              variant="ghost"
              size="sm"
              onPress={() => onPick({ id: c.id, name: c.name })}
              className={clsx('w-full justify-start truncate')}
              data-testid={`rule-collection-${c.id}`}
            >
              {c.name}
            </Button>
          </li>
        ))}
        {query.hasNextPage && (
          <li>
            <Button
              variant="ghost"
              size="sm"
              onPress={() => void query.fetchNextPage()}
              isDisabled={query.isFetchingNextPage}
              isPending={query.isFetchingNextPage}
            >
              {t('common:ACTIONS.LOAD_MORE')}
            </Button>
          </li>
        )}
      </ul>
    </div>
  );
}
