/**
 * ConnectorExplorer — browse a connected bucket.
 *
 * Folders-first prefix tree with breadcrumb navigation, an objects table with storage class +
 * inline registration status (connector overlay), server-side key search, and lazy pagination
 * (load more per prefix — never the whole bucket). Read-write contexts add path management
 * (include or exclude the current prefix in the connector's key filter) and, when the connector
 * may write to the bucket, folder creation.
 *
 * Still S3's: it is offered by the `browse` capability and reads the S3 settings —
 * `config.bucketName`, `config.uploadPermission`, `config.prefixFilter` — itself.
 */

import { useMemo, useState } from 'react';
import { Button, Input, Spinner, Surface, toast } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import { logger } from '@/utils/logger';
import { Folder, FolderPlus, Search } from 'lucide-react';
import { clsx } from 'clsx';
import { useCreateFolder, useExplorerObjectsInfinite, useManagePrefix } from '../../api';
import { hasCapability } from '../../model/settings';
import type { Connector, ExplorerFolder, ExplorerObjectRow, PrefixFilterLists } from '../../types';
import { RegistrationStatusCell } from './RegistrationStatusCell';
import { objectStorageUri } from './storageUri';

export interface ConnectorExplorerProps {
  connector: Connector;
  /** Read-write contexts expose path management + folder creation. */
  readWrite?: boolean;
}

/** The connector's key filter lists, read from its settings (empty when unset). */
function keyFilter(connector: Connector): PrefixFilterLists {
  const raw = connector.config?.prefixFilter as Partial<PrefixFilterLists> | undefined;
  const list = (value: unknown) =>
    Array.isArray(value) ? value.filter((item): item is string => typeof item === 'string') : [];
  return { include: list(raw?.include), exclude: list(raw?.exclude) };
}

function formatBytes(bytes: number): string {
  if (!bytes) return '0 B';
  const units = ['B', 'KB', 'MB', 'GB', 'TB'];
  const i = Math.min(Math.floor(Math.log(bytes) / Math.log(1024)), units.length - 1);
  return `${(bytes / 1024 ** i).toFixed(i === 0 ? 0 : 1)} ${units[i]}`;
}

function breadcrumbs(prefix: string): { label: string; prefix: string }[] {
  const crumbs = [{ label: 'root', prefix: '' }];
  const segments = prefix.split('/').filter(Boolean);
  let acc = '';
  for (const seg of segments) {
    acc += `${seg}/`;
    crumbs.push({ label: seg, prefix: acc });
  }
  return crumbs;
}

