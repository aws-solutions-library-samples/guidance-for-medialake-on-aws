/**
 * OnboardProviderDialog — dialog for onboarding a new inference provider.
 *
 * Flow:
 * 1. User selects a provider type (Bedrock, Fireworks, fal, TwelveLabs, Custom,
 *    Internal)
 * 2. For non-Bedrock providers, user selects an existing integration
 *    (created via the Integrations page with type=inference_provider)
 * 3. On submit, creates the provider with credentialRef pointing to the
 *    selected integration, which triggers model discovery via EventBridge
 */

import { useState, useMemo } from 'react';
import {
  Dialog,
  Button,
  Input,
  Select,
  SelectItem,
  Surface,
} from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import { useCreateProvider, useProviders } from '../api';
import { ApiError } from '@/shared/api';
import { useIntegrations } from '@/features/integrations/api';
import type { ProviderType } from '../types';
import { AlertCircle } from 'lucide-react';

interface OnboardProviderDialogProps {
  isOpen: boolean;
  onClose: () => void;
}

const providerTypeOptions: { id: ProviderType; labelKey: string }[] = [
  { id: 'bedrock', labelKey: 'AI_MODELS.PROVIDER_TYPES.BEDROCK' },
  { id: 'fireworks', labelKey: 'AI_MODELS.PROVIDER_TYPES.FIREWORKS' },
  { id: 'fal', labelKey: 'AI_MODELS.PROVIDER_TYPES.FAL' },
  { id: 'meta', labelKey: 'AI_MODELS.PROVIDER_TYPES.META' },
  { id: 'twelvelabs', labelKey: 'AI_MODELS.PROVIDER_TYPES.TWELVELABS' },
  { id: 'higgsfield', labelKey: 'AI_MODELS.PROVIDER_TYPES.HIGGSFIELD' },
  { id: 'elevenlabs', labelKey: 'AI_MODELS.PROVIDER_TYPES.ELEVENLABS' },
  { id: 'audioshake', labelKey: 'AI_MODELS.PROVIDER_TYPES.AUDIOSHAKE' },
  { id: 'huggingface', labelKey: 'AI_MODELS.PROVIDER_TYPES.HUGGINGFACE' },
  { id: 'custom', labelKey: 'AI_MODELS.PROVIDER_TYPES.CUSTOM' },
  { id: 'internal', labelKey: 'AI_MODELS.PROVIDER_TYPES.INTERNAL' },
];

