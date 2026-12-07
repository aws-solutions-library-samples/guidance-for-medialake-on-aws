/**
 * ProviderList — list of inference providers with detail view.
 */

import { useState } from 'react';
import { Surface, Button, Badge, Spinner } from '@/shared/components/ui/primitives';
import { Plus } from 'lucide-react';
import { useI18n } from '@/i18n';
import { PermissionGate } from '@/authorization';
import { useProviders } from '../api';
import { OnboardProviderDialog } from './OnboardProviderDialog';
import { ProviderDetail } from './ProviderDetail';
import { providerTypeLabel } from '../utils/providerTypeLabel';
import type { Provider } from '../types';

const statusVariantMap: Record<string, 'success' | 'warning' | 'danger' | 'default'> = {
  active: 'success',
  inactive: 'default',
  error: 'danger',
};

export function ProviderList() {
  const { t } = useI18n('workflows');
  const [isOnboardOpen, setIsOnboardOpen] = useState(false);
  const [selectedProviderId, setSelectedProviderId] = useState<string | null>(null);
  const { data, isLoading } = useProviders({});

  const providers: Provider[] = (data as unknown as Provider[]) ?? [];

  if (selectedProviderId) {
    return (
      <ProviderDetail providerId={selectedProviderId} onBack={() => setSelectedProviderId(null)} />
    );
  }

  return (
    <div className="space-y-4">
      <div className="flex items-center justify-between">
        <p className="text-text-secondary">{t('AI_MODELS.PROVIDERS.DESCRIPTION')}</p>
        <PermissionGate action="create" subject="Integration">
          <Button variant="primary" onPress={() => setIsOnboardOpen(true)}>
            <Plus className="w-4 h-4" />
            {t('AI_MODELS.PROVIDERS.ONBOARD')}
          </Button>
        </PermissionGate>
      </div>

      {isLoading ? (
        <div className="flex justify-center py-12">
          <Spinner size="lg" />
        </div>
      ) : providers.length === 0 ? (
        <Surface variant="card">
          <Surface.Body>
            <div className="text-center py-8">
              <p className="text-text-secondary">{t('AI_MODELS.PROVIDERS.EMPTY')}</p>
            </div>
          </Surface.Body>
        </Surface>
      ) : (
        <div className="grid gap-3">
          {providers.map((provider) => (
            <Surface
              key={provider.providerId}
              variant="card"
              hover
              className="cursor-pointer"
              onClick={() => setSelectedProviderId(provider.providerId)}
            >
              <Surface.Body>
                <div className="flex items-center justify-between">
                  <div className="space-y-1">
                    <div className="flex items-center gap-2">
                      <span className="font-medium text-text">{provider.displayName}</span>
                      {provider.isSystem && (
                        <Badge variant="default">{t('AI_MODELS.PROVIDERS.SYSTEM')}</Badge>
                      )}
                    </div>
                    <p className="text-sm text-text-secondary">
                      {providerTypeLabel(t, provider.type)} &middot;{' '}
                      {t('AI_MODELS.PROVIDERS.MODEL_COUNT', { count: provider.modelCount })}
                    </p>
                  </div>
                  <Badge variant={statusVariantMap[provider.status] ?? 'default'}>
                    {t(`AI_MODELS.PROVIDERS.STATUS_${provider.status.toUpperCase()}`)}
                  </Badge>
                </div>
              </Surface.Body>
            </Surface>
          ))}
        </div>
      )}

      <OnboardProviderDialog isOpen={isOnboardOpen} onClose={() => setIsOnboardOpen(false)} />
    </div>
  );
}
