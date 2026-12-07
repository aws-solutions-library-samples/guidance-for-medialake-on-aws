/**
 * EnableRegionDialog
 *
 * Dialog form for registering a same-account satellite region.
 * Fields: region selector (AWS regions), display name.
 */

import { useState } from 'react';
import { useI18n } from '@/i18n';
import {
  Dialog,
  Button,
  Input,
  Select,
  SelectItem,
  ignoreCleared,
} from '@/shared/components/ui/primitives';
import { useCreateRegion } from '../api';
import { logger } from '@/utils/logger';

// AWS Regions

const AWS_REGIONS = [
  { id: 'us-east-1', label: 'US East (N. Virginia) — us-east-1' },
  { id: 'us-east-2', label: 'US East (Ohio) — us-east-2' },
  { id: 'us-west-1', label: 'US West (N. California) — us-west-1' },
  { id: 'us-west-2', label: 'US West (Oregon) — us-west-2' },
  { id: 'eu-west-1', label: 'EU (Ireland) — eu-west-1' },
  { id: 'eu-west-2', label: 'EU (London) — eu-west-2' },
  { id: 'eu-west-3', label: 'EU (Paris) — eu-west-3' },
  { id: 'eu-central-1', label: 'EU (Frankfurt) — eu-central-1' },
  { id: 'eu-north-1', label: 'EU (Stockholm) — eu-north-1' },
  { id: 'ap-southeast-1', label: 'Asia Pacific (Singapore) — ap-southeast-1' },
  { id: 'ap-southeast-2', label: 'Asia Pacific (Sydney) — ap-southeast-2' },
  { id: 'ap-northeast-1', label: 'Asia Pacific (Tokyo) — ap-northeast-1' },
  { id: 'ap-northeast-2', label: 'Asia Pacific (Seoul) — ap-northeast-2' },
  { id: 'ap-south-1', label: 'Asia Pacific (Mumbai) — ap-south-1' },
  { id: 'sa-east-1', label: 'South America (São Paulo) — sa-east-1' },
  { id: 'ca-central-1', label: 'Canada (Central) — ca-central-1' },
  { id: 'me-south-1', label: 'Middle East (Bahrain) — me-south-1' },
  { id: 'af-south-1', label: 'Africa (Cape Town) — af-south-1' },
] as const;

// Props

interface EnableRegionDialogProps {
  isOpen: boolean;
  onClose: () => void;
}

// Component

export function EnableRegionDialog({ isOpen, onClose }: EnableRegionDialogProps) {
  const { t } = useI18n('settings');
  const createRegion = useCreateRegion();

  const [selectedRegion, setSelectedRegion] = useState<string>('');
  const [displayName, setDisplayName] = useState('');
  const [error, setError] = useState<string | null>(null);

  const handleClose = () => {
    setSelectedRegion('');
    setDisplayName('');
    setError(null);
    onClose();
  };

  const handleSubmit = () => {
    if (!selectedRegion) return;

    setError(null);
    createRegion.mutate(
      {
        region: selectedRegion,
        accountId: '',
        displayName: displayName || undefined,
      },
      {
        onSuccess: () => {
          logger.info('[EnableRegionDialog] Region created', { region: selectedRegion });
          handleClose();
        },
        onError: (err) => {
          logger.error('[EnableRegionDialog] Failed to create region', { error: err });
          setError(err.message || t('REGIONS.ENABLE_ERROR'));
        },
      }
    );
  };

  return (
    <Dialog isOpen={isOpen} onClose={handleClose} size="md">
      <h2 className="text-lg font-semibold text-[var(--color-text)]">
        {t('REGIONS.ENABLE_TITLE')}
      </h2>
      <p className="mt-1 text-sm text-[var(--color-text-secondary)]">{t('REGIONS.ENABLE_DESC')}</p>

      <div className="mt-4 space-y-4">
        <Select
          label={t('REGIONS.FIELD_REGION')}
          items={[...AWS_REGIONS]}
          selectedKey={selectedRegion || null}
          onSelectionChange={ignoreCleared(setSelectedRegion)}
          placeholder={t('REGIONS.FIELD_REGION_PLACEHOLDER')}
        >
          {(item) => <SelectItem id={item.id}>{item.label}</SelectItem>}
        </Select>

        <Input
          label={t('REGIONS.FIELD_DISPLAY_NAME')}
          placeholder={t('REGIONS.FIELD_DISPLAY_NAME_PLACEHOLDER')}
          value={displayName}
          onChange={setDisplayName}
        />

        {error && <p className="text-sm text-danger">{error}</p>}
      </div>

      <div className="flex justify-end gap-2 pt-6">
        <Button variant="ghost" onPress={handleClose}>
          {t('common:ACTIONS.CANCEL')}
        </Button>
        <Button
          variant="primary"
          onPress={handleSubmit}
          isDisabled={!selectedRegion || createRegion.isPending}
        >
          {createRegion.isPending ? t('REGIONS.ENABLING') : t('REGIONS.ENABLE_SUBMIT')}
        </Button>
      </div>
    </Dialog>
  );
}
