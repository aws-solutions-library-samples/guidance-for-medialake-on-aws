/**
 * AvailableSourceRow — one source the connector could watch, in the add-source dialog:
 * its label and ref, and what can be done with it (watch, preview, already watched, or
 * created by Media Lake). Shared by the flat list and the folder tree.
 */
import { Link } from '@tanstack/react-router';
import { ExternalLink, Eye, Plus } from 'lucide-react';
import { useI18n } from '@/i18n';
import { Button } from '@/shared/components/ui/primitives';
import { PermissionGate } from '@/authorization';
import type { AvailableSource } from '../../types';
import { AvailableFrom } from './AvailableFrom';

export interface AvailableSourceRowProps {
  source: AvailableSource;
  /** What the row shows instead of the source's own label (a translated one). */
  displayLabel?: string;
  watched: boolean;
  /** Where the store's media now begins, for a watched source that reports it. */
  availableFrom?: string;
  /** Set when previews are offered (a type declaring `source_preview`). */
  canPreview: boolean;
  isBusy: boolean;
  onWatch: (source: AvailableSource) => void;
  onPreview: (source: AvailableSource) => void;
}

export function AvailableSourceRow({
  source,
  displayLabel,
  watched,
  availableFrom,
  canPreview,
  isBusy,
  onWatch,
  onPreview,
}: AvailableSourceRowProps) {
  const { t } = useI18n(['settings', 'common']);
  const cut = source.createdByMediaLake;
  const label = displayLabel || source.label || source.sourceRef;
  return (
    <div
      className="flex min-w-0 flex-1 items-center justify-between gap-3 py-2"
      data-testid="available-source"
      aria-disabled={cut ? true : undefined}
    >
      <div className="min-w-0 flex-1">
        <p className="truncate text-sm font-medium text-text">{label}</p>
        {source.description && (
          <p className="truncate text-xs text-text-secondary">{source.description}</p>
        )}
        <p className="truncate font-mono text-[11px] text-text-secondary">{source.sourceRef}</p>
      </div>
      {cut ? (
        <div
          className="flex shrink-0 flex-col items-end gap-0.5 text-right"
          data-testid="available-source-created-by-media-lake"
        >
          <span
            className="text-xs text-text-secondary"
            title={t('CONNECTORS.SOURCES.CREATED_BY_MEDIA_LAKE_HINT')}
          >
            {t('CONNECTORS.SOURCES.CREATED_BY_MEDIA_LAKE', {
              origin: cut.originLabel || cut.originSourceRef || source.label,
            })}
          </span>
          {cut.assetId && (
            <Link
              to="/assets/$assetId"
              params={{ assetId: cut.assetId }}
              className="inline-flex items-center gap-1 rounded px-1 text-xs text-primary hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary"
            >
              <ExternalLink className="h-3 w-3" aria-hidden="true" />
              {t('CONNECTORS.SOURCES.OPEN_ASSET')}
            </Link>
          )}
        </div>
      ) : watched ? (
        <div className="flex shrink-0 items-center gap-2">
          {canPreview && <PreviewButton label={label} onPress={() => onPreview(source)} />}
          <div className="flex flex-col items-end gap-0.5 text-right">
            <span className="text-xs text-text-secondary">
              {t('CONNECTORS.SOURCES.ALREADY_WATCHED')}
            </span>
            <AvailableFrom ns={availableFrom} />
          </div>
        </div>
      ) : (
        <div className="flex shrink-0 items-center gap-1">
          {canPreview && <PreviewButton label={label} onPress={() => onPreview(source)} />}
          <Button
            size="sm"
            variant="outline"
            onPress={() => onWatch(source)}
            isDisabled={isBusy}
            aria-label={t('CONNECTORS.SOURCES.WATCH_ARIA', { label })}
          >
            <Plus className="mr-1 h-3.5 w-3.5" aria-hidden="true" />
            {t('CONNECTORS.SOURCES.WATCH')}
          </Button>
        </div>
      )}
    </div>
  );
}

/** Preview, offered only to a holder of `connectors:create` (the preview routes need it). */
function PreviewButton({ label, onPress }: { label: string; onPress: () => void }) {
  const { t } = useI18n(['settings']);
  return (
    <PermissionGate action="create" subject="Connector">
      <Button
        size="sm"
        variant="ghost"
        onPress={onPress}
        aria-label={t('CONNECTORS.SOURCES.PREVIEW_ARIA', { label })}
        data-testid="available-source-preview"
      >
        <Eye className="mr-1 h-3.5 w-3.5" aria-hidden="true" />
        {t('CONNECTORS.SOURCES.PREVIEW')}
      </Button>
    </PermissionGate>
  );
}
