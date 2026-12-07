/**
 * LeftMetadataPanel Component
 *
 * Left panel composing TechnicalMetadata wrapped in SidePanel.
 *
 * @requirements 9.1
 */

import { memo } from 'react';
import { useI18n } from '@/i18n';
import { SidePanel } from '@/shared/components/SidePanel';
import { TechnicalMetadata } from '../metadata/TechnicalMetadata';
import { RepresentationsMetadata } from '../metadata/RepresentationsMetadata';
import {
  useLeftPanelOpen,
  useLeftPanelWidth,
  useAssetDetailActions,
} from '../../store/assetDetailStore';
import type { TechnicalMetadata as TechnicalMetadataType, AssetRepresentation } from '../../types';

export interface LeftMetadataPanelProps {
  /** Technical metadata to display */
  metadata: TechnicalMetadataType;
  /** Representations to display with their per-representation sizes */
  representations?: AssetRepresentation[];
  /** Optional className for additional styling */
  className?: string;
}

export const LeftMetadataPanel = memo(function LeftMetadataPanel({
  metadata,
  representations,
  className,
}: LeftMetadataPanelProps) {
  const { t } = useI18n(['assets', 'common']);
  const isOpen = useLeftPanelOpen();
  const width = useLeftPanelWidth();
  const { toggleLeftPanel, setLeftPanelWidth } = useAssetDetailActions();

  return (
    <SidePanel
      position="inline"
      side="left"
      isOpen={isOpen}
      width={width}
      onToggle={toggleLeftPanel}
      onWidthChange={setLeftPanelWidth}
      minWidth={280}
      maxWidth={500}
      defaultWidth={320}
      resizable
      elevated
      ariaLabel={t('ACCESSIBILITY.TECHNICAL_METADATA_PANEL')}
      className={className}
      header={
        <div className="px-4 py-3">
          <h2 id="left-panel-heading" className="text-sm font-semibold text-text">
            {t('PANEL.TECHNICAL_DETAILS')}
          </h2>
        </div>
      }
    >
      <div className="flex-1 overflow-y-auto p-4">
        <div role="group" aria-labelledby="left-panel-heading">
          <TechnicalMetadata metadata={metadata} />
          {representations && representations.length > 0 && (
            <RepresentationsMetadata representations={representations} />
          )}
        </div>
      </div>
    </SidePanel>
  );
});
