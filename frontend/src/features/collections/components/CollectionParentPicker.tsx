/**
 * CollectionParentPicker: choose any collection (or the top level) as a destination.
 *
 * Two views over the same list:
 *
 * - **Browsing** (empty search box): a lazy tree. The roots come from the list route with
 *   `rootOnly`; opening a node reads that node's children, a cursor page at a time. Nothing is
 *   fetched for a branch nobody opened.
 * - **Searching**: a typeahead over the list route's `search` parameter, so a collection on any
 *   page or at any depth can be found by name. Results page with "Load more".
 *
 * The collection being moved and everything below it are never offered (a move into its own
 * subtree is a cycle). A node's own children are still listed when it is opened, minus those.
 * Rows are disclosure buttons and select buttons rather than a custom widget, so the keyboard
 * and screen readers get native behaviour: Tab through rows, Enter or Space to open or pick.
 */

import { useState } from 'react';
import { ChevronDown, ChevronRight } from 'lucide-react';
import { clsx } from 'clsx';
import { Button, Input, Spinner } from '@/shared/components/ui/primitives';
import { useDebouncedValue } from '@/hooks/useDebouncedValue';
import { useI18n } from '@/i18n';
import { useCollectionChildren, useInfiniteCollections } from '../api';
import type { Collection } from '../types';

/** The picker's value: `id` null is the top level. */
export interface ParentChoice {
  id: string | null;
  name: string | null;
}

export interface CollectionParentPickerProps {
  /** The collection being moved; it and its descendants are hidden. */
  movingId: string;
  value: ParentChoice;
  onChange: (choice: ParentChoice) => void;
  /** Rows per page; small by default, because the list is a picker, not a browser. */
  pageSize?: number;
}

const PAGE = 20;
const MIN_SEARCH = 1;

/** True when `candidate` is the moving collection or sits below it. */
function isExcluded(candidate: Collection, movingId: string): boolean {
  return candidate.id === movingId || candidate.path.includes(movingId);
}

export function CollectionParentPicker({
  movingId,
  value,
  onChange,
  pageSize = PAGE,
}: CollectionParentPickerProps) {
  const { t } = useI18n(['collections', 'common']);
  const [text, setText] = useState('');
  const search = useDebouncedValue(text.trim(), 300);
  const searching = search.length >= MIN_SEARCH;

  return (
    <div className="space-y-2" data-testid="parent-picker">
      <Input
        label={t('MOVE.SEARCH_LABEL')}
        placeholder={t('MOVE.SEARCH_PLACEHOLDER')}
        value={text}
        onChange={setText}
        data-testid="parent-search"
      />
      <p className="text-xs text-[var(--color-text-secondary)]" data-testid="parent-selected">
        {t('MOVE.SELECTED', {
          name: value.id === null ? t('MOVE.TOP_LEVEL') : (value.name ?? t('MOVE.CURRENT_PARENT')),
        })}
      </p>
      <div
        className="max-h-64 overflow-y-auto rounded-md border border-[var(--color-border)] p-1"
        role="group"
        aria-label={t('MOVE.NEW_PARENT')}
      >
        <ChoiceRow
          label={t('MOVE.TOP_LEVEL')}
          selected={value.id === null}
          depth={0}
          onSelect={() => onChange({ id: null, name: null })}
          testId="parent-row-root"
        />
        {searching ? (
          <SearchResults
            search={search}
            movingId={movingId}
            value={value}
            onChange={onChange}
            pageSize={pageSize}
          />
        ) : (
          <RootNodes movingId={movingId} value={value} onChange={onChange} pageSize={pageSize} />
        )}
      </div>
    </div>
  );
}

interface ListProps {
  movingId: string;
  value: ParentChoice;
  onChange: (choice: ParentChoice) => void;
  pageSize: number;
}

function SearchResults({
  search,
  movingId,
  value,
  onChange,
  pageSize,
}: ListProps & { search: string }) {
  const { t } = useI18n(['collections', 'common']);
  const query = useInfiniteCollections({ search, limit: pageSize });
  const rows = (query.data?.pages.flatMap((page) => page.data.items) ?? []).filter(
    (c) => !isExcluded(c, movingId)
  );
  if (query.isLoading) return <Loading />;
  if (query.isError) {
    return (
      <p role="alert" className="p-2 text-sm text-[var(--color-danger)]">
        {t('MOVE.LOAD_ERROR')}
      </p>
    );
  }
  return (
    <>
      {rows.length === 0 && !query.hasNextPage && (
        <p className="p-2 text-sm text-[var(--color-text-secondary)]" data-testid="parent-empty">
          {t('MOVE.NO_MATCH')}
        </p>
      )}
      {rows.map((c) => (
        <ChoiceRow
          key={c.id}
          label={c.name}
          selected={value.id === c.id}
          depth={0}
          onSelect={() => onChange({ id: c.id, name: c.name })}
          testId={`parent-row-${c.id}`}
        />
      ))}
      <LoadMore
        visible={Boolean(query.hasNextPage)}
        pending={query.isFetchingNextPage}
        onPress={() => void query.fetchNextPage()}
      />
    </>
  );
}

