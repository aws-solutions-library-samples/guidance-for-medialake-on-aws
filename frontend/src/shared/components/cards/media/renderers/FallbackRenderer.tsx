/**
 * FallbackRenderer — generic file icon for unknown asset types.
 *
 * The registry's safety net: any type without a registered renderer
 * (including future backend types) lands here.
 */

import { FileIcon } from 'lucide-react';
import { useI18n } from '@/i18n';
import { CARD_TOKENS, tokenVar } from '../../tokens';
import type { CardMediaRendererProps } from '../registry';

export function FallbackRenderer({ data, size }: CardMediaRendererProps) {
  const { t } = useI18n('common');

  return (
    <div
      className="flex h-full w-full items-center justify-center"
      style={{ background: tokenVar(CARD_TOKENS.mediaPlaceholder) }}
      role="img"
      aria-label={data.filename || t('MEDIA_TYPES.DOCUMENT')}
      data-asset-type={data.type}
    >
      <FileIcon
        size={size === 'small' ? 32 : size === 'medium' ? 48 : 56}
        style={{ color: tokenVar(CARD_TOKENS.mediaIcon) }}
        aria-hidden="true"
      />
    </div>
  );
}
