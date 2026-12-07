/**
 * TechnicalMetadata Component
 *
 * Displays technical metadata grouped by category.
 *
 * @requirements 9.1, 9.2, 9.3, 9.4
 */

import { FileText, Film, Clock, User } from 'lucide-react';
import { useI18n } from '@/i18n';
import { MetadataSection, MetadataField } from '../panels';
import type { TechnicalMetadata as TechnicalMetadataType } from '../../types';

export interface TechnicalMetadataProps {
  /** Technical metadata object */
  metadata: TechnicalMetadataType;
  /** Optional className for additional styling */
  className?: string;
}

export function TechnicalMetadata({ metadata, className }: TechnicalMetadataProps) {
  const { t } = useI18n(['assets']);
  const { file, media, administrative } = metadata;

  return (
    <div className={className}>
      {/* File Information */}
      <MetadataSection
        title={t('METADATA.SECTIONS.FILE_INFORMATION')}
        icon={<FileText className="w-4 h-4" />}
        defaultExpanded={true}
      >
        <MetadataField label={t('METADATA.FILENAME')} value={file.filename} copyable />
        <MetadataField label={t('METADATA.TYPE')} value={file.mimeType} copyable />
        {/* Size lives per-representation (see the Representations section), not at the asset level. */}
        <MetadataField label={t('METADATA.CHECKSUM')} value={file.checksum} copyable />
        <MetadataField label={t('METADATA.CREATED')} value={file.uploadedAt} type="date" />
      </MetadataSection>

      {/* Media Specifications (if available) */}
      {media && (
        <MetadataSection
          title={t('METADATA.SECTIONS.MEDIA_SPECIFICATIONS')}
          icon={<Film className="w-4 h-4" />}
          defaultExpanded={true}
        >
          {media.duration !== undefined && (
            <MetadataField label={t('METADATA.DURATION')} value={media.duration} type="duration" />
          )}
          {media.width !== undefined && media.height !== undefined && (
            <MetadataField
              label={t('METADATA.DIMENSIONS')}
              value={`${media.width} × ${media.height}`}
            />
          )}
          {media.aspectRatio && (
            <MetadataField label={t('METADATA.ASPECT_RATIO')} value={media.aspectRatio} />
          )}
          {media.frameRate !== undefined && (
            <MetadataField label={t('METADATA.FRAME_RATE')} value={`${media.frameRate} fps`} />
          )}
          {media.codec && <MetadataField label={t('METADATA.CODEC')} value={media.codec} />}
          {media.bitrate !== undefined && (
            <MetadataField
              label={t('METADATA.BITRATE')}
              value={`${(media.bitrate / 1000).toFixed(0)} kbps`}
            />
          )}
          {media.sampleRate !== undefined && (
            <MetadataField label={t('METADATA.SAMPLE_RATE')} value={`${media.sampleRate} Hz`} />
          )}
          {media.channels !== undefined && (
            <MetadataField
              label={t('METADATA.CHANNELS')}
              value={
                media.channels === 1
                  ? t('METADATA.CHANNELS_MONO')
                  : media.channels === 2
                    ? t('METADATA.CHANNELS_STEREO')
                    : t('METADATA.CHANNELS_COUNT', { count: media.channels })
              }
            />
          )}
        </MetadataSection>
      )}

      {/* Timestamps */}
      <MetadataSection
        title={t('METADATA.SECTIONS.TIMESTAMPS')}
        icon={<Clock className="w-4 h-4" />}
        defaultExpanded={false}
      >
        <MetadataField
          label={t('METADATA.CREATED')}
          value={metadata.administrative.createdAt}
          type="date"
        />
        <MetadataField
          label={t('METADATA.MODIFIED')}
          value={metadata.administrative.updatedAt}
          type="date"
        />
      </MetadataSection>

      {/* Administrative */}
      <MetadataSection
        title={t('METADATA.SECTIONS.ADMINISTRATIVE')}
        icon={<User className="w-4 h-4" />}
        defaultExpanded={false}
      >
        <MetadataField label={t('METADATA.OWNER')} value={administrative.owner} />
        <MetadataField label={t('METADATA.CREATED_BY')} value={administrative.createdBy} />
        <MetadataField label={t('METADATA.MODIFIED_BY')} value={administrative.modifiedBy} />
      </MetadataSection>
    </div>
  );
}
