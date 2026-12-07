/**
 * BinToggleButton
 *
 * Small icon toggle that adds/removes an asset from the browser-local bin,
 * with in-bin visual state. Used on asset cards and the asset-detail header.
 */

import { clsx } from 'clsx';
import { Archive, Check } from 'lucide-react';
import { Button } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import { useAssetBinActions, useIsAssetInBin } from '../store';
import { assetToBinItem } from '../utils/toBinItem';

export interface BinToggleButtonProps {
  /** The WHOLE asset this button toggles (segments are added from their own cards). */
  asset: { id: string; name: string; type: string | undefined; thumbnail?: string; size?: string };
  /** Icon size in px (defaults to 16). */
  iconSize?: number;
  className?: string;
}

export function BinToggleButton({ asset, iconSize = 16, className }: BinToggleButtonProps) {
  const { t } = useI18n(['assets']);
  const inBin = useIsAssetInBin(asset.id);
  const { toggleItem } = useAssetBinActions();

  return (
    <Button
      variant="ghost"
      size="icon"
      isIconOnly
      onPress={() => toggleItem(assetToBinItem(asset))}
      aria-label={
        inBin
          ? t('BIN.REMOVE_FROM_BIN', { name: asset.name })
          : t('BIN.ADD_TO_BIN', { name: asset.name })
      }
      className={clsx('!w-7 !h-7 !min-w-7', inBin && 'text-primary', className)}
    >
      {inBin ? <Check size={iconSize} /> : <Archive size={iconSize} />}
    </Button>
  );
}
