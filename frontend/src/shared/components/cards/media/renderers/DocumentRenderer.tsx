/**
 * DocumentRenderer — thumbnail or type-specific icon for document types
 * (pdf, cad, vector, code, archive, document). Ported from the
 * pre-redesign media-renderers with the registry props contract.
 */

import { FileTextIcon, RulerIcon, PenIcon, CodeIcon, ArchiveIcon, FileIcon } from 'lucide-react';
import { useI18n } from '@/i18n';
import type { AssetType } from '@/features/asset-detail/types/asset.types';
import { CARD_TOKENS, tokenVar } from '../../tokens';
import { CardThumbnail } from './CardThumbnail';
import type { CardMediaRendererProps } from '../registry';

const DOCUMENT_ICONS: Partial<Record<AssetType, typeof FileTextIcon>> = {
  pdf: FileTextIcon,
  cad: RulerIcon,
  vector: PenIcon,
  code: CodeIcon,
  archive: ArchiveIcon,
  document: FileIcon,
};

export function DocumentRenderer({ data, size, thumbnailScale }: CardMediaRendererProps) {
  const { t } = useI18n('common');

  const IconComponent = DOCUMENT_ICONS[data.type] ?? FileIcon;
  const placeholder = (
    <div
      className="flex h-full w-full items-center justify-center"
      style={{ background: tokenVar(CARD_TOKENS.mediaPlaceholder) }}
      role="img"
      aria-label={data.filename || t('MEDIA_TYPES.DOCUMENT')}
      data-document-type={data.type}
    >
      <IconComponent
        size={size === 'small' ? 32 : size === 'medium' ? 48 : 56}
        style={{ color: tokenVar(CARD_TOKENS.mediaIcon) }}
        aria-hidden="true"
      />
    </div>
  );

  if (data.thumbnail) {
    return (
      <CardThumbnail
        src={data.thumbnail}
        alt={data.filename}
        className="relative h-full w-full"
        objectFit={thumbnailScale === 'fit' ? 'contain' : 'cover'}
        fallback={placeholder}
      />
    );
  }

  return placeholder;
}
