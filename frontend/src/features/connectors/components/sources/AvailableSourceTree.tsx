/**
 * AvailableSourceTree — the sources a connector could watch, as a lazy tree.
 *
 * For a type whose worker lists sources inside a parent (a folder store): the top level
 * is `GET .../sources/available`, and opening a folder asks the same route with
 * `parent=<its ref>`, one page at a time. Nothing below a closed folder is requested.
 * Every node can be watched; what the worker does not accept (a folder inside one
 * already watched) comes back as its refusal.
 *
 * The store's root (an entry flagged `root`, Box's "All Files") comes first at the top
 * level as a leaf: watching it copies the whole account, and it is never opened, because
 * its children are the other top-level entries beside it.
 */
import { ChevronDown, ChevronRight } from 'lucide-react';
import { useState } from 'react';
import { useI18n } from '@/i18n';
import { ApiError } from '@/shared/api';
import { Button, Spinner } from '@/shared/components/ui/primitives';
import { useAvailableSources } from '../../api/sources';
import type { AvailableSource } from '../../types';
import { AvailableSourceRow, type AvailableSourceRowProps } from './AvailableSourceRow';
import { isStoreRoot } from './sourceTree';

type RowActions = Pick<AvailableSourceRowProps, 'canPreview' | 'isBusy' | 'onWatch' | 'onPreview'>;

export interface AvailableSourceTreeProps extends RowActions {
  connectorId: string;
  enabled: boolean;
  watchedRefs: ReadonlySet<string>;
  availableFromByRef?: ReadonlyMap<string, string>;
}

export function AvailableSourceTree(props: AvailableSourceTreeProps) {
  return <TreeLevel {...props} parent={undefined} depth={1} />;
}

function TreeLevel({
  connectorId,
  enabled,
  parent,
  depth,
  watchedRefs,
  availableFromByRef,
  ...actions
}: AvailableSourceTreeProps & { parent: string | undefined; depth: number }) {
  const { t } = useI18n(['settings', 'common']);
  const level = useAvailableSources(connectorId, '', { enabled, parent });
  const items = level.data?.pages.flatMap((page) => page.items) ?? [];

  if (level.isLoading) {
    return (
      <div className="flex justify-center py-3" role="status">
        <Spinner size="sm" label={t('CONNECTORS.SOURCES.TREE.LOADING')} />
      </div>
    );
  }
  if (level.isError) {
    return (
      <p className="py-2 text-xs text-danger" role="alert">
        {ApiError.isApiError(level.error) && level.error.message
          ? level.error.message
          : t('CONNECTORS.SOURCES.AVAILABLE_FAILED')}
      </p>
    );
  }
  if (items.length === 0) {
    return depth > 1 ? (
      <p className="py-2 pl-8 text-xs text-text-secondary">{t('CONNECTORS.SOURCES.TREE.EMPTY')}</p>
    ) : null;
  }
  return (
    <ul role={depth === 1 ? 'tree' : 'group'} className="divide-y divide-border/40">
      {items.map((source) => (
        <TreeNode
          key={source.sourceRef}
          source={source}
          connectorId={connectorId}
          enabled={enabled}
          depth={depth}
          watchedRefs={watchedRefs}
          availableFromByRef={availableFromByRef}
          {...actions}
        />
      ))}
      {level.hasNextPage && (
        <li role="none" className="flex justify-center py-2" style={{ paddingLeft: depth * 16 }}>
          <Button
            size="sm"
            variant="ghost"
            onPress={() => level.fetchNextPage()}
            isPending={level.isFetchingNextPage}
          >
            {t('CONNECTORS.SOURCES.LOAD_MORE')}
          </Button>
        </li>
      )}
    </ul>
  );
}

function TreeNode({
  source,
  depth,
  watchedRefs,
  availableFromByRef,
  ...rest
}: AvailableSourceTreeProps & { source: AvailableSource; depth: number }) {
  const { t } = useI18n(['settings', 'common']);
  const [open, setOpen] = useState(false);
  const root = isStoreRoot(source);
  const label = root
    ? t('CONNECTORS.SOURCES.TREE.WHOLE_ACCOUNT')
    : source.label || source.sourceRef;
  const { connectorId, enabled, ...actions } = rest;
  return (
    <li
      role="treeitem"
      aria-expanded={root ? undefined : open}
      aria-level={depth}
      aria-label={label}
      data-testid={root ? 'available-source-root' : undefined}
    >
      <div className="flex items-center" style={{ paddingLeft: (depth - 1) * 16 }}>
        {root ? (
          // The same width as a toggle, so the root lines up with the folders beside it.
          <span className="inline-block w-8 shrink-0" aria-hidden="true" />
        ) : (
          <Button
            size="sm"
            variant="ghost"
            onPress={() => setOpen((value) => !value)}
            aria-label={
              open
                ? t('CONNECTORS.SOURCES.TREE.COLLAPSE', { label })
                : t('CONNECTORS.SOURCES.TREE.EXPAND', { label })
            }
            data-testid="available-source-toggle"
          >
            {open ? (
              <ChevronDown className="h-4 w-4" aria-hidden="true" />
            ) : (
              <ChevronRight className="h-4 w-4" aria-hidden="true" />
            )}
          </Button>
        )}
        <AvailableSourceRow
          source={source}
          displayLabel={root ? label : undefined}
          watched={watchedRefs.has(source.sourceRef)}
          availableFrom={availableFromByRef?.get(source.sourceRef)}
          {...actions}
        />
      </div>
      {open && !root && (
        <TreeLevel
          connectorId={connectorId}
          enabled={enabled}
          parent={source.sourceRef}
          depth={depth + 1}
          watchedRefs={watchedRefs}
          availableFromByRef={availableFromByRef}
          {...actions}
        />
      )}
    </li>
  );
}
