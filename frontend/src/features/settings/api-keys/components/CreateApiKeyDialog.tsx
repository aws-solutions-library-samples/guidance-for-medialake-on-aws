/**
 * CreateApiKeyDialog
 *
 * Dialog form to mint a new API key. Fields:
 *   - name (min 3)
 *   - expiry (ISO date, required)
 *   - allowed actions (comma-separated, min 1)
 *   - allowed resources (optional, comma-separated)
 *   - allowed IPs (optional, comma-separated)
 *   - rate limit (optional requests-per-minute + burst)
 *
 * On success the one-time plaintext secret is shown in a copy-to-clipboard block
 * (ApiKeySecretReveal) with a prominent warning; it is never retrievable again.
 */

import { useCallback, useState } from 'react';
import { useI18n } from '@/i18n';
import { logger } from '@/utils/logger';
import { Dialog, Button, Input, TextArea } from '@/config/design-system';
import { useCreateApiKey, type ApiKeySecretResult } from '../api/apiKeyHooks';
import { ApiKeySecretReveal } from './ApiKeySecretReveal';

interface CreateApiKeyDialogProps {
  isOpen: boolean;
  onClose: () => void;
}

/** Split a comma / newline separated string into trimmed, non-empty tokens. */
function parseList(value: string): string[] {
  return value
    .split(/[\n,]/)
    .map((v) => v.trim())
    .filter(Boolean);
}

interface FieldErrors {
  name?: string;
  expiresAt?: string;
  allowedActions?: string;
}

