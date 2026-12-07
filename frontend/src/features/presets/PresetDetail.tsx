/**
 * PresetDetail — the drawer a library row opens.
 *
 * The library grid can only show what fits in a column. The three questions it
 * cannot answer are the ones that decide whether a preset is the right one:
 *
 * - **what does it actually set?** — the resolved configuration, and whether it is
 *   an overlay (`partial`) or a wholesale replacement, because the same JSON means
 *   different things under the two;
 * - **where does it apply?** — `nodeVersionRange` vs `targetNodeVersion`. A preset
 *   pinned to `2.0.0` is invisible in a `3.x` node's picker, which looks like a bug
 *   from the grid;
 * - **where did it come from?** — `copiedFrom` provenance, so a tenant copy of a
 *   shared preset can be traced back to what it diverged from.
 *
 * The versions tab exists because `usePresetVersions` was already built and had no
 * consumer: the immutable history of a system/platform preset was fetched by
 * nothing. Tenant presets have no version history by construction (they are mutable
 * with a `revision` counter), so the tab is hidden rather than shown empty — an
 * empty "Versions" tab reads as "the history failed to load".
 */

import { useMemo, useState } from 'react';
import { Link } from '@tanstack/react-router';
import {
  Badge,
  Button,
  Chip,
  Spinner,
  Tab,
  TabList,
  TabPanel,
  Tabs,
} from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import { localizePreset } from '@/features/workflow-canvas/utils/localizedManifestText';
import { formatDate, formatDateTime, formatTimestampFull } from '@/shared/utils/format';
import { usePreset, usePresetVersions } from '@/features/workflow-canvas/api/presetHooks';
import type { NodePreset, PresetOrigin } from '@/features/workflow-canvas/api/presetTypes';
import { sunsetState } from '@/features/workflow-canvas/api/presetTypes';
import { usePresetUsage } from './usePresetUsage';

const ORIGIN_BADGE: Record<PresetOrigin, 'primary' | 'success' | 'default'> = {
  system: 'primary',
  platform: 'success',
  tenant: 'default',
};

/**
 * Stand-in subject while the preset is still loading.
 *
 * `usePresetUsage` builds a query key from the preset, and hooks cannot be called
 * conditionally — so it needs *a* subject on the first render. This one is never
 * queried (the hook is disabled until a preset exists) and its ids are deliberately
 * unusable rather than plausible.
 */
const EMPTY_USAGE_SUBJECT = { presetId: '', origin: 'tenant' } as NodePreset;

export interface PresetDetailProps {
  nodeId: string;
  presetId: string;
  /**
   * The row that was clicked, if any. Rendered immediately while the read-by-id
   * refreshes, so opening the drawer is not a spinner on data already on screen.
   * The fetched record wins once it arrives — it is the only source of `deleted`.
   */
  initialPreset?: NodePreset;
  onEdit?: (preset: NodePreset) => void;
  onCopy?: (preset: NodePreset) => void;
}

function Row({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="grid grid-cols-[10rem_1fr] gap-2 py-1.5 text-sm">
      <dt className="text-text-secondary">{label}</dt>
      <dd className="min-w-0 break-words text-text">{children}</dd>
    </div>
  );
}

