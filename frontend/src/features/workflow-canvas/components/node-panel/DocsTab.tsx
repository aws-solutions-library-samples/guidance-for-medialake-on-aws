/**
 * DocsTab — ReadMe · Outputs · Change Log, a segmented tablist in a sticky
 * bar. The selected sub-tab is the caller's, so the header's Update chip can open the
 * Change Log.
 */

import type { Key } from 'react-aria-components';
import { Tab, TabList, TabPanel, Tabs } from '@/shared/components/ui/primitives';
import { MarkdownBody } from '@/shared/components/ui/markdown';
import { useI18n } from '@/i18n';
import { DocsChangeLog } from './DocsChangeLog';
import { DocsOutputs, type DocsOutputsProps } from './DocsOutputs';

export type DocsView = 'readme' | 'outputs' | 'changelog';

export interface DocsTabProps {
  view: DocsView;
  onViewChange: (view: DocsView) => void;
  readmeMarkdown?: string;
  nodeId: string;
  currentVersion: string;
  outputs: DocsOutputsProps;
  /** A dot on Change Log for an update. */
  hasUpdate?: boolean;
  onUpdate?: (version: string) => void;
  stagedVersion?: string;
  isBusy?: boolean;
}

export function DocsTab({
  view,
  onViewChange,
  readmeMarkdown,
  nodeId,
  currentVersion,
  outputs,
  hasUpdate,
  onUpdate,
  stagedVersion,
  isBusy,
}: DocsTabProps) {
  const { t } = useI18n('workflows');
  return (
    <Tabs selectedKey={view} onSelectionChange={(key: Key) => onViewChange(key as DocsView)}>
      <div className="sticky top-0 z-10 bg-[var(--field-group-card)] pb-3">
        <TabList variant="segmented" aria-label={t('NODE_PANEL.DOCS.LABEL')}>
          <Tab id="readme">{t('NODE_PANEL.DOCS.README')}</Tab>
          <Tab id="outputs">{t('NODE_PANEL.DOCS.OUTPUTS')}</Tab>
          <Tab
            id="changelog"
            indicator={
              hasUpdate ? (
                <>
                  <span
                    aria-hidden="true"
                    className="h-1.5 w-1.5 rounded-full bg-[var(--color-primary)]"
                  />
                  <span className="sr-only">{t('NODE_PANEL.TABS.UPDATE')}</span>
                </>
              ) : undefined
            }
          >
            {t('NODE_PANEL.DOCS.CHANGELOG')}
          </Tab>
        </TabList>
      </div>
      <TabPanel id="readme">
        {readmeMarkdown?.trim() ? (
          <MarkdownBody compact>{readmeMarkdown}</MarkdownBody>
        ) : (
          <p className="text-sm text-[var(--color-text-secondary)]">
            {t('NODE_PANEL.DOCS.NO_README')}
          </p>
        )}
      </TabPanel>
      <TabPanel id="outputs">
        <DocsOutputs {...outputs} />
      </TabPanel>
      <TabPanel id="changelog">
        <DocsChangeLog
          nodeId={nodeId}
          currentVersion={currentVersion}
          onUpdate={onUpdate}
          stagedVersion={stagedVersion}
          isBusy={isBusy}
        />
      </TabPanel>
    </Tabs>
  );
}
