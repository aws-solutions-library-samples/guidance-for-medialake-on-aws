/**
 * AssetMetadataTab — whole-asset, namespaced, versioned metadata.
 *
 * Shared {@link PanelSectionToolbar} (filter + collapse/expand + All/Identity/
 * Namespaces chips) · Identity card (AssetCore) · one collapsible card per
 * namespace from the alias-resolved read · attribution line. Rights &
 * lifecycle is schema-conditional and deferred server-side — per the null-hidden
 * rule it renders NO card until a rights schema ships.
 */

import { memo, useMemo, useState } from 'react';
import { useI18n } from '@/i18n';
import {
  ALL_CHIP_ID,
  PanelSectionToolbar,
  useDisclosureCommander,
} from '@/shared/components/panel';
import { formatDate } from '@/shared/utils';
import { useConnector } from '@/features/connectors/api';
import { useUserLabels } from '@/shared/hooks/useUserLabels';
import { useAssetMetadataRead } from '../../../api/metadata';
import { useNamespaceCatalog, useNamespaceFieldTexts } from '../../../api/namespace-catalog';
import { GeneratedByCard } from './GeneratedByCard';
import { IdentityCard } from './IdentityCard';
import { NamespaceCard } from './NamespaceCard';
import { VersionHistoryPanel } from './VersionHistoryPanel';
import { addedByLabel, identityMatches, namespaceMatches, splitBase } from './metadata-model';
import type { Asset } from '../../../types';

export interface AssetMetadataTabProps {
  asset: Asset;
}

/** Which group of cards the chip row is narrowing to. */
type SectionFilter = typeof ALL_CHIP_ID | 'identity' | 'namespaces';

