/**
 * TenantDeleteDialog Component
 *
 * Confirmation dialog for permanently deleting an inactive tenant. It
 * requires a deliberate TRIPLE confirmation before the irreversible
 * cascade erasure: the admin must (1) retype the tenant id exactly, and
 * (2) acknowledge that all data is permanently erased. The Delete button stays
 * disabled until both are satisfied — guarding against fat-finger deletion.
 */

import { useState } from 'react';
import { Dialog, Button, Input, TextField, Label, Checkbox } from '@/config/design-system';
import { AlertTriangle } from 'lucide-react';
import { useI18n } from '@/i18n';

interface TenantDeleteDialogProps {
  isOpen: boolean;
  onClose: () => void;
  onConfirm: () => void;
  tenantName: string;
  tenantId: string;
  isPending: boolean;
}

export function TenantDeleteDialog({
  isOpen,
  onClose,
  onConfirm,
  tenantName,
  tenantId,
  isPending,
}: TenantDeleteDialogProps) {
  const { t } = useI18n('settings');
  const [typedId, setTypedId] = useState('');
  const [erasureAck, setErasureAck] = useState(false);

  const idMatches = typedId.trim() === tenantId;
  const canDelete = idMatches && erasureAck && !isPending;

  const handleClose = () => {
    setTypedId('');
    setErasureAck(false);
    onClose();
  };

  return (
    <Dialog isOpen={isOpen} onClose={handleClose} size="sm">
      <div className="flex items-center gap-2 mb-4">
        <AlertTriangle className="w-5 h-5 text-danger" />
        <h2 className="text-lg font-semibold text-text">{t('TENANTS.DELETE_TENANT')}</h2>
      </div>

      <div className="space-y-3">
        <p className="text-text-secondary">{t('TENANTS.DELETE_CONFIRM')}</p>
        <p className="text-sm font-semibold text-text">{tenantName}</p>
        <div className="p-3 rounded-lg bg-danger/10 border border-danger/20">
          <p className="text-sm text-danger">{t('TENANTS.DELETE_WARNING')}</p>
        </div>

        {/* (1) Retype the tenant id exactly */}
        <TextField value={typedId} onChange={setTypedId} autoComplete="off">
          <Label>{t('TENANTS.DELETE_TYPE_ID', { tenantId })}</Label>
          <Input placeholder={tenantId} />
        </TextField>

        {/* (2) Acknowledge irreversible erasure */}
        <Checkbox isSelected={erasureAck} onChange={setErasureAck}>
          {t('TENANTS.DELETE_ERASURE_ACK')}
        </Checkbox>
      </div>

      <div className="flex justify-end gap-2 pt-6">
        <Button variant="ghost" onPress={handleClose} isDisabled={isPending}>
          {t('common:ACTIONS.CANCEL')}
        </Button>
        <Button variant="danger" onPress={onConfirm} isDisabled={!canDelete}>
          {isPending ? t('common:STATUS.LOADING') : t('TENANTS.DELETE_TENANT')}
        </Button>
      </div>
    </Dialog>
  );
}