function RootNodes({ movingId, value, onChange, pageSize }: ListProps) {
  const { t } = useI18n(['collections', 'common']);
  const query = useInfiniteCollections({ rootOnly: true, limit: pageSize, sort: 'name' });
  const rows = (query.data?.pages.flatMap((page) => page.data.items) ?? []).filter(
    (c) => !isExcluded(c, movingId)
  );
  if (query.isLoading) return <Loading />;
  if (query.isError) {
    return (
      <p role="alert" className="p-2 text-sm text-[var(--color-danger)]">
        {t('MOVE.LOAD_ERROR')}
      </p>
    );
  }
  return (
    <>
      {rows.map((c) => (
        <Node
          key={c.id}
          collection={c}
          depth={0}
          movingId={movingId}
          value={value}
          onChange={onChange}
          pageSize={pageSize}
        />
      ))}
      <LoadMore
        visible={Boolean(query.hasNextPage)}
        pending={query.isFetchingNextPage}
        onPress={() => void query.fetchNextPage()}
      />
    </>
  );
}

function Node({
  collection,
  depth,
  movingId,
  value,
  onChange,
  pageSize,
}: ListProps & { collection: Collection; depth: number }) {
  const { t } = useI18n(['collections', 'common']);
  const [open, setOpen] = useState(false);
  const hasChildren = collection.counts.subCollectionCount > 0;
  return (
    <div>
      <ChoiceRow
        label={collection.name}
        selected={value.id === collection.id}
        depth={depth}
        expandable={hasChildren}
        expanded={open}
        onToggle={() => setOpen((v) => !v)}
        onSelect={() => onChange({ id: collection.id, name: collection.name })}
        testId={`parent-row-${collection.id}`}
        toggleLabel={t(open ? 'MOVE.COLLAPSE' : 'MOVE.EXPAND', { name: collection.name })}
      />
      {open && (
        <Children
          parentId={collection.id}
          depth={depth + 1}
          movingId={movingId}
          value={value}
          onChange={onChange}
          pageSize={pageSize}
        />
      )}
    </div>
  );
}

function Children({
  parentId,
  depth,
  movingId,
  value,
  onChange,
  pageSize,
}: ListProps & { parentId: string; depth: number }) {
  const { t } = useI18n(['collections', 'common']);
  const query = useCollectionChildren(parentId, { limit: pageSize });
  const rows = (query.data?.pages.flatMap((page) => page.data.items) ?? []).filter(
    (c) => !isExcluded(c, movingId)
  );
  if (query.isLoading) return <Loading />;
  if (query.isError) {
    return (
      <p role="alert" className="p-2 text-sm text-[var(--color-danger)]">
        {t('MOVE.LOAD_ERROR')}
      </p>
    );
  }
  return (
    <div role="group">
      {rows.map((c) => (
        <Node
          key={c.id}
          collection={c}
          depth={depth}
          movingId={movingId}
          value={value}
          onChange={onChange}
          pageSize={pageSize}
        />
      ))}
      <LoadMore
        visible={Boolean(query.hasNextPage)}
        pending={query.isFetchingNextPage}
        onPress={() => void query.fetchNextPage()}
      />
    </div>
  );
}

function Loading() {
  const { t } = useI18n(['collections', 'common']);
  return (
    <div className="flex items-center gap-2 p-2 text-sm text-[var(--color-text-secondary)]">
      <Spinner /> <span>{t('LOADING')}</span>
    </div>
  );
}

function LoadMore({
  visible,
  pending,
  onPress,
}: {
  visible: boolean;
  pending: boolean;
  onPress: () => void;
}) {
  const { t } = useI18n(['collections', 'common']);
  if (!visible) return null;
  return (
    <Button variant="ghost" size="sm" onPress={onPress} isDisabled={pending} isPending={pending}>
      {t('common:ACTIONS.LOAD_MORE')}
    </Button>
  );
}

interface ChoiceRowProps {
  label: string;
  selected: boolean;
  depth: number;
  expandable?: boolean;
  expanded?: boolean;
  toggleLabel?: string;
  onToggle?: () => void;
  onSelect: () => void;
  testId: string;
}

function ChoiceRow({
  label,
  selected,
  depth,
  expandable = false,
  expanded = false,
  toggleLabel,
  onToggle,
  onSelect,
  testId,
}: ChoiceRowProps) {
  return (
    <div
      className={clsx(
        'flex items-center gap-1 rounded px-1',
        selected && 'bg-[var(--color-primary)]/10'
      )}
      style={{ paddingLeft: `${depth * 16 + 4}px` }}
    >
      {expandable ? (
        <Button
          variant="ghost"
          size="sm"
          isIconOnly
          aria-label={toggleLabel}
          aria-expanded={expanded}
          onPress={onToggle}
          data-testid={`${testId}-toggle`}
        >
          {expanded ? (
            <ChevronDown className="h-4 w-4" aria-hidden="true" />
          ) : (
            <ChevronRight className="h-4 w-4" aria-hidden="true" />
          )}
        </Button>
      ) : (
        <span className="inline-block h-8 w-8 shrink-0" aria-hidden="true" />
      )}
      <Button
        variant="ghost"
        size="sm"
        aria-pressed={selected}
        onPress={onSelect}
        className="min-w-0 flex-1 justify-start truncate"
        data-testid={testId}
      >
        {label}
      </Button>
    </div>
  );
}