export const AssetMetadataTab = memo(function AssetMetadataTab({ asset }: AssetMetadataTabProps) {
  const { t } = useI18n(['assets']);
  const [query, setQuery] = useState('');
  // A one-shot command, not a persistent override: see useDisclosureCommand for
  // why a `boolean | null` prop left every card header dead after collapse-all.
  const { command: disclosure, collapseAll, expandAll } = useDisclosureCommander();
  // These chips used to be scroll-to-anchor jump links that never rendered as
  // selected — the same pill affordance as every other rail's filter chips, with
  // entirely different behaviour. They now filter, like the rest.
  const [section, setSection] = useState<SectionFilter>(ALL_CHIP_ID);
  // The namespace whose version-history slide-over is open (null = closed), and
  // the version to land on with its provenance expanded (null = production).
  const [history, setHistory] = useState<{ namespace: string; version: number | null } | null>(
    null
  );
  const historyNamespace = history?.namespace ?? null;
  const openHistory = (namespace: string, version?: number) =>
    setHistory({ namespace, version: version ?? null });

  // Who added the asset. A connector-discovered asset registers with NO user
  // (`createdBy` is empty) but does record the connector, so name that instead
  // of showing `—` — "Added by Media Lake intake" is true; a dash reads as
  // "nobody recorded it". Only fetched when there is a connector to name.
  const connectorId = asset.createdBy ? undefined : (asset.connectorId ?? undefined);
  const { data: connector } = useConnector(connectorId, {
    // Decorative name for an asset a connector added; without the right, the id label stays.
    expectedStatuses: [403],
  });
  const { resolveUser } = useUserLabels();
  const addedBy = addedByLabel(
    // A person by name, not by id — the same resolver every review surface uses.
    { ...asset, createdBy: asset.createdBy ? resolveUser(asset.createdBy) : asset.createdBy },
    connector?.name,
    t('DETAIL.SHELL.METADATA.ADDED_BY_CONNECTOR')
  );

  const { data: read, isLoading } = useAssetMetadataRead(asset.assetId);
  // Display names + write modes for governed namespaces. Purely decorative:
  // one shared call, and cards fall back to the machine key when it is absent.
  const { byNamespace: namespaceCatalog } = useNamespaceCatalog();

  const historyActiveVersion =
    read?.namespaces.find((n) => n.namespace === historyNamespace)?.activeVersion ?? null;
  const historyCatalog = historyNamespace ? namespaceCatalog.get(historyNamespace) : undefined;
  const historySchemaLabel = historyCatalog?.blockId
    ? `${historyCatalog.blockId}${historyCatalog.latestMajor != null ? ` · v${historyCatalog.latestMajor}` : ''}`
    : undefined;

  // The labels and formats each card draws its fields with, so the filter searches what is seen.
  const namespaceKeys = useMemo(() => (read?.namespaces ?? []).map((n) => n.namespace), [read]);
  const fieldTexts = useNamespaceFieldTexts(namespaceKeys);

  const namespaces = useMemo(() => {
    // Description and tags (`descriptive.base`) live on the Identity card with the title, so
    // that namespace is left out of this list instead of being shown twice.
    const entries = splitBase(read?.namespaces ?? []).others;
    return entries.filter((entry) =>
      namespaceMatches(
        entry.namespace,
        read?.metadata?.[entry.namespace] ?? {},
        query,
        namespaceCatalog.get(entry.namespace)?.displayName,
        fieldTexts.get(entry.namespace)
      )
    );
  }, [read, query, namespaceCatalog, fieldTexts]);
  const baseEntry = useMemo(() => splitBase(read?.namespaces ?? []).base, [read]);

  const showIdentity =
    section !== 'namespaces' &&
    identityMatches(query, {
      title: asset.name,
      description: asset.description,
      tags: asset.tags,
    });
  const showNamespaces = section !== 'identity';

  return (
    <div className="flex flex-col gap-4 pb-2">
      <PanelSectionToolbar
        query={query}
        onQueryChange={setQuery}
        filterPlaceholder={t('DETAIL.SHELL.METADATA.FILTER_PLACEHOLDER')}
        onCollapseAll={collapseAll}
        onExpandAll={expandAll}
        chips={[
          { id: 'identity', label: t('DETAIL.SHELL.METADATA.CHIP_IDENTITY') },
          { id: 'namespaces', label: t('DETAIL.SHELL.METADATA.CHIP_NAMESPACES') },
        ]}
        activeChip={section}
        onChipChange={(id) => setSection(id as SectionFilter)}
        chipGroupLabel={t('DETAIL.SHELL.METADATA.CHIP_GROUP_LABEL')}
      />

      {showIdentity && (
        <IdentityCard
          asset={asset}
          disclosure={disclosure}
          baseEntry={baseEntry}
          onOpenHistory={openHistory}
        />
      )}

      {/* How a generated asset was made — its original representation's stamp. */}
      {section !== 'namespaces' && !query && (
        <GeneratedByCard asset={asset} disclosure={disclosure} />
      )}

      {showNamespaces && (
        <div id="am-namespaces" className="flex flex-col gap-5">
          {isLoading && <p className="p-2 text-sm text-text-tertiary">{t('APP.LOADING')}</p>}
          {!isLoading && namespaces.length === 0 && !query && (
            <p className="p-2 text-sm text-text-tertiary" data-testid="metadata-empty">
              {t('DETAIL.SHELL.METADATA.NO_NAMESPACES')}
            </p>
          )}
          {namespaces.map((entry) => (
            <NamespaceCard
              key={entry.namespace}
              assetId={asset.assetId}
              entry={entry}
              values={read?.metadata?.[entry.namespace] ?? {}}
              catalog={namespaceCatalog.get(entry.namespace)}
              disclosure={disclosure}
              onOpenHistory={openHistory}
            />
          ))}
        </div>
      )}

      <VersionHistoryPanel
        assetId={asset.assetId}
        namespace={historyNamespace}
        activeVersion={historyActiveVersion}
        focusVersion={history?.version ?? null}
        schemaLabel={historySchemaLabel}
        onClose={() => setHistory(null)}
      />

      {/* Attribution line */}
      <div className="flex flex-wrap items-center gap-2 border-t border-border pt-2 text-[10px] text-text-tertiary">
        <span data-testid="asset-added-by">
          {t('DETAIL.SHELL.METADATA.ADDED_BY', {
            user: addedBy,
            // Locale-aware + timezone-correct. Slicing the raw UTC ISO string
            // rendered a fixed YYYY-MM-DD that ignored the user's locale and
            // could show the wrong calendar day outside UTC.
            date: formatDate(asset.createdAt) || '—',
          })}
        </span>
        {asset.updatedAt && (
          <span className="ml-auto">
            {t('DETAIL.SHELL.METADATA.LAST_EDITED', { date: formatDate(asset.updatedAt) })}
          </span>
        )}
      </div>
    </div>
  );
});
