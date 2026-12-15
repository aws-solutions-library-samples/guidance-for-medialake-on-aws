/**
 * RotateCredentialsDialog
 *
 * Collects the REPLACEMENT credential values and rotates an integration.
 *
 * This exists because rotation is not a no-op the server can perform alone: the
 * new secret material comes from the operator. The detail view previously called
 * the rotate mutation with an empty `credentials: {}` body, which the backend
 * rejects (`validate_credentials_schema` requires every field for the auth
 * method), so the action could not succeed — the button looked functional and
 * always failed.
 *
 * Field rendering is delegated to `CredentialFields`, the same component the
 * create dialog uses, so the inputs for an auth method cannot drift between
 * creating and rotating.
 */

import { useCallback, useMemo, useState } from 'react';
import { useI18n } from '@/i18n';
import { Dialog, Button } from '@/shared/components/ui/primitives';
import { toast } from '@/shared/toast';
import { useRotateCredentials } from '@/features/integrations/api';
import { defaultUrlProvider, SERVER_OWNED_CREDENTIAL_FIELDS } from '@/features/integrations/oauth';
import type { Integration } from '@/features/integrations/types';
import { CredentialFields } from './CreateIntegrationDialog';

export interface RotateCredentialsDialogProps {
  isOpen: boolean;
  onClose: () => void;
  integration: Integration;
}

/**
 * Required credential keys per auth method — mirrors AUTH_METHOD_SCHEMAS in
 * `backend/src/integrations/domain/validation.py`. Kept here so the dialog can
 * block an incomplete rotation locally instead of relying on a 400.
 */
const REQUIRED_FIELDS: Record<string, string[]> = {
  basic_auth: ['username', 'password'],
  api_key: ['apiKey'],
  aws_iam_role: ['roleArn'],
  oauth2_client_credentials: ['clientId', 'clientSecret', 'tokenUrl'],
  oauth2_authorization_code: ['clientId', 'clientSecret', 'authorizationUrl', 'tokenUrl'],
  opaque: ['value'],
};

/**
 * A masked credential value, as the API returns it: a fixed-shape mask, optionally
 * followed by the last three characters. Anything matching this is a placeholder we
 * must NOT send back as if it were the real value.
 */
const MASKED_VALUE = /^\*{8}/;

/**
 * Seed the form with the integration's existing NON-secret credential fields.
 *
 * Rotation replaces the whole credential document, so anything the operator does
 * not retype is lost. For `api_key` that would silently drop a custom
 * `headerName`/`headerPrefix`, and for OAuth the `tokenUrl` — leaving a
 * syntactically valid credential that no longer works. Secret fields are masked in
 * the API response, so those are deliberately left blank for the operator to
 * supply; only the readable configuration is carried over.
 */
export function prefillFromExisting(
  credentials: Record<string, string>,
  provider?: string | null
): Record<string, string> {
  // The service writes the token fields and, for a provider with fixed OAuth
  // addresses, the addresses and scopes; sending any of them back is refused.
  const skipped = new Set([
    ...SERVER_OWNED_CREDENTIAL_FIELDS,
    ...(defaultUrlProvider(provider)?.fixedFields ?? []),
  ]);
  return Object.fromEntries(
    Object.entries(credentials ?? {}).filter(
      ([key, value]) =>
        !skipped.has(key) && typeof value === 'string' && value !== '' && !MASKED_VALUE.test(value)
    )
  );
}

export function RotateCredentialsDialog({
  isOpen,
  onClose,
  integration,
}: RotateCredentialsDialogProps) {
  const { t } = useI18n(['integrations', 'common']);
  const rotate = useRotateCredentials();

  const [credentials, setCredentials] = useState<Record<string, string>>(() =>
    prefillFromExisting(integration.credentials, integration.provider)
  );
  const [error, setError] = useState<string | null>(null);

  // Re-seed if this instance is reused for a different integration. `useState`
  // initialisers run only on mount, so a reused dialog would otherwise carry the
  // PREVIOUS integration's credential fields and could rotate one integration using
  // another's values. IntegrationsPage also keys this component, but the dialog is
  // exported, so it does not rely on every caller doing that. This is React's
  // adjust-state-on-prop-change pattern (during render — not an effect, which trips
  // the cascading-render rule).
  const [seededFor, setSeededFor] = useState(integration.integrationId);
  if (seededFor !== integration.integrationId) {
    setSeededFor(integration.integrationId);
    setCredentials(prefillFromExisting(integration.credentials, integration.provider));
    setError(null);
  }

  const required = useMemo(
    () =>
      defaultUrlProvider(integration.provider)
        ? ['clientId', 'clientSecret']
        : (REQUIRED_FIELDS[integration.authMethod] ?? []),
    [integration.authMethod, integration.provider]
  );

  const missing = useMemo(
    () => required.filter((field) => !credentials[field]?.trim()),
    [required, credentials]
  );

  const handleUpdate = useCallback((key: string, value: string) => {
    setCredentials((prev) => ({ ...prev, [key]: value }));
    setError(null);
  }, []);

  const handleClose = useCallback(() => {
    // Reset to the carried-over config, not to empty, so reopening the dialog does
    // not present a form that would drop the readable settings on submit.
    setCredentials(prefillFromExisting(integration.credentials, integration.provider));
    setError(null);
    onClose();
  }, [onClose, integration.credentials, integration.provider]);

  const handleRotate = useCallback(() => {
    if (missing.length > 0) {
      setError(t('ERRORS.ROTATE_MISSING_FIELDS'));
      return;
    }
    rotate.mutate(
      { id: integration.integrationId, credentials },
      {
        onSuccess: () => {
          toast.success(t('TOAST.ROTATE_SUCCESS'));
          handleClose();
        },
        onError: () => setError(t('ERRORS.ROTATE_FAILED')),
      }
    );
  }, [missing, rotate, integration.integrationId, credentials, t, handleClose]);

  return (
    <Dialog isOpen={isOpen} onClose={handleClose} size="md" aria-label={t('DIALOGS.ROTATE_TITLE')}>
      <div className="space-y-4">
        <div>
          <h2 className="text-lg font-semibold text-[var(--color-text)]">
            {t('DIALOGS.ROTATE_TITLE')}
          </h2>
          <p className="text-sm text-[var(--color-text-secondary)] mt-1">
            {t('DIALOGS.ROTATE_DESC', { name: integration.displayName || integration.name })}
          </p>
        </div>

        {/* The previous value stays retrievable as AWSPREVIOUS for one version, but
            anything still using it keeps working only until its cache expires. */}
        <p className="rounded-md border border-warning/40 bg-warning/10 px-3 py-2 text-xs text-[var(--color-text)]">
          {t('DIALOGS.ROTATE_WARNING')}
        </p>

        <CredentialFields
          authMethod={integration.authMethod}
          integrationType={integration.type}
          provider={integration.provider}
          credentials={credentials}
          onUpdate={handleUpdate}
          t={t}
        />

        {error && <p className="text-sm text-danger">{error}</p>}

        <div className="flex justify-end gap-2">
          <Button variant="ghost" onPress={handleClose}>
            {t('common:ACTIONS.CANCEL')}
          </Button>
          <Button
            variant="primary"
            onPress={handleRotate}
            isPending={rotate.isPending}
            isDisabled={missing.length > 0}
          >
            {t('ACTIONS.ROTATE')}
          </Button>
        </div>
      </div>
    </Dialog>
  );
}
