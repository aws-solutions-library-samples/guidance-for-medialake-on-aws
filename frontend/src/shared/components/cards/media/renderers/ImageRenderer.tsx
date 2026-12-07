/**
 * ImageRenderer — static thumbnail for image assets.
 *
 * object-fit follows thumbnailScale ('fit' → contain over the CardMedia
 * letterbox backdrop, 'fill' → cover). Ported from the pre-redesign
 * media-renderers with the registry props contract.
 */

import { ImageIcon } from 'lucide-react';
import { useI18n } from '@/i18n';
import { CARD_TOKENS, tokenVar } from '../../tokens';
import { MIN_COLUMN_WIDTHS } from '../../grid/constants';
import { CardThumbnail } from './CardThumbnail';
import type { CardMediaRendererProps } from '../registry';

export function ImageRenderer({ data, size, thumbnailScale }: CardMediaRendererProps) {
  const { t } = useI18n('common');

  const placeholder = (
    <div
      className="flex h-full w-full items-center justify-center"
      style={{ background: tokenVar(CARD_TOKENS.mediaPlaceholder) }}
      role="img"
      aria-label={data.filename || t('MEDIA_TYPES.IMAGE')}
    >
      <ImageIcon
        size={size === 'small' ? 32 : size === 'medium' ? 48 : 56}
        style={{ color: tokenVar(CARD_TOKENS.mediaIcon) }}
        aria-hidden="true"
      />
    </div>
  );

  if (!data.thumbnail) {
    return placeholder;
  }

  // Thumbnail ladder: let the browser pick a tier by
  // rendered width. `sizes` approximates the grid column width for this
  // card size; absent ladder ⇒ plain `src` fallback.
  const srcSet =
    data.thumbnailSrcSet && data.thumbnailSrcSet.length > 0
      ? data.thumbnailSrcSet.map((entry) => `${entry.url} ${entry.width}w`).join(', ')
      : undefined;

  return (
    <CardThumbnail
      src={data.thumbnail}
      srcSet={srcSet}
      sizes={srcSet ? `${MIN_COLUMN_WIDTHS[size]}px` : undefined}
      alt={data.filename}
      className="relative h-full w-full"
      objectFit={thumbnailScale === 'fit' ? 'contain' : 'cover'}
      fallback={placeholder}
    />
  );
}