export function OnboardProviderDialog({ isOpen, onClose }: OnboardProviderDialogProps) {
  const { t } = useI18n('workflows');
  const createProvider = useCreateProvider();
  // A provider's id IS its type (one per type per tenant), so a type already
  // onboarded cannot be onboarded again; say so up front instead of after a 409.
  // Keyed on providerId because that is exactly what the server's conflict check
  // compares (a legacy provider under another id does not block its type).
  const { data: providers } = useProviders(undefined, { enabled: isOpen });
  const onboardedTypes = useMemo(
    () => new Set((Array.isArray(providers) ? providers : []).map((p) => p.providerId)),
    [providers]
  );

  const [displayName, setDisplayName] = useState('');
  const [providerType, setProviderType] = useState<ProviderType>('bedrock');
  const [credentialRef, setCredentialRef] = useState('');
  const [autoSync, setAutoSync] = useState(true);

  const needsCredential = providerType !== 'bedrock';
  const alreadyOnboarded = onboardedTypes.has(providerType);

  // Placeholders follow the selected type. They were hard-coded to Fireworks
  // ("my-fireworks" / "Fireworks AI"), which read as the expected values when
  // onboarding any other provider (observed with Higgsfield on a test deployment).
  const selectedTypeOption = providerTypeOptions.find((o) => o.id === providerType);
  const selectedTypeLabel = selectedTypeOption ? t(selectedTypeOption.labelKey) : '';

  // Fetch integrations of type inference_provider to let user pick one
  const { data: integrations, isLoading: integrationsLoading } = useIntegrations(
    { type: 'inference_provider' },
    { enabled: needsCredential && isOpen }
  );

  // Filter integrations to match the selected provider type
  const availableIntegrations = useMemo(() => {
    if (!integrations) return [];
    return integrations.filter((i) => !i.provider || i.provider === providerType);
  }, [integrations, providerType]);

  const integrationItems = useMemo(
    () =>
      availableIntegrations.map((i) => ({
        id: i.integrationId,
        name: i.displayName || i.name,
      })),
    [availableIntegrations]
  );

  const handleClose = () => {
    onClose();
    setDisplayName('');
    setProviderType('bedrock');
    setCredentialRef('');
    setAutoSync(true);
    createProvider.reset();
  };

  const canSubmit =
    displayName.trim().length > 0 &&
    !alreadyOnboarded &&
    (!needsCredential || credentialRef.length > 0) &&
    !createProvider.isPending;

  const handleSubmit = () => {
    createProvider.mutate(
      {
        type: providerType,
        displayName: displayName.trim(),
        ...(needsCredential && credentialRef ? { credentialRef } : {}),
        config: { autoSyncModels: autoSync },
      },
      {
        onSuccess: handleClose,
      }
    );
  };

  return (
    <Dialog
      isOpen={isOpen}
      onClose={handleClose}
      size="md"
      aria-label={t('AI_MODELS.PROVIDERS.ONBOARD')}
    >
      <h2 className="text-lg font-semibold text-text">{t('AI_MODELS.PROVIDERS.ONBOARD')}</h2>

      <div className="space-y-4 mt-4">
        <Select
          label={t('AI_MODELS.FIELDS.PROVIDER_TYPE')}
          items={providerTypeOptions}
          selectedKey={providerType}
          onSelectionChange={(key) => {
            setProviderType(key as ProviderType);
            setCredentialRef('');
          }}
        >
          {(item) => <SelectItem id={item.id}>{t(item.labelKey)}</SelectItem>}
        </Select>
        {alreadyOnboarded && (
          <p className="text-xs text-warning" role="status">
            {t('AI_MODELS.PROVIDERS.ALREADY_ONBOARDED', { type: selectedTypeLabel })}
          </p>
        )}

        {/* No "Provider ID" field: the id IS the type. Adapters, model references
            and shipped templates all address a provider as `bedrock`, `twelvelabs`,
            … so a typed id (the old placeholder suggested `my-bedrock`) produced a
            provider nothing could invoke. The server sets it from the type. */}
        <Input
          label={t('AI_MODELS.FIELDS.DISPLAY_NAME')}
          value={displayName}
          onChange={setDisplayName}
          placeholder={selectedTypeLabel}
          isRequired
        />

        {/* Integration selector for non-Bedrock providers */}
        {needsCredential && (
          <div className="space-y-2">
            {integrationItems.length > 0 ? (
              <Select
                label={t('AI_MODELS.PROVIDERS.SELECT_INTEGRATION')}
                items={integrationItems}
                selectedKey={credentialRef || null}
                onSelectionChange={(key) => setCredentialRef(key as string)}
                placeholder={t('AI_MODELS.PROVIDERS.SELECT_INTEGRATION_PLACEHOLDER')}
              >
                {(item) => <SelectItem id={item.id}>{item.name}</SelectItem>}
              </Select>
            ) : (
              <Surface variant="raised" className="p-4">
                <div className="flex items-start gap-3">
                  <AlertCircle className="w-5 h-5 text-warning shrink-0 mt-0.5" />
                  <div className="space-y-1">
                    <p className="text-sm font-medium text-text">
                      {t('AI_MODELS.PROVIDERS.NO_INTEGRATIONS')}
                    </p>
                    <p className="text-xs text-text-secondary">
                      {t('AI_MODELS.PROVIDERS.NO_INTEGRATIONS_DESC')}
                    </p>
                  </div>
                </div>
              </Surface>
            )}
            {integrationsLoading && (
              <p className="text-xs text-text-secondary">{t('common:ACTIONS.LOADING')}</p>
            )}
          </div>
        )}
      </div>

      {/* A rejected create used to leave the dialog open with no visible change —
          the reason only reached the console. */}
      {createProvider.isError && (
        <p className="mt-3 text-sm text-danger" role="alert">
          {ApiError.isApiError(createProvider.error)
            ? createProvider.error.toUserMessage()
            : t('AI_MODELS.PROVIDERS.CREATE_FAILED')}
        </p>
      )}

      <div className="flex justify-end gap-2 pt-4">
        <Button variant="ghost" onPress={handleClose}>
          {t('common:ACTIONS.CANCEL')}
        </Button>
        <Button
          variant="primary"
          onPress={handleSubmit}
          isDisabled={!canSubmit}
          isPending={createProvider.isPending}
        >
          {t('common:ACTIONS.CREATE')}
        </Button>
      </div>
    </Dialog>
  );
}