export function PresetDetail({
  nodeId,
  presetId,
  initialPreset,
  onEdit,
  onCopy,
}: PresetDetailProps) {
  const { t, currentLanguage } = useI18n(['workflows', 'common']);
  const query = usePreset(nodeId, presetId);
  const preset = query.data ?? initialPreset;

  const isShared = preset?.origin === 'system' || preset?.origin === 'platform';
  const [tab, setTab] = useState<string>('overview');
  const sunset = sunsetState(preset ?? {});
  // Usage count — informational, and it turns the "used by" link from an
  // invitation into an answer. Only asked for once there is a preset to ask about.
  const usage = usePresetUsage(preset ?? EMPTY_USAGE_SUBJECT, Boolean(preset));
  // The filtered pipelines list, keyed on the exact `presetId@origin` the search
  // projection stores (a tenant copy is not usage of the shared preset it came from).
  const usedByLink = {
    to: '/workflows/pipelines' as const,
    search: {
      usesPreset: `${(preset ?? EMPTY_USAGE_SUBJECT).presetId}@${(preset ?? EMPTY_USAGE_SUBJECT).origin}`,
    },
  };

  // Only fetched for the planes that HAVE versions; a tenant preset's history
  // endpoint would return an empty list and the tab is hidden anyway.
  const versions = usePresetVersions(nodeId, isShared ? presetId : null);

  const configJson = useMemo(
    () => JSON.stringify(preset?.configuration ?? {}, null, 2),
    [preset?.configuration]
  );

  if (!preset) {
    if (query.isError) {
      return (
        <p className="p-6 text-sm text-danger" role="alert">
          {t('PRESETS.MANAGEMENT.DETAIL_ERROR')}
        </p>
      );
    }
    return (
      <div className="flex justify-center p-12" data-testid="preset-detail-loading">
        <Spinner size="lg" label={t('PRESETS.MANAGEMENT.LOADING')} />
      </div>
    );
  }

  // Shown text in the reader's language; edits and requests use `preset` itself.
  const shown = localizePreset(preset, currentLanguage);

  return (
    <div className="flex flex-col gap-4 p-1" data-testid="preset-detail">
      <div className="border-b border-border pb-3">
        <div className="flex flex-wrap items-center gap-2">
          <h2 className="text-lg font-semibold text-text">{shown.name}</h2>
          <Badge variant={ORIGIN_BADGE[preset.origin]}>
            {t(`PRESETS.ORIGIN.${preset.origin.toUpperCase()}`)}
          </Badge>
          {preset.partial && (
            <Chip size="sm" color="default">
              {t('PRESETS.PICKER.PARTIAL_BADGE')}
            </Chip>
          )}
          {preset.deprecated && (
            <Chip size="sm" color="warning">
              {t('PRESETS.MANAGEMENT.DEPRECATED_BADGE')}
            </Chip>
          )}
          {/* Shown even when deprecated: in the drawer there is room for both, and
              "withdrawn, and support formally ends on the 1st" is two facts a reader
              deciding whether to migrate needs, not one. */}
          {sunset !== 'none' && (
            <Chip size="sm" color={sunset === 'elapsed' ? 'danger' : 'warning'}>
              {t(
                sunset === 'elapsed'
                  ? 'PRESETS.MANAGEMENT.SUNSET_ELAPSED_BADGE'
                  : 'PRESETS.MANAGEMENT.SUNSET_BADGE'
              )}
            </Chip>
          )}
          {/* A tombstone is reachable here by deep link, and saying so is the whole
              reason delete is a soft delete: a pipeline's provenance chip can still
              name its source. */}
          {preset.deleted && (
            <Chip size="sm" color="danger">
              {t('PRESETS.MANAGEMENT.DELETED_BADGE')}
            </Chip>
          )}
        </div>
        {shown.description && (
          <p className="mt-1 text-sm text-text-secondary">{shown.description}</p>
        )}
      </div>

      <Tabs selectedKey={tab} onSelectionChange={(key) => setTab(String(key))}>
        <TabList aria-label={t('PRESETS.MANAGEMENT.DETAIL_TABS')}>
          <Tab id="overview">{t('PRESETS.MANAGEMENT.TAB_OVERVIEW')}</Tab>
          <Tab id="configuration">{t('PRESETS.MANAGEMENT.TAB_CONFIGURATION')}</Tab>
          {isShared && <Tab id="versions">{t('PRESETS.MANAGEMENT.TAB_VERSIONS')}</Tab>}
        </TabList>

        <TabPanel id="overview">
          <dl className="mt-3 divide-y divide-border">
            <Row label={t('PRESETS.MANAGEMENT.COLUMN_NODE')}>
              <span className="font-mono text-xs">{preset.nodeId}</span>
            </Row>
            {/* The two version fields are DIFFERENT questions and are shown as
                such: the range decides which node versions may use the preset, the
                target records the one it was authored against. */}
            <Row label={t('PRESETS.MANAGEMENT.DETAIL_APPLIES_TO')}>
              <span className="font-mono text-xs">{preset.nodeVersionRange}</span>
            </Row>
            <Row label={t('PRESETS.MANAGEMENT.DETAIL_AUTHORED_AGAINST')}>
              <span className="font-mono text-xs">{preset.targetNodeVersion}</span>
            </Row>
            <Row label={t('PRESETS.MANAGEMENT.COLUMN_VERSION')}>
              {preset.origin === 'tenant'
                ? t('PRESETS.PROVENANCE.REVISION', { revision: preset.revision })
                : preset.latestVersion
                  ? t('PRESETS.PROVENANCE.VERSION', { version: preset.latestVersion })
                  : '—'}
            </Row>
            <Row label={t('PRESETS.MANAGEMENT.DETAIL_MERGE_MODE')}>
              {preset.partial
                ? t('PRESETS.MANAGEMENT.DETAIL_MERGE_PARTIAL')
                : t('PRESETS.MANAGEMENT.DETAIL_MERGE_FULL')}
            </Row>
            <Row label={t('PRESETS.MANAGEMENT.COLUMN_TAGS')}>
              {preset.tags.length === 0 ? (
                '—'
              ) : (
                <span className="flex flex-wrap gap-1">
                  {preset.tags.map((tag) => (
                    <Chip key={tag} size="sm" color="default">
                      {tag}
                    </Chip>
                  ))}
                </span>
              )}
            </Row>
            {preset.copiedFrom && (
              <Row label={t('PRESETS.MANAGEMENT.DETAIL_COPIED_FROM')}>
                <span className="font-mono text-xs">
                  {t(`PRESETS.ORIGIN.${preset.copiedFrom.origin.toUpperCase()}`)} ·{' '}
                  {preset.copiedFrom.presetId}
                  {preset.copiedFrom.version ? ` · v${preset.copiedFrom.version}` : ''}
                </span>
              </Row>
            )}
            {/* The row is present only when there IS an announcement. An always-on
                "Sunset: —" row would put a withdrawal notice in front of every reader
                of every healthy preset. */}
            {sunset !== 'none' && (
              <Row label={t('PRESETS.MANAGEMENT.DETAIL_SUNSET')}>
                <span data-testid="preset-detail-sunset">
                  {/* A sunset is a DATE ("goes away on the 30th"), so it reads as one. */}
                  <time
                    dateTime={preset.sunsetAt ?? undefined}
                    title={formatTimestampFull(preset.sunsetAt)}
                  >
                    {formatDate(preset.sunsetAt)}
                  </time>
                  {sunset === 'elapsed' && (
                    <span className="ml-2 text-xs text-danger">
                      {t('PRESETS.MANAGEMENT.SUNSET_ELAPSED_HINT')}
                    </span>
                  )}
                </span>
                {preset.sunsetNote && (
                  <p className="mt-1 text-xs text-text-secondary">{preset.sunsetNote}</p>
                )}
              </Row>
            )}
            <Row label={t('PRESETS.MANAGEMENT.DETAIL_CREATED_BY')}>{preset.createdBy}</Row>
            <Row label={t('PRESETS.MANAGEMENT.COLUMN_UPDATED')}>
              {/* Through the shared formatters, never the wire string: every timestamp
                  on the wire is UTC ISO-8601, which is unreadable and not the viewer's
                  zone. The tooltip carries the exact moment with the zone named. */}
              <time dateTime={preset.updatedAt} title={formatTimestampFull(preset.updatedAt)}>
                {formatDateTime(preset.updatedAt)}
              </time>
            </Row>
            {/* "Used by". A LINK rather than an inline count: the answer is
                a filtered pipelines list, which already renders every column someone
                deciding whether to deprecate a preset needs. Rendering a bare number
                here would raise the question "which ones?" and then not answer it. */}
            <Row label={t('PRESETS.MANAGEMENT.DETAIL_USED_BY')}>
              {/* Three honest states. Unknown (loading or failed): the bare invitation
                  to look, because "no pipelines use this" is exactly the wrong thing to
                  assert from a failed read. Zero: plain text, since a link to an empty
                  list answers a question nobody asked. One or more: the count, as a
                  LINK to the filtered pipelines list, which already renders every column
                  someone deciding whether to deprecate a preset needs. */}
              {usage.isLoading || usage.isError ? (
                <Link
                  to={usedByLink.to}
                  search={usedByLink.search}
                  className="text-primary underline"
                >
                  {t('PRESETS.MANAGEMENT.DETAIL_USED_BY_LINK')}
                </Link>
              ) : usage.count === 0 ? (
                <span className="text-text-secondary" data-testid="preset-detail-unused">
                  {t('PRESETS.MANAGEMENT.DETAIL_USED_BY_COUNT', { count: 0 })}
                </span>
              ) : (
                <Link
                  to={usedByLink.to}
                  search={usedByLink.search}
                  className="text-primary underline"
                >
                  {t(
                    usage.atLeast
                      ? 'PRESETS.MANAGEMENT.DETAIL_USED_BY_COUNT_AT_LEAST'
                      : 'PRESETS.MANAGEMENT.DETAIL_USED_BY_COUNT',
                    { count: usage.count }
                  )}
                </Link>
              )}
            </Row>
          </dl>

          <div className="mt-4 flex gap-2">
            {onEdit && preset.origin === 'tenant' && !preset.deleted && (
              <Button variant="primary" size="sm" onPress={() => onEdit(preset)}>
                {t('PRESETS.MANAGEMENT.ACTION_EDIT')}
              </Button>
            )}
            {onCopy && isShared && (
              <Button variant="outline" size="sm" onPress={() => onCopy(preset)}>
                {t('PRESETS.MANAGEMENT.ACTION_COPY')}
              </Button>
            )}
          </div>
        </TabPanel>

        <TabPanel id="configuration">
          <p className="mt-3 text-xs text-text-secondary">
            {preset.partial
              ? t('PRESETS.MANAGEMENT.DETAIL_CONFIG_PARTIAL_HINT')
              : t('PRESETS.MANAGEMENT.DETAIL_CONFIG_FULL_HINT')}
          </p>
          <pre
            className="mt-2 max-h-[60vh] overflow-auto rounded-md bg-[var(--surface-bg)] p-3 font-mono text-xs text-text"
            data-testid="preset-detail-configuration"
          >
            {configJson}
          </pre>
        </TabPanel>

        {isShared && (
          <TabPanel id="versions">
            {versions.isLoading ? (
              <div className="flex justify-center py-8">
                <Spinner size="lg" label={t('PRESETS.MANAGEMENT.LOADING')} />
              </div>
            ) : versions.isError ? (
              <p className="py-6 text-sm text-danger" role="alert">
                {t('PRESETS.MANAGEMENT.VERSIONS_ERROR')}
              </p>
            ) : (versions.data?.length ?? 0) === 0 ? (
              <p className="py-6 text-sm text-text-secondary">
                {t('PRESETS.MANAGEMENT.VERSIONS_EMPTY')}
              </p>
            ) : (
              <ul className="mt-3 divide-y divide-border" data-testid="preset-detail-versions">
                {versions.data?.map((version) => (
                  <li key={version.version} className="py-2">
                    <div className="flex items-center gap-2">
                      <span className="font-mono text-sm text-text">
                        {t('PRESETS.PROVENANCE.VERSION', { version: version.version })}
                      </span>
                      {version.version === preset.latestVersion && (
                        <Chip size="sm" color="success">
                          {t('PRESETS.MANAGEMENT.VERSION_LATEST')}
                        </Chip>
                      )}
                      {version.partial && (
                        <Chip size="sm" color="default">
                          {t('PRESETS.PICKER.PARTIAL_BADGE')}
                        </Chip>
                      )}
                    </div>
                    <div className="mt-0.5 text-xs text-text-secondary">
                      {t('PRESETS.MANAGEMENT.VERSION_META', {
                        range: version.nodeVersionRange,
                        createdBy: version.createdBy,
                        createdAt: formatDateTime(version.createdAt),
                      })}
                    </div>
                  </li>
                ))}
              </ul>
            )}
          </TabPanel>
        )}
      </Tabs>
    </div>
  );
}

export default PresetDetail;
