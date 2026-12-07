/**
 * RepresentationsMetadata Component
 *
 * Lists each representation of the asset (source_original, viewing_proxy, …)
 * with its size. Size is carried per-representation, so this is where the
 * asset's byte size is surfaced (the grid card no longer shows a size).
 */

import { Layers } from 'lucide-react';
import { useI18n } from '@/i18n';
import { MetadataSection, MetadataField } from '../panels';
import type { AssetRepresentation } from '../../types';

export interface RepresentationsMetadataProps {
  /** Representations to display, each with its purposes and size. */
  representations: AssetRepresentation[];
  /** Optional className for additional styling */
  className?: string;
}

/** Turn purpose tokens (e.g. "source/original") into a readable label. */
function formatPurposes(purposes: string[]): string {
  return purposes.map((purpose) => purpose.replace(/_/g, ' ')).join(', ');
}

/**
 * Label a representation by its type AND its id.
 *
 * `purposes` is the representation's type (there is no separate `type` field).
 * This used to render `purposes || representationId`, so the id was only ever
 * visible on representations that had no purposes — you could never see both.
 */
function representationLabel(rep: AssetRepresentation): string {
  const type = formatPurposes(rep.purposes);
  return type ? `${type} · ${rep.representationId}` : rep.representationId;
}

export function RepresentationsMetadata({
  representations,
  className,
}: RepresentationsMetadataProps) {
  const { t } = useI18n(['assets']);

  if (representations.length === 0) return null;

  return (
    <MetadataSection
      title={t('METADATA.SECTIONS.REPRESENTATIONS')}
      icon={<Layers className="w-4 h-4" />}
      defaultExpanded={true}
      className={className}
    >
      {representations.map((rep) => (
        <MetadataField
          key={rep.representationId}
          label={representationLabel(rep)}
          value={rep.sizeBytes}
          type="fileSize"
        />
      ))}
    </MetadataSection>
  );
}
