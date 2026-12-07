/**
 * RotateApiKeyDialog
 *
 * Dialog to rotate an existing API key. Accepts an optional grace period (0-168
 * hours) during which the old secret keeps working, then surfaces the new
 * one-time plaintext secret (ApiKeySecretReveal) with the same never-shown-again
 * warning as creation.
 */

import { useCallback, useState } from 'react';
import { useI18n } from '@/i18n';
import { logger } from '@/utils/logger';
import { Dialog, Button, Input } from '@/config/design-system';
import { useRotateApiKey, type ApiKey, type ApiKeySecretResult } from '../api/apiKeyHooks';
import { ApiKeySecretReveal } from './ApiKeySecretReveal';

interface RotateApiKeyDialogProps {
  isOpen: boolean;
  onClose: () => void;
  apiKey: ApiKey | null;
}

const MAX_GRACE_HOURS = 168;

export function RotateApiKeyDialog({ isOpen, onClose, apiKey }: RotateApiKeyDialogProps) {
  const { t } = useI18n(['settings', 'common']);
  const rotateApiKey = useRotateApiKey();

  const [graceHours, setGraceHours] = useState('');
  const [error, setError] = useState<string | null>(null);
  const [secret, setSecret] = useState<ApiKeySecretResult | null>(null);

  const handleClose = useCallback(() => {
    setGraceHours('');
    setError(null);
    setSecret(null);
    onClose();
  }, [onClose]);

  const handleSubmit = useCallback(() => {
    if (!apiKey) return;

    let grace: number | undefined;
    if (graceHours.trim()) {
      const parsed = Number(graceHours);
      if (Number.isNaN(parsed) || parsed < 0 || parsed > MAX_GRACE_HOURS) {
        setError(t('API_KEYS.ROTATE.GRACE_ERROR'));
        return;
      }
      grace = parsed;
    }
    setError(null);

    rotateApiKey.mutate(
      { keyId: apiKey.keyId, ...(grace != null ? { graceHours: grace } : {}) },
      {
        onSuccess: (result) => {
          logger.info('[RotateApiKeyDialog] API key rotated', { keyId: apiKey.keyId });
          setSecret(result);
        },
        onError: (err) => {
          logger.error('[RotateApiKeyDialog] Rotate failed', { error: err });
          setError(err instanceof Error ? err.message : t('API_KEYS.ROTATE.ERROR'));
        },
      }
    );
  }, [apiKey, graceHours, t, rotateApiKey]);

  return (
    <Dialog isOpen={isOpen} onClose={handleClose} size="md">
      <h2 className="text-lg font-semibold text-text">{t('API_KEYS.ROTATE.TITLE')}</h2>

      {secret ? (
        <div className="mt-4 space-y-4">
          <ApiKeySecretReveal secret={secret.apiKey} warning={secret.warning} />
          <div className="flex justify-end pt-2">
            <Button variant="primary" onPress={handleClose}>
              {t('common:ACTIONS.CLOSE')}
            </Button>
          </div>
        </div>
      ) : (
        <>
          <p className="mt-1 text-sm text-text-secondary">
            {t('API_KEYS.ROTATE.DESC', { name: apiKey?.name ?? '' })}
          </p>

          <div className="mt-4 space-y-2">
            <Input
              type="number"
              label={t('API_KEYS.ROTATE.GRACE_LABEL')}
              placeholder={t('API_KEYS.ROTATE.GRACE_PLACEHOLDER')}
              value={graceHours}
              onChange={setGraceHours}
              isInvalid={!!error}
            />
            <p className="text-xs text-text-secondary">{t('API_KEYS.ROTATE.GRACE_HELP')}</p>
            {error && <p className="text-xs text-danger">{error}</p>}
          </div>

          <div className="flex justify-end gap-2 pt-6">
            <Button variant="ghost" onPress={handleClose}>
              {t('common:ACTIONS.CANCEL')}
            </Button>
            <Button
              variant="primary"
              onPress={handleSubmit}
              isDisabled={!apiKey || rotateApiKey.isPending}
            >
              {rotateApiKey.isPending
                ? t('API_KEYS.ROTATE.SUBMITTING')
                : t('API_KEYS.ROTATE.SUBMIT')}
            </Button>
          </div>
        </>
      )}
    </Dialog>
  );
}
