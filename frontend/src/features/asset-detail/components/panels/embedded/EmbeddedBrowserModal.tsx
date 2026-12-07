/**
 * EmbeddedBrowserModal — the full registry browser.
 *
 * Lazy per-rep registry read; typing searches server-side (`q`); sticky group
 * headers carry matching counts; cursor "load more" appends pages; explicit row
 * actions copy raw values; JSON/CSV export covers the loaded rows.
 */

import { memo, useMemo, useState } from 'react';
import { clsx } from 'clsx';
import { Check, Copy, X } from 'lucide-react';
import { useI18n } from '@/i18n';
import { Button, Dialog, toast } from '@/shared/components/ui/primitives';
import { useEmbeddedRegistry, type RegistryItem } from '../../../api/embedded';
import { downloadText, registryToCsv, registryToJson } from './embedded-model';

export interface EmbeddedBrowserModalProps {
  assetId: string;
  repId: string | null;
  isOpen: boolean;
  onClose: () => void;
  /** Prefill for the server-side search (e.g. a standard name). */
  initialQuery?: string;
}

export const EmbeddedBrowserModal = memo(function EmbeddedBrowserModal({
  assetId,
  repId,
  isOpen,
  onClose,
  initialQuery = '',
}: EmbeddedBrowserModalProps) {
  const { t } = useI18n(['assets']);
  const [query, setQuery] = useState(initialQuery);
  const [copiedRow, setCopiedRow] = useState<string | null>(null);

  const { data, isLoading, hasNextPage, isFetchingNextPage, fetchNextPage } = useEmbeddedRegistry(
    assetId,
    repId ?? undefined,
    { q: query },
    isOpen && !!repId
  );

  const rows = useMemo(() => (data?.pages ?? []).flatMap((p) => p?.items ?? []), [data]);
  const lastPage = data?.pages?.[data.pages.length - 1];

  const grouped = useMemo(() => {
    const byStandard = new Map<string, RegistryItem[]>();
    for (const row of rows) {
      const bucket = byStandard.get(row.standard) ?? [];
      bucket.push(row);
      byStandard.set(row.standard, bucket);
    }
    return [...byStandard.entries()];
  }, [rows]);

  const countByStandard = useMemo(
    () => new Map((lastPage?.groups ?? []).map((g) => [g.standard, g.count])),
    [lastPage]
  );

  const copyValue = async (item: RegistryItem, rowKey: string) => {
    try {
      await navigator.clipboard.writeText(item.value);
      setCopiedRow(rowKey);
      toast.success(t('DETAIL.SHELL.EMBEDDED.COPIED'));
    } catch {
      toast.error(t('DETAIL.SHELL.EMBEDDED.COPY_FAILED'));
    }
  };

  return (
    <Dialog
      isOpen={isOpen}
      onClose={onClose}
      size="xl"
      placement="center"
      aria-label={t('DETAIL.SHELL.EMBEDDED.BROWSER_TITLE')}
    >
      <div className="flex max-h-[82vh] flex-col gap-3 p-4" data-testid="embedded-browser-modal">
        <div className="flex flex-wrap items-center gap-2">
          <h3 className="text-sm font-extrabold text-text">
            {t('DETAIL.SHELL.EMBEDDED.BROWSER_TITLE')}
          </h3>
          {lastPage && (
            <span className="text-[10px] text-text-tertiary">
              {t('DETAIL.SHELL.EMBEDDED.BROWSER_SUBTITLE', {
                total: lastPage.totalFields,
                version: lastPage.version,
              })}
            </span>
          )}
          <span className="ml-auto flex items-center gap-1.5">
            <Button
              variant="ghost"
              size="sm"
              isDisabled={rows.length === 0}
              onPress={() =>
                downloadText('embedded-registry.json', 'application/json', registryToJson(rows))
              }
              className="h-6 min-w-0 px-2 text-[10px]"
            >
              {t('DETAIL.SHELL.EMBEDDED.EXPORT_JSON')}
            </Button>
            <Button
              variant="ghost"
              size="sm"
              isDisabled={rows.length === 0}
              onPress={() => downloadText('embedded-registry.csv', 'text/csv', registryToCsv(rows))}
              className="h-6 min-w-0 px-2 text-[10px]"
            >
              {t('DETAIL.SHELL.EMBEDDED.EXPORT_CSV')}
            </Button>
            <Button
              variant="ghost"
              size="sm"
              onPress={onClose}
              aria-label={t('DETAIL.SHELL.EMBEDDED.CLOSE_BROWSER')}
              className="h-6 min-w-0 px-1.5"
            >
              <X size={14} aria-hidden="true" />
            </Button>
          </span>
        </div>

        <input
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          placeholder={t('DETAIL.SHELL.EMBEDDED.SEARCH_ALL_PLACEHOLDER')}
          aria-label={t('DETAIL.SHELL.EMBEDDED.SEARCH_ALL_PLACEHOLDER')}
          className={clsx(
            'rounded-lg border border-border bg-surface px-2.5 py-1.5 text-[12px] text-text',
            'placeholder:text-text-tertiary focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary'
          )}
        />

        <div className="min-h-0 flex-1 overflow-y-auto rounded-lg border border-border">
          {isLoading && rows.length === 0 && (
            <p className="p-4 text-sm text-text-tertiary">{t('APP.LOADING')}</p>
          )}
          {!isLoading && rows.length === 0 && (
            <p className="p-4 text-sm text-text-tertiary" data-testid="registry-empty">
              {t('DETAIL.SHELL.EMBEDDED.NO_MATCHES')}
            </p>
          )}
          {grouped.map(([standard, items]) => (
            <section key={standard} data-testid={`registry-group-${standard}`}>
              <div
                className={clsx(
                  'sticky top-0 z-10 flex items-center gap-2 border-b border-border/60',
                  'bg-surface-raised-bg px-2.5 py-1 text-[10px] font-extrabold uppercase tracking-widest text-text-secondary'
                )}
              >
                {standard}
                <span className="font-mono text-text-tertiary">
                  {countByStandard.get(standard) ?? items.length}
                </span>
              </div>
              {items.map((item, index) => {
                const rowKey = `${standard}:${item.path}:${index}`;
                const copied = copiedRow === rowKey;
                return (
                  <Button
                    key={rowKey}
                    variant="unstyled"
                    onPress={() => copyValue(item, rowKey)}
                    aria-label={`${t('DETAIL.SHELL.EMBEDDED.COPY_VALUE')} ${item.path}`}
                    className={clsx(
                      'flex w-full items-start gap-3 border-b border-border/30 px-2.5 py-1 text-left text-[11px]',
                      'transition-colors duration-150 hover:bg-surface',
                      'focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-primary'
                    )}
                  >
                    <span className="min-w-0 flex-1 truncate font-mono text-text-secondary">
                      {item.path}
                    </span>
                    <span className="min-w-0 flex-1 truncate text-text" title={item.value}>
                      {item.value}
                    </span>
                    <span
                      className={clsx(
                        'inline-flex shrink-0 items-center gap-1 text-[10px] font-semibold',
                        copied ? 'text-success' : 'text-primary'
                      )}
                      aria-live="polite"
                    >
                      {copied ? (
                        <Check size={11} aria-hidden="true" />
                      ) : (
                        <Copy size={11} aria-hidden="true" />
                      )}
                      {copied
                        ? t('DETAIL.SHELL.EMBEDDED.COPIED')
                        : t('DETAIL.SHELL.EMBEDDED.COPY_VALUE')}
                    </span>
                  </Button>
                );
              })}
            </section>
          ))}
          {hasNextPage && (
            <div className="p-2">
              <Button
                variant="outline"
                size="sm"
                isDisabled={isFetchingNextPage}
                onPress={() => fetchNextPage()}
                className="w-full justify-center text-[11px]"
              >
                {t('DETAIL.SHELL.EMBEDDED.LOAD_MORE')}
              </Button>
            </div>
          )}
        </div>
      </div>
    </Dialog>
  );
});