export function ConnectorExplorer({ connector, readWrite = false }: ConnectorExplorerProps) {
  const { t } = useI18n(['settings', 'common']);
  const connectorId = connector.connectorId;

  const [prefix, setPrefix] = useState('');
  const [searchInput, setSearchInput] = useState('');
  const [appliedSearch, setAppliedSearch] = useState('');
  const [newFolder, setNewFolder] = useState('');

  const { data, isLoading, isFetchingNextPage, hasNextPage, fetchNextPage } =
    useExplorerObjectsInfinite(connectorId, {
      prefix,
      search: appliedSearch || undefined,
    });
  const createFolder = useCreateFolder();
  const managePrefix = useManagePrefix();

  // Flatten the infinite-query pages, deduped by prefix/key (TanStack owns the accumulation).
  const { folders, objects } = useMemo(() => {
    const pages = data?.pages ?? [];
    const seenF = new Set<string>();
    const seenO = new Set<string>();
    const fl: ExplorerFolder[] = [];
    const ob: ExplorerObjectRow[] = [];
    for (const page of pages) {
      for (const f of page.folders) {
        if (!seenF.has(f.prefix)) {
          seenF.add(f.prefix);
          fl.push(f);
        }
      }
      for (const o of page.objects) {
        if (!seenO.has(o.key)) {
          seenO.add(o.key);
          ob.push(o);
        }
      }
    }
    return { folders: fl, objects: ob };
  }, [data]);

  const crumbs = useMemo(() => breadcrumbs(prefix), [prefix]);
  const filter = keyFilter(connector);
  const isIncluded = !!prefix && filter.include.includes(prefix);
  const isExcluded = !!prefix && filter.exclude.includes(prefix);
  // A folder is a zero-byte object written into the bucket: only for a connector that
  // can upload and was created with write access.
  const canWriteObjects =
    hasCapability(connector, 'upload') && connector.config?.uploadPermission === 'read_write';

  const handleCreateFolder = () => {
    const target = `${prefix}${newFolder.trim()}`;
    createFolder.mutate(
      { connectorId, prefix: target },
      {
        onSuccess: () => {
          toast.success(t('CONNECTORS.EXPLORER.FOLDER_CREATED'));
          setNewFolder('');
        },
        onError: (err) => {
          logger.error('[ConnectorExplorer] Create folder failed', { error: err });
          toast.error(t('CONNECTORS.EXPLORER.FOLDER_FAILED'));
        },
      }
    );
  };

  /** Add the current prefix to `list`, or take it off again. */
  const handleManagePrefix = (action: 'add' | 'remove', list: 'include' | 'exclude') => {
    managePrefix.mutate(
      { connectorId, action, prefix, list },
      {
        onSuccess: () => toast.success(t('CONNECTORS.EXPLORER.PREFIX_UPDATED')),
        onError: (err) => {
          logger.error('[ConnectorExplorer] Manage prefix failed', { error: err });
          toast.error(t('CONNECTORS.EXPLORER.PREFIX_FAILED'));
        },
      }
    );
  };

  return (
    <div className="space-y-4">
      {/* Breadcrumb + search */}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <nav className="flex flex-wrap items-center gap-1 text-sm" aria-label="breadcrumb">
          {crumbs.map((c, i) => (
            <span key={c.prefix} className="flex items-center gap-1">
              {i > 0 && <span className="text-text-tertiary">/</span>}
              <button
                type="button"
                onClick={() => setPrefix(c.prefix)}
                className={clsx(
                  'rounded px-1 hover:underline',
                  i === crumbs.length - 1 ? 'font-medium text-text' : 'text-text-secondary'
                )}
              >
                {c.label === 'root' ? t('CONNECTORS.EXPLORER.ROOT') : c.label}
              </button>
            </span>
          ))}
        </nav>
        <form
          className="flex items-center gap-2"
          onSubmit={(e) => {
            e.preventDefault();
            setAppliedSearch(searchInput.trim());
          }}
        >
          <Input
            aria-label={t('CONNECTORS.EXPLORER.SEARCH')}
            placeholder={t('CONNECTORS.EXPLORER.SEARCH')}
            value={searchInput}
            onChange={setSearchInput}
            className="w-56"
          />
          <Button type="submit" variant="ghost" aria-label={t('CONNECTORS.EXPLORER.SEARCH')}>
            <Search className="h-4 w-4" />
          </Button>
        </form>
      </div>

      {/* Read-write path management */}
      {readWrite && (
        <Surface variant="card" className="flex flex-wrap items-center gap-3 p-3">
          {/* The key filter: a key is ingested when it matches an include pattern (or
              include is empty) and no exclude pattern. */}
          <Button
            size="sm"
            variant="ghost"
            onPress={() => handleManagePrefix(isIncluded ? 'remove' : 'add', 'include')}
            isDisabled={managePrefix.isPending || !prefix}
          >
            {isIncluded
              ? t('CONNECTORS.EXPLORER.STOP_INCLUDING_PREFIX')
              : t('CONNECTORS.EXPLORER.INCLUDE_PREFIX')}
          </Button>
          <Button
            size="sm"
            variant="ghost"
            onPress={() => handleManagePrefix(isExcluded ? 'remove' : 'add', 'exclude')}
            isDisabled={managePrefix.isPending || !prefix}
          >
            {isExcluded
              ? t('CONNECTORS.EXPLORER.STOP_EXCLUDING_PREFIX')
              : t('CONNECTORS.EXPLORER.EXCLUDE_PREFIX')}
          </Button>
          {canWriteObjects && (
            <div className="flex flex-1 items-center gap-2">
              <Input
                aria-label={t('CONNECTORS.EXPLORER.NEW_FOLDER')}
                placeholder={t('CONNECTORS.EXPLORER.NEW_FOLDER')}
                value={newFolder}
                onChange={setNewFolder}
                className="min-w-40 flex-1"
              />
              <Button
                size="sm"
                onPress={handleCreateFolder}
                isDisabled={!newFolder.trim() || createFolder.isPending}
                className="bg-primary text-text-on-primary"
              >
                <FolderPlus className="mr-1 h-4 w-4" />
                {t('CONNECTORS.EXPLORER.CREATE_FOLDER')}
              </Button>
            </div>
          )}
        </Surface>
      )}

      {/* Listing */}
      <Surface variant="card" className="p-2">
        {isLoading && objects.length === 0 && folders.length === 0 ? (
          <div className="flex justify-center p-8">
            <Spinner size="sm" />
          </div>
        ) : folders.length === 0 && objects.length === 0 ? (
          <p className="p-6 text-center text-sm text-text-secondary">
            {t('CONNECTORS.EXPLORER.EMPTY')}
          </p>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-sm">
              <thead>
                <tr className="border-b border-border text-left text-xs text-text-secondary">
                  <th className="py-2 pr-3">{t('CONNECTORS.EXPLORER.NAME')}</th>
                  <th className="py-2 pr-3">{t('CONNECTORS.EXPLORER.SIZE')}</th>
                  <th className="py-2 pr-3">{t('CONNECTORS.EXPLORER.STORAGE_CLASS')}</th>
                  <th className="py-2">{t('CONNECTORS.EXPLORER.REGISTRATION')}</th>
                </tr>
              </thead>
              <tbody>
                {folders.map((f) => (
                  <tr key={f.prefix} className="border-b border-border/50">
                    <td className="py-2 pr-3">
                      <button
                        type="button"
                        onClick={() => setPrefix(f.prefix)}
                        className="flex items-center gap-2 text-text hover:underline"
                      >
                        <Folder className="h-4 w-4 text-primary" />
                        {f.name}/
                      </button>
                    </td>
                    <td className="py-2 pr-3 text-text-tertiary">—</td>
                    <td className="py-2 pr-3 text-text-tertiary">—</td>
                    <td className="py-2 text-text-tertiary">—</td>
                  </tr>
                ))}
                {objects.map((o) => (
                  <tr key={o.key} className="border-b border-border/50">
                    <td className="py-2 pr-3 font-mono text-xs text-text" title={o.key}>
                      <span className="block max-w-[24rem] truncate">{o.name}</span>
                    </td>
                    <td className="py-2 pr-3 text-text-secondary">{formatBytes(o.size)}</td>
                    <td className="py-2 pr-3 text-text-secondary">{o.storageClass}</td>
                    <td className="py-2">
                      <RegistrationStatusCell
                        connectorId={connectorId}
                        storageUri={objectStorageUri(connector, o.key)}
                      />
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Surface>

      {hasNextPage ? (
        <div className="flex justify-center">
          <Button
            variant="ghost"
            onPress={() => fetchNextPage()}
            isPending={isFetchingNextPage}
            isDisabled={isFetchingNextPage}
          >
            {t('CONNECTORS.EXPLORER.LOAD_MORE')}
          </Button>
        </div>
      ) : null}
    </div>
  );
}