export function CreateApiKeyDialog({ isOpen, onClose }: CreateApiKeyDialogProps) {
  const { t } = useI18n(['settings', 'common']);
  const createApiKey = useCreateApiKey();

  const [name, setName] = useState('');
  const [expiresAt, setExpiresAt] = useState('');
  const [actions, setActions] = useState('');
  const [resources, setResources] = useState('');
  const [ips, setIps] = useState('');
  const [requestsPerMinute, setRequestsPerMinute] = useState('');
  const [burst, setBurst] = useState('');
  const [errors, setErrors] = useState<FieldErrors>({});
  const [secret, setSecret] = useState<ApiKeySecretResult | null>(null);

  const resetForm = useCallback(() => {
    setName('');
    setExpiresAt('');
    setActions('');
    setResources('');
    setIps('');
    setRequestsPerMinute('');
    setBurst('');
    setErrors({});
    setSecret(null);
  }, []);

  const handleClose = useCallback(() => {
    resetForm();
    onClose();
  }, [resetForm, onClose]);

  const handleSubmit = useCallback(() => {
    const trimmedName = name.trim();
    const parsedActions = parseList(actions);
    const validationErrors: FieldErrors = {};

    if (trimmedName.length < 3) {
      validationErrors.name = t('API_KEYS.FORM.NAME_ERROR');
    }
    if (!expiresAt) {
      validationErrors.expiresAt = t('API_KEYS.FORM.EXPIRY_ERROR');
    }
    if (parsedActions.length === 0) {
      validationErrors.allowedActions = t('API_KEYS.FORM.ACTIONS_ERROR');
    }

    if (Object.keys(validationErrors).length > 0) {
      setErrors(validationErrors);
      return;
    }
    setErrors({});

    // The date input yields YYYY-MM-DD; normalize to an ISO timestamp (UTC).
    const expiresIso = new Date(`${expiresAt}T23:59:59Z`).toISOString();
    const rpm = Number(requestsPerMinute);
    const burstValue = Number(burst);
    const rateLimit =
      requestsPerMinute || burst
        ? {
            ...(requestsPerMinute && !Number.isNaN(rpm) ? { requestsPerMinute: rpm } : {}),
            ...(burst && !Number.isNaN(burstValue) ? { burst: burstValue } : {}),
          }
        : undefined;

    createApiKey.mutate(
      {
        name: trimmedName,
        expiresAt: expiresIso,
        allowedActions: parsedActions,
        allowedResources: parseList(resources),
        allowedIps: parseList(ips),
        ...(rateLimit && Object.keys(rateLimit).length > 0 ? { rateLimit } : {}),
      },
      {
        onSuccess: (result) => {
          logger.info('[CreateApiKeyDialog] API key created', { keyId: result.key.keyId });
          setSecret(result);
        },
        onError: (err) => {
          logger.error('[CreateApiKeyDialog] Create failed', { error: err });
        },
      }
    );
  }, [name, expiresAt, actions, resources, ips, requestsPerMinute, burst, t, createApiKey]);

  return (
    <Dialog isOpen={isOpen} onClose={handleClose} size="lg">
      <h2 className="text-lg font-semibold text-text">{t('API_KEYS.CREATE.TITLE')}</h2>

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
          <p className="mt-1 text-sm text-text-secondary">{t('API_KEYS.CREATE.DESC')}</p>

          <div className="mt-4 space-y-4">
            <div>
              <Input
                label={t('API_KEYS.FORM.NAME')}
                placeholder={t('API_KEYS.FORM.NAME_PLACEHOLDER')}
                value={name}
                onChange={setName}
                isInvalid={!!errors.name}
              />
              {errors.name && <p className="mt-1 text-xs text-danger">{errors.name}</p>}
            </div>

            <div>
              <Input
                type="date"
                label={t('API_KEYS.FORM.EXPIRY')}
                value={expiresAt}
                onChange={setExpiresAt}
                isInvalid={!!errors.expiresAt}
              />
              {errors.expiresAt && <p className="mt-1 text-xs text-danger">{errors.expiresAt}</p>}
            </div>

            <div>
              <TextArea
                label={t('API_KEYS.FORM.ACTIONS')}
                placeholder={t('API_KEYS.FORM.ACTIONS_PLACEHOLDER')}
                value={actions}
                onChange={setActions}
                rows={2}
                isInvalid={!!errors.allowedActions}
              />
              <p className="mt-1 text-xs text-text-secondary">{t('API_KEYS.FORM.ACTIONS_HELP')}</p>
              {errors.allowedActions && (
                <p className="mt-1 text-xs text-danger">{errors.allowedActions}</p>
              )}
            </div>

            <div>
              <TextArea
                label={t('API_KEYS.FORM.RESOURCES')}
                placeholder={t('API_KEYS.FORM.RESOURCES_PLACEHOLDER')}
                value={resources}
                onChange={setResources}
                rows={2}
              />
              <p className="mt-1 text-xs text-text-secondary">
                {t('API_KEYS.FORM.RESOURCES_HELP')}
              </p>
            </div>

            <div>
              <TextArea
                label={t('API_KEYS.FORM.IPS')}
                placeholder={t('API_KEYS.FORM.IPS_PLACEHOLDER')}
                value={ips}
                onChange={setIps}
                rows={2}
              />
              <p className="mt-1 text-xs text-text-secondary">{t('API_KEYS.FORM.IPS_HELP')}</p>
            </div>

            <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
              <Input
                type="number"
                label={t('API_KEYS.FORM.RATE_LIMIT_RPM')}
                placeholder={t('API_KEYS.FORM.RATE_LIMIT_RPM_PLACEHOLDER')}
                value={requestsPerMinute}
                onChange={setRequestsPerMinute}
              />
              <Input
                type="number"
                label={t('API_KEYS.FORM.RATE_LIMIT_BURST')}
                placeholder={t('API_KEYS.FORM.RATE_LIMIT_BURST_PLACEHOLDER')}
                value={burst}
                onChange={setBurst}
              />
            </div>
          </div>

          <div className="flex justify-end gap-2 pt-6">
            <Button variant="ghost" onPress={handleClose}>
              {t('common:ACTIONS.CANCEL')}
            </Button>
            <Button variant="primary" onPress={handleSubmit} isDisabled={createApiKey.isPending}>
              {createApiKey.isPending
                ? t('API_KEYS.CREATE.SUBMITTING')
                : t('API_KEYS.CREATE.SUBMIT')}
            </Button>
          </div>
        </>
      )}
    </Dialog>
  );
}
