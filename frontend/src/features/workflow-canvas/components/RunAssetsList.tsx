/**
 * RunAssetsList — the assets a run touched, by name, folded away until wanted.
 *
 * The execution record carries asset ids only, so the list used to be a column of
 * opaque ids. Each asset's title is looked up and shown in their place, with the
 * id kept beside it for the reader who needs to quote it.
 *
 * The lookups are one request per asset, so they wait for the section to be
 * OPENED: a panel the reader never expands costs nothing. A title that cannot be
 * read (no permission, since deleted) leaves the id on its own, so the row still
 * says which asset it was.
 */

import { useState } from 'react';
import { Play } from 'lucide-react';
import { useI18n } from '@/i18n';
import { useAssetTitles } from '@/features/entities/api/assetTitles';

export interface RunAssetsListProps {
  assetIds: readonly string[];
  /** Open the playable preview for one asset. */
  onPreview: (assetId: string) => void;
}

export function RunAssetsList({ assetIds, onPreview }: RunAssetsListProps) {
  const { t } = useI18n('workflows');
  const [open, setOpen] = useState(false);
  // Nothing is looked up while the section is shut.
  const titles = useAssetTitles(open ? assetIds : []);

  return (
    <details
      className="border-t border-border pt-3"
      data-testid="replay-node-assets"
      onToggle={(event) => setOpen(event.currentTarget.open)}
    >
      <summary className="cursor-pointer text-sm font-medium text-text">
        {t('PIPELINES.EXECUTIONS.TABLE.ASSETS')}
        <span className="ml-1.5 text-xs font-normal text-text-secondary">{assetIds.length}</span>
      </summary>
      {assetIds.length === 0 ? (
        <p className="mt-2 text-sm text-text-secondary">
          {t('PIPELINES.EXECUTIONS.TABLE.ASSETS_NONE')}
        </p>
      ) : (
        <ul className="mt-2 space-y-1.5">
          {assetIds.map((assetId) => (
            <li key={assetId}>
              <button
                type="button"
                onClick={() => onPreview(assetId)}
                className="inline-flex max-w-full items-center gap-1.5 rounded-lg border border-border px-2.5 py-1 text-left text-xs text-text transition-colors hover:bg-surface-bg-hover"
                data-testid="run-asset"
              >
                <Play size={13} className="shrink-0" aria-hidden="true" />
                {titles[assetId] ? (
                  <span className="flex min-w-0 flex-col">
                    <span className="truncate" data-testid="run-asset-title">
                      {titles[assetId]}
                    </span>
                    <span className="truncate font-mono text-[10px] text-text-tertiary">
                      {assetId}
                    </span>
                  </span>
                ) : (
                  <span className="truncate font-mono">{assetId}</span>
                )}
              </button>
            </li>
          ))}
        </ul>
      )}
    </details>
  );
}
