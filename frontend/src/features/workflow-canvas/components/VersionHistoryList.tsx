/**
 * VersionHistoryList — every version of a node, newest first: version, change kind,
 * release date and notes. Shared by Settings › Nodes' version history dialog and the
 * node settings panel's Docs › Change Log.
 *
 * The dates come from each version's release.yaml (the day it was released), not from
 * when this environment first seeded it.
 */

import type { ReactNode } from 'react';
import { useI18n } from '@/i18n';
import { toKeySegment } from '@/i18n/keySegment';
import { Chip, type ChipVariant } from '@/shared/components/ui/primitives';
import { MarkdownBody } from '@/shared/components/ui/markdown';
import { formatReleaseDate } from '@/shared/utils';
import type { VersionSummary } from '../api/nodeTypes';
import { localizedReleaseNotes } from '../utils/localizedManifestText';

type HistoryVersion = Pick<
  VersionSummary,
  'version' | 'changeKind' | 'breaking' | 'releasedAt' | 'releaseNotes' | 'translations'
>;

export interface VersionHistoryListProps {
  versions: readonly HistoryVersion[];
  /** Chips after the version number (Latest, Used by this step). */
  badges?: (version: string) => ReactNode;
  /** An action at the end of a row (Update to x). */
  action?: (version: string) => ReactNode;
  className?: string;
}

function kindVariant(kind: string, breaking?: boolean | null): ChipVariant {
  if (breaking || kind === 'breaking') return 'danger';
  if (kind === 'dependency-bump') return 'default';
  if (kind === 'fix') return 'warning';
  return 'success';
}

export function VersionHistoryList({
  versions,
  badges,
  action,
  className,
}: VersionHistoryListProps) {
  const { t, currentLanguage } = useI18n('settings');
  return (
    <ol className={className ?? 'space-y-4'}>
      {versions.map((v) => {
        const kind = v.changeKind ?? '';
        const notes = localizedReleaseNotes(v, currentLanguage);
        return (
          <li
            key={v.version}
            data-version={v.version}
            className="rounded border border-[var(--color-border)] p-3"
          >
            <div className="flex flex-wrap items-center gap-2">
              <span className="font-mono text-sm font-semibold tabular-nums">{v.version}</span>
              {badges?.(v.version)}
              {kind && (
                <Chip variant={kindVariant(kind, v.breaking)} size="sm">
                  {t(`NODES.CHANGE_KIND.${toKeySegment(kind)}`)}
                </Chip>
              )}
              {v.releasedAt && (
                <span className="text-xs text-[var(--color-text-secondary)]">
                  {t('NODES.VERSION_HISTORY_RELEASED', { date: formatReleaseDate(v.releasedAt) })}
                </span>
              )}
              {action && <span className="ml-auto">{action(v.version)}</span>}
            </div>
            {notes ? (
              <div className="mt-2">
                <MarkdownBody compact>{notes}</MarkdownBody>
              </div>
            ) : (
              <p className="mt-2 text-sm text-[var(--color-text-secondary)]">
                {t('NODES.VERSION_HISTORY_NO_NOTES')}
              </p>
            )}
            {kind === 'dependency-bump' && (
              <p className="mt-1 text-xs text-[var(--color-text-secondary)]">
                {t('NODES.DEPENDENCY_BUMP_HINT')}
              </p>
            )}
          </li>
        );
      })}
    </ol>
  );
}
