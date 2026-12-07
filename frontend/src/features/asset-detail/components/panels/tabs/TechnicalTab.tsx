/**
 * TechnicalTab — Read-only technical metadata.
 *
 * Presents technical metadata as a nested structure: a top-level
 * {@link PanelSection} containing {@link PanelSubSection}s (File, Media,
 * Timestamps, Administrative), each rendering a read-only {@link SpecGrid}.
 * Values are formatted with the shared metadata formatters. Media
 * specifications only appear for assets that carry them, and individual
 * media fields are omitted when absent.
 */

import { memo } from 'react';
import { Cpu, FileText, Film, Clock, User } from 'lucide-react';
import { useI18n } from '@/i18n';
import {
  PanelSection,
  PanelSubSection,
  SpecGrid,
  type SpecGridItem,
} from '@/shared/components/panel';
import {
  formatDuration,
  formatDate,
  formatBitrate,
  formatSampleRate,
} from '../../../utils/metadata-formatters';
import type { TechnicalMetadata as TechnicalMetadataType } from '../../../types';

export interface TechnicalTabProps {
  /** Technical metadata to display */
  metadata: TechnicalMetadataType;
  /** Optional className */
  className?: string;
}

export const TechnicalTab = memo(function TechnicalTab({ metadata, className }: TechnicalTabProps) {
  const { t } = useI18n(['assets']);
  const { file, media, administrative } = metadata;

  const fileItems: SpecGridItem[] = [
    { label: t('METADATA.FILENAME'), value: file.filename },
    { label: t('METADATA.TYPE'), value: file.mimeType },
    { label: t('METADATA.CHECKSUM'), value: file.checksum },
    { label: t('METADATA.CREATED'), value: formatDate(file.uploadedAt) },
  ];

  const mediaItems: SpecGridItem[] = [];
  if (media) {
    if (media.duration !== undefined) {
      mediaItems.push({ label: t('METADATA.DURATION'), value: formatDuration(media.duration) });
    }
    if (media.width !== undefined && media.height !== undefined) {
      mediaItems.push({
        label: t('METADATA.DIMENSIONS'),
        value: `${media.width} × ${media.height}`,
      });
    }
    if (media.aspectRatio) {
      mediaItems.push({ label: t('METADATA.ASPECT_RATIO'), value: media.aspectRatio });
    }
    if (media.frameRate !== undefined) {
      mediaItems.push({ label: t('METADATA.FRAME_RATE'), value: `${media.frameRate} fps` });
    }
    if (media.codec) {
      mediaItems.push({ label: t('METADATA.CODEC'), value: media.codec });
    }
    if (media.bitrate !== undefined) {
      mediaItems.push({ label: t('METADATA.BITRATE'), value: formatBitrate(media.bitrate) });
    }
    if (media.sampleRate !== undefined) {
      mediaItems.push({
        label: t('METADATA.SAMPLE_RATE'),
        value: formatSampleRate(media.sampleRate),
      });
    }
    if (media.channels !== undefined) {
      const channelsValue =
        media.channels === 1
          ? t('METADATA.CHANNELS_MONO')
          : media.channels === 2
            ? t('METADATA.CHANNELS_STEREO')
            : t('METADATA.CHANNELS_COUNT', { count: media.channels });
      mediaItems.push({ label: t('METADATA.CHANNELS'), value: channelsValue });
    }
  }

  const timestampItems: SpecGridItem[] = [
    { label: t('METADATA.CREATED'), value: formatDate(administrative.createdAt) },
    { label: t('METADATA.MODIFIED'), value: formatDate(administrative.updatedAt) },
  ];

  const adminItems: SpecGridItem[] = [
    { label: t('METADATA.OWNER'), value: administrative.owner },
    { label: t('METADATA.CREATED_BY'), value: administrative.createdBy },
    { label: t('METADATA.MODIFIED_BY'), value: administrative.modifiedBy },
  ];

  return (
    <div className={className}>
      <PanelSection
        title={t('PANEL.TECHNICAL_DETAILS')}
        icon={<Cpu className="w-4 h-4" />}
        defaultExpanded
        id="technical-details"
      >
        <PanelSubSection
          title={t('METADATA.SECTIONS.FILE_INFORMATION')}
          icon={<FileText className="w-3.5 h-3.5" />}
          id="technical-file"
        >
          <SpecGrid items={fileItems} />
        </PanelSubSection>

        {mediaItems.length > 0 && (
          <PanelSubSection
            title={t('METADATA.SECTIONS.MEDIA_SPECIFICATIONS')}
            icon={<Film className="w-3.5 h-3.5" />}
            id="technical-media"
          >
            <SpecGrid items={mediaItems} />
          </PanelSubSection>
        )}

        <PanelSubSection
          title={t('METADATA.SECTIONS.TIMESTAMPS')}
          icon={<Clock className="w-3.5 h-3.5" />}
          defaultExpanded={false}
          id="technical-timestamps"
        >
          <SpecGrid items={timestampItems} />
        </PanelSubSection>

        <PanelSubSection
          title={t('METADATA.SECTIONS.ADMINISTRATIVE')}
          icon={<User className="w-3.5 h-3.5" />}
          defaultExpanded={false}
          id="technical-administrative"
        >
          <SpecGrid items={adminItems} />
        </PanelSubSection>
      </PanelSection>
    </div>
  );
});
