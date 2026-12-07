/**
 * ModelRenderer — 3D assets render a STATIC thumbnail or cube icon.
 *
 * Always static in grids by design: no per-card WebGL, ever. Interactive
 * 3D viewing lives on the asset detail page (PLAYER_REGISTRY).
 */

import { BoxIcon } from 'lucide-react';
import { useI18n } from '@/i18n';
import { CARD_TOKENS, tokenVar } from '../../tokens';
import { CardThumbnail } from './CardThumbnail';
import type { CardMediaRendererProps } from '../registry';

export function ModelRenderer({ data, size, thumbnailScale }: CardMediaRendererProps) {
  const { t } = useI18n('common');

  const placeholder = (
    <div
      className="flex h-full w-full items-center justify-center"
      style={{ background: tokenVar(CARD_TOKENS.mediaPlaceholder) }}
      role="img"
      aria-label={data.filename || t('MEDIA_TYPES.3D')}
    >
      <BoxIcon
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
