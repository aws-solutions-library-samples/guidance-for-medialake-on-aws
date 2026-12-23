/**
 * One block: its draft, its versions and its settings.
 *
 * A version is `MAJOR.MINOR.PATCH`. A block has at most one draft; the person edits it and
 * publishes, and the server picks the bump, so publishing first shows the server's preview.
 * A minor or patch supersedes the previous row of its major; superseded rows are history.
 * Deprecate and archive act on a major.
 */

import { useMemo } from 'react';
import { motion } from 'framer-motion';
import { Boxes } from 'lucide-react';
import { QueryErrorResetBoundary } from '@tanstack/react-query';

import { useI18n } from '@/i18n';
import { usePermission, useSchemaPermissions } from '@/authorization';
import { FeatureErrorBoundary } from '@/shared/components/errors';
import { PageHeader } from '@/shared/components/layout';
import { Chip, Spinner, Tab, TabList, TabPanel, Tabs } from '@/shared/components/ui/primitives';

import { useBlockDraft, useBlockVersions, useSchemaBlock } from './api';
import { DraftEditor } from './components/DraftEditor';
import { draftEditorKey } from './domain';
import { IndexStatePanel } from './components/IndexStatePanel';
import { SettingsPanel } from './components/SettingsPanel';
import { VersionsPanel } from './components/VersionsPanel';
import { everPublished, newestLive } from './versions';
import { BlockActions } from './components/BlockActions';

interface BlockDetailPageProps {
  blockId: string;
}

export function BlockDetailPage({ blockId }: BlockDetailPageProps) {
  const { t } = useI18n(['schema', 'common']);
  const permissions = useSchemaPermissions();
  const { can } = usePermission();

  const blockQuery = useSchemaBlock(blockId);
  const versionsQuery = useBlockVersions(blockId);
  const draftQuery = useBlockDraft(blockId);

  const block = blockQuery.data;
  const draft = draftQuery.data ?? null;
  const published = useMemo(() => versionsQuery.data ?? [], [versionsQuery.data]);
  const live = useMemo(() => newestLive(published), [published]);

  if (blockQuery.isLoading) {
    return (
      <div className="flex items-center justify-center gap-2 p-12 text-text-secondary">
        <Spinner size="md" />
        {t('BLOCKS.LOADING_DETAIL')}
      </div>
    );
  }

  if (!block) {
    return (
      <div className="flex flex-col items-center gap-3 p-12 text-center">
        <Boxes className="h-10 w-10 text-text-secondary opacity-50" aria-hidden="true" />
        <h2 className="text-lg font-semibold text-text">{t('BLOCKS.NOT_FOUND_TITLE')}</h2>
        <p className="text-sm text-text-secondary">{t('BLOCKS.NOT_FOUND_DESC')}</p>
      </div>
    );
  }

  const mayChange = permissions.mayChangeOrigin(block.origin);
  const canEditDraft = (permissions.canCreate || permissions.canUpdate) && mayChange;
  const editorKey = draftEditorKey(draft, live?.version);

  return (
    <QueryErrorResetBoundary>
      {({ reset }) => (
        <FeatureErrorBoundary feature="SchemaBlockDetail" onReset={reset}>
          <motion.div
            initial={{ opacity: 0, y: 20 }}
            animate={{ opacity: 1, y: 0 }}
            transition={{ duration: 0.3 }}
            className="space-y-6 p-6"
          >
            <PageHeader
              title={<span className="font-mono">{block.namespace}</span>}
              back={{ label: t('BLOCKS.BACK_TO_BLOCKS'), to: '/metadata/schema/blocks' }}
              badge={
                <div className="flex items-center gap-2">
                  <Chip size="sm" variant="soft">
                    {t(`BLOCKS.SCOPE_${(block.scope ?? 'asset').toUpperCase()}`)}
                  </Chip>
                  <Chip size="sm" variant={block.plane === 'segment' ? 'primary' : 'soft'}>
                    {block.plane === 'segment'
                      ? t('BLOCKS.PLANE_SEGMENT')
                      : t('BLOCKS.PLANE_ASSET')}
                  </Chip>
                  <Chip size="sm" variant={block.origin === 'system' ? 'accent' : 'soft'}>
                    {block.origin === 'system' ? t('COMMON.PLATFORM') : t('COMMON.TENANT')}
                  </Chip>
                </div>
              }
              actions={
                <BlockActions
                  block={block}
                  canCopy={permissions.canCreate && (block.origin === 'system' || mayChange)}
                  canDelete={permissions.canDelete && mayChange}
                  published={everPublished(block.latestMajor, published)}
                />
              }
            />

            {/* Suppressed when it merely repeats the namespace, which every seeded block
                does — printing the title twice reads as a rendering bug. */}
            {block.displayName && block.displayName !== block.namespace && (
              <p className="text-sm text-text">{block.displayName}</p>
            )}
            {block.description && (
              <p className="text-sm text-text-secondary">{block.description}</p>
            )}
            {block.origin === 'system' && !permissions.isPlatformAdmin && (
              <p className="text-xs text-text-secondary">{t('BLOCKS.SYSTEM_READ_ONLY')}</p>
            )}

            <Tabs aria-label={block.namespace} defaultSelectedKey="draft">
              <TabList aria-label={t('BLOCKS.TABS_LABEL')}>
                <Tab id="draft">{t('BLOCKS.TAB_DRAFT')}</Tab>
                <Tab id="versions">{t('BLOCKS.TAB_VERSIONS')}</Tab>
                <Tab id="settings">{t('BLOCKS.TAB_SETTINGS')}</Tab>
                <Tab id="index">{t('BLOCKS.TAB_INDEX')}</Tab>
              </TabList>

              <TabPanel id="draft" className="pt-4">
                {draftQuery.isLoading || versionsQuery.isLoading ? (
                  <Spinner size="sm" />
                ) : (
                  <DraftEditor
                    key={editorKey}
                    block={block}
                    draft={draft}
                    live={live}
                    canEdit={canEditDraft}
                    canPublish={permissions.canPublish && mayChange}
                    canChangeDisplay={permissions.canUpdate && mayChange}
                    showGrip={permissions.canUpdate}
                    displayLockedReason={
                      block.origin === 'system' && !permissions.isPlatformAdmin
                        ? t('DISPLAY.PLATFORM_ONLY')
                        : t('DISPLAY.READ_ONLY')
                    }
                  />
                )}
              </TabPanel>

              <TabPanel id="versions" className="space-y-2 pt-4">
                <p className="text-xs text-text-secondary">{t('MAJORS.SECTION_HINT')}</p>
                <VersionsPanel
                  block={block}
                  versions={published}
                  isLoading={versionsQuery.isLoading}
                  canDeprecate={permissions.canDeprecate && mayChange}
                  canArchive={permissions.canArchive && mayChange}
                />
              </TabPanel>

              <TabPanel id="settings" className="pt-4">
                <SettingsPanel
                  block={block}
                  live={live}
                  draft={draft}
                  canUpdate={permissions.canUpdate && mayChange}
                  canDraft={canEditDraft && block.status === 'active' && !block.supersededBy}
                  canAdmin={permissions.canAdmin && mayChange}
                />
              </TabPanel>

              <TabPanel id="index" className="pt-4">
                <IndexStatePanel blockId={block.blockId} canReadIndexes={can('read', 'Search')} />
              </TabPanel>
            </Tabs>
          </motion.div>
        </FeatureErrorBoundary>
      )}
    </QueryErrorResetBoundary>
  );
}
