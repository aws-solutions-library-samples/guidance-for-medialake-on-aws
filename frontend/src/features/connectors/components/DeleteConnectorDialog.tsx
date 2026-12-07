/**
 * DeleteConnectorDialog — the safeguarded connector delete.
 *
 * Drives the backend's two-phase delete contract: the API only soft-deletes
 * when the body carries `confirm: true` plus an asset-disposition `mode`.
 * The dialog makes the operator (1) pick the disposition, (2) see the
 * per-mode consequence + the source-objects-untouched invariant, and
 * (3) type the connector name to arm the delete button.
 */

import { useState } from 'react';
import { useI18n } from '@/i18n';
import {
  Button,
  Dialog,
  Input,
  Select,
  SelectItem,
  toast,
} from '@/shared/components/ui/primitives';
import { Label } from '@/config/design-system';
import { useDeleteConnector, type ConnectorDeletionMode } from '../api';
import type { Connector } from '../types';

interface DeleteConnectorDialogProps {
  connector: Connector | null;
  isOpen: boolean;
  onClose: () => void;
  /** Called after a confirmed, successful delete (e.g. navigate off detail). */
  onDeleted?: () => void;
}

const MODES: ConnectorDeletionMode[] = ['keep_assets', 'orphan_assets', 'archive_assets'];

export function DeleteConnectorDialog({
  connector,
  isOpen,
  onClose,
  onDeleted,
}: DeleteConnectorDialogProps) {
  const { t } = useI18n('settings');
  const [mode, setMode] = useState<ConnectorDeletionMode>('keep_assets');
  const [nameConfirmation, setNameConfirmation] = useState('');
  const deleteConnector = useDeleteConnector();

  if (!connector) return null;

  const nameMatches = nameConfirmation.trim() === connector.name;

  const handleConfirm = () => {
    deleteConnector.mutate(
      { connectorId: connector.connectorId, mode },
      {
        onSuccess: () => {
          toast.success(t('CONNECTORS.TOAST.DELETE_SUCCESS'));
          onClose();
          onDeleted?.();
        },
        onError: () => toast.error(t('CONNECTORS.TOAST.DELETE_FAILED')),
      }
    );
  };

  return (
    <Dialog isOpen={isOpen} onClose={onClose} size="md">
      <h2 className="text-lg font-semibold text-text mb-2">
        {t('CONNECTORS.DELETE_DIALOG.TITLE')}
      </h2>
      <p className="text-sm text-text-secondary mb-4">
        {t('CONNECTORS.DELETE_DIALOG.DESCRIPTION', {
          name: connector.name,
          count: connector.objectCount ?? 0,
        })}
      </p>

      <div className="space-y-4">
        <div className="space-y-2">
          <Label className="text-sm font-medium text-text">
            {t('CONNECTORS.DELETE_DIALOG.DISPOSITION_LABEL')}
          </Label>
          <Select
            items={MODES.map((m) => ({
              id: m,
              name: t(`CONNECTORS.DELETE_DIALOG.MODE_${m.toUpperCase()}`),
            }))}
            selectedKey={mode}
            onSelectionChange={(k) => setMode(k as ConnectorDeletionMode)}
            aria-label={t('CONNECTORS.DELETE_DIALOG.DISPOSITION_LABEL')}
            data-testid="connector-delete-disposition"
          >
            {(item: { id: string; name: string }) => (
              <SelectItem id={item.id}>{item.name}</SelectItem>
            )}
          </Select>
        </div>

        {/* Per-mode consequence + the invariant that source S3 objects are never touched. */}
        <div className="p-3 rounded-lg bg-status-warning-bg border border-status-warning-bg/50">
          <p className="text-sm text-text">
            {t(`CONNECTORS.DELETE_DIALOG.WARNING_${mode.toUpperCase()}`)}
          </p>
          <p className="text-xs text-text-secondary mt-1">
            {t('CONNECTORS.DELETE_DIALOG.SOURCE_SAFE')}
          </p>
        </div>

        <div>
          <Label className="text-sm font-medium text-text" htmlFor="delete-connector-name">
            {t('CONNECTORS.DELETE_DIALOG.TYPE_TO_CONFIRM', { name: connector.name })}
          </Label>
          <Input
            id="delete-connector-name"
            value={nameConfirmation}
            onChange={setNameConfirmation}
            placeholder={connector.name}
            className="mt-1 w-full"
            aria-label={t('CONNECTORS.DELETE_DIALOG.TYPE_TO_CONFIRM', { name: connector.name })}
          />
        </div>
      </div>

      <div className="flex justify-end gap-2 mt-6">
        <Button variant="ghost" onPress={onClose} isDisabled={deleteConnector.isPending}>
          {t('common:ACTIONS.CANCEL')}
        </Button>
        <Button
          variant="danger"
          onPress={handleConfirm}
          isDisabled={!nameMatches || deleteConnector.isPending}
          data-testid="confirm-delete-connector"
        >
          {deleteConnector.isPending
            ? t('common:LOADING.ACTION')
            : t('CONNECTORS.DELETE_DIALOG.CONFIRM')}
        </Button>
      </div>
    </Dialog>
  );
}
