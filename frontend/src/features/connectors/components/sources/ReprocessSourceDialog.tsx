/**
 * ReprocessSourceDialog — "Process again from": choose a media time and ask the connector
 * to publish the source's head once more with that start, so the TAMS pipelines rerun its
 * derived ranges from there.
 *
 * The time is entered in the reader's local time and sent as Unix-epoch nanoseconds, the
 * same reading the sources table shows. The refusal the connector gives (nothing
 * published yet, a time after the head) is shown as it is.
 */

import { useState } from 'react';
import { useI18n } from '@/i18n';
import { Button, Dialog, Input, toast } from '@/shared/components/ui/primitives';
import { useRepublishSource } from '../../api/sources';
import type { ConnectorSource } from '../../types';
import { localInputToNs, nsToEpochMs, toLocalInput } from './sourceTime';

export interface ReprocessSourceDialogProps {
  connectorId: string;
  source: ConnectorSource;
  /** Where the dialog starts (ns): the reader may change it. */
  defaultSince: string | null;
  onClose: () => void;
}

export function ReprocessSourceDialog({
  connectorId,
  source,
  defaultSince,
  onClose,
}: ReprocessSourceDialogProps) {
  const { t } = useI18n(['settings', 'common']);
  const republish = useRepublishSource();
  const initialMs = nsToEpochMs(defaultSince);
  const [value, setValue] = useState(initialMs != null ? toLocalInput(initialMs) : '');
  const since = localInputToNs(value);
  const sinceMs = nsToEpochMs(since);
  const label = sinceMs != null ? new Date(sinceMs).toLocaleString() : '';

  const handleConfirm = () => {
    if (!since) return;
    republish.mutate(
      { connectorId, sourceRef: source.sourceRef, since },
      {
        onSuccess: () => {
          toast.success(t('CONNECTORS.TAMS_PACKAGE.REPROCESS_STARTED'));
          onClose();
        },
        onError: (error) =>
          toast.error(
            error.message && !/^HTTP \d+ error$/.test(error.message)
              ? error.message
              : t('CONNECTORS.TAMS_PACKAGE.REPROCESS_FAILED')
          ),
      }
    );
  };

  return (
    <Dialog
      isOpen
      onClose={onClose}
      size="md"
      aria-label={t('CONNECTORS.TAMS_PACKAGE.REPROCESS_TITLE')}
    >
      <h2 className="mb-2 text-lg font-semibold text-text">
        {t('CONNECTORS.TAMS_PACKAGE.REPROCESS_TITLE')}
      </h2>
      <p className="mb-4 text-sm text-text-secondary">
        {t('CONNECTORS.TAMS_PACKAGE.REPROCESS_DESC', { label: source.label || source.sourceRef })}
      </p>
      <Input
        label={t('CONNECTORS.TAMS_PACKAGE.REPROCESS_SINCE')}
        type="datetime-local"
        value={value}
        onChange={setValue}
        data-testid="reprocess-since"
      />
      <div className="mt-6 flex justify-end gap-2">
        <Button variant="ghost" onPress={onClose} isDisabled={republish.isPending}>
          {t('common:ACTIONS.CANCEL')}
        </Button>
        <Button
          onPress={handleConfirm}
          isDisabled={!since || republish.isPending}
          isPending={republish.isPending}
          data-testid="confirm-reprocess-source"
        >
          {label
            ? t('CONNECTORS.TAMS_PACKAGE.REPROCESS', { time: label })
            : t('CONNECTORS.TAMS_PACKAGE.REPROCESS_TITLE')}
        </Button>
      </div>
    </Dialog>
  );
}
