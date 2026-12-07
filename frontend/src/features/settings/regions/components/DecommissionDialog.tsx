/**
 * DecommissionDialog
 *
 * Confirmation dialog for decommissioning a satellite region.
 * Shows satellite name and region, with a danger-variant confirm button.
 */

import { useState } from 'react';
import { useI18n } from '@/i18n';
import { Dialog, Button } from '@/shared/components/ui/primitives';
import { useDeleteRegion } from '../api';
import { logger } from '@/utils/logger';

// Props

interface DecommissionDialogProps {
  isOpen: boolean;
  onClose: () => void;
  satelliteId: string;
  satelliteName: string;
  satelliteRegion: string;
}

// Component

export function DecommissionDialog({
  isOpen,
  onClose,
  satelliteId,
  satelliteName,
  satelliteRegion,
}: DecommissionDialogProps) {
  const { t } = useI18n('settings');
  const deleteRegion = useDeleteRegion();
  const [error, setError] = useState<string | null>(null);

  const handleClose = () => {
    setError(null);
    onClose();
  };

  const handleDecommission = () => {
    setError(null);
    deleteRegion.mutate(satelliteId, {
      onSuccess: () => {
        logger.info('[DecommissionDialog] Satellite decommissioned', { satelliteId });
        handleClose();
      },
      onError: (err) => {
        logger.error('[DecommissionDialog] Decommission failed', { satelliteId, error: err });
        setError(err.message || t('REGIONS.DECOMMISSION_ERROR'));
      },
    });
  };

  return (
    <Dialog isOpen={isOpen} onClose={handleClose} size="sm">
      <h2 className="text-lg font-semibold text-[var(--color-text)]">
        {t('REGIONS.DECOMMISSION_TITLE')}
      </h2>
      <p className="mt-2 text-sm text-[var(--color-text-secondary)]">
        {t('REGIONS.DECOMMISSION_DESC', {
          name: satelliteName,
          region: satelliteRegion,
        })}
      </p>

      {error && <p className="mt-3 text-sm text-danger">{error}</p>}

      <div className="flex justify-end gap-2 pt-6">
        <Button variant="ghost" onPress={handleClose}>
          {t('common:ACTIONS.CANCEL')}
        </Button>
        <Button variant="danger" onPress={handleDecommission} isDisabled={deleteRegion.isPending}>
          {deleteRegion.isPending
            ? t('REGIONS.DECOMMISSIONING')
            : t('REGIONS.DECOMMISSION_CONFIRM')}
        </Button>
      </div>
    </Dialog>
  );
}
