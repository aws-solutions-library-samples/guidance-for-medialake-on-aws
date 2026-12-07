/**
 * ServiceRoutingTab
 *
 * Displays service routing configuration for a satellite region:
 *   - Routing mode selector (Auto, Local Only, Proxy Only)
 *   - Proxy timeout display
 *   - Proxy regions with status and available services
 *   - Capability matrix showing resolved route per service/capability
 */

import { useState, useMemo } from 'react';
import { useI18n } from '@/i18n';
import { Surface, Badge, Button, Radio, RadioGroup } from '@/shared/components/ui/primitives';
import type { SatelliteRecord, ProxyRegionConfig } from '../types';
import { logger } from '@/utils/logger';

// Types

type RoutingMode = 'auto' | 'local_only' | 'proxy_only';

interface ResolvedRoute {
  service: string;
  capability: string;
  tier: 'LOCAL' | 'INFERENCE_PROFILE' | 'ACCOUNT_LOCAL_PROXY' | 'PRIMARY_PROXY' | 'UNAVAILABLE';
  proxyRegion?: string;
}

interface ServiceRoutingTabProps {
  satellite: SatelliteRecord;
}

// Mock resolved routes (would come from API in production)

// eslint-disable-next-line @typescript-eslint/no-unused-vars
function buildMockRoutes(_satellite: SatelliteRecord): ResolvedRoute[] {
  const services = [
    { service: 'bedrock', capability: 'claude-sonnet', tier: 'LOCAL' as const },
    { service: 'bedrock', capability: 'claude-haiku', tier: 'LOCAL' as const },
    { service: 'textract', capability: 'document-analysis', tier: 'LOCAL' as const },
    { service: 'rekognition', capability: 'detect-labels', tier: 'LOCAL' as const },
    {
      service: 'transcribe',
      capability: 'transcription',
      tier: 'ACCOUNT_LOCAL_PROXY' as const,
      proxyRegion: 'us-east-1',
    },
    { service: 'comprehend', capability: 'sentiment', tier: 'PRIMARY_PROXY' as const },
    {
      service: 'bedrock',
      capability: 'stable-diffusion',
      tier: 'INFERENCE_PROFILE' as const,
    },
    { service: 'mediaconvert', capability: 'transcode', tier: 'UNAVAILABLE' as const },
  ];
  return services.map((s) => ({ ...s }));
}

// Sub-components

function ProxyRegionsTable({ proxyRegions }: { proxyRegions: ProxyRegionConfig[] }) {
  const { t } = useI18n('settings');

  if (!proxyRegions.length) {
    return (
      <p className="text-sm text-[var(--color-text-secondary)] py-4">
        {t('REGIONS.SERVICE_ROUTING.NO_PROXY_REGIONS')}
      </p>
    );
  }

  return (
    <div className="overflow-x-auto">
      <table className="w-full text-sm" role="table">
        <thead>
          <tr className="border-b border-[var(--color-border)]">
            <th className="text-left py-2 px-3 text-xs font-medium text-[var(--color-text-secondary)]">
              {t('REGIONS.COLUMNS.REGION')}
            </th>
            <th className="text-left py-2 px-3 text-xs font-medium text-[var(--color-text-secondary)]">
              {t('REGIONS.SERVICE_ROUTING.PROXY_REGION_STATUS')}
            </th>
            <th className="text-left py-2 px-3 text-xs font-medium text-[var(--color-text-secondary)]">
              {t('REGIONS.SERVICE_ROUTING.PROXY_REGION_SERVICES')}
            </th>
          </tr>
        </thead>
        <tbody>
          {proxyRegions.map((pr) => (
            <tr key={pr.region} className="border-b border-[var(--color-border)]/50">
              <td className="py-2 px-3 font-mono text-xs">{pr.region}</td>
              <td className="py-2 px-3">
                <Badge
                  variant={
                    pr.status === 'active'
                      ? 'success'
                      : pr.status === 'error'
                        ? 'danger'
                        : 'primary'
                  }
                >
                  {pr.status}
                </Badge>
              </td>
              <td className="py-2 px-3 text-[var(--color-text-secondary)]">
                {pr.availableServices.join(', ') || '—'}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function CapabilityMatrix({ routes }: { routes: ResolvedRoute[] }) {
  const { t } = useI18n('settings');

  const tierBadge = (route: ResolvedRoute) => {
    switch (route.tier) {
      case 'LOCAL':
        return <Badge variant="success">{t('REGIONS.SERVICE_ROUTING.ROUTE_LOCAL')}</Badge>;
      case 'INFERENCE_PROFILE':
        return (
          <Badge variant="primary">{t('REGIONS.SERVICE_ROUTING.ROUTE_INFERENCE_PROFILE')}</Badge>
        );
      case 'ACCOUNT_LOCAL_PROXY':
        return (
          <Badge variant="warning">
            {t('REGIONS.SERVICE_ROUTING.ROUTE_PROXY', {
              region: route.proxyRegion ?? '',
            })}
          </Badge>
        );
      case 'PRIMARY_PROXY':
        return <Badge variant="warning">{t('REGIONS.SERVICE_ROUTING.ROUTE_PRIMARY')}</Badge>;
      case 'UNAVAILABLE':
        return <Badge variant="danger">{t('REGIONS.SERVICE_ROUTING.ROUTE_UNAVAILABLE')}</Badge>;
      default:
        return null;
    }
  };

  return (
    <div className="overflow-x-auto">
      <table className="w-full text-sm" role="table">
        <thead>
          <tr className="border-b border-[var(--color-border)]">
            <th className="text-left py-2 px-3 text-xs font-medium text-[var(--color-text-secondary)]">
              {t('REGIONS.SERVICE_ROUTING.SERVICE')}
            </th>
            <th className="text-left py-2 px-3 text-xs font-medium text-[var(--color-text-secondary)]">
              {t('REGIONS.SERVICE_ROUTING.CAPABILITY')}
            </th>
            <th className="text-left py-2 px-3 text-xs font-medium text-[var(--color-text-secondary)]">
              {t('REGIONS.SERVICE_ROUTING.RESOLVED_ROUTE')}
            </th>
          </tr>
        </thead>
        <tbody>
          {routes.map((route) => (
            <tr
              key={`${route.service}-${route.capability}`}
              className="border-b border-[var(--color-border)]/50"
            >
              <td className="py-2 px-3 font-medium text-[var(--color-text)]">{route.service}</td>
              <td className="py-2 px-3 text-[var(--color-text-secondary)]">{route.capability}</td>
              <td className="py-2 px-3">{tierBadge(route)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

// Main component

export function ServiceRoutingTab({ satellite }: ServiceRoutingTabProps) {
  const { t } = useI18n('settings');
  const [routingMode, setRoutingMode] = useState<RoutingMode>('auto');
  const [isSaving, setIsSaving] = useState(false);

  const proxyRegions = satellite.proxyRegions ?? [];
  const routes = useMemo(() => buildMockRoutes(satellite), [satellite]);

  const handleSaveOverrides = () => {
    setIsSaving(true);
    // In production this would call a dedicated endpoint for capability overrides
    logger.info('[ServiceRoutingTab] Saving overrides', {
      satelliteId: satellite.id,
      routingMode,
    });
    // Simulate save
    setTimeout(() => setIsSaving(false), 500);
  };

  return (
    <div className="space-y-6">
      {/* Routing Mode */}
      <Surface variant="panel">
        <Surface.Header>
          <h3 className="text-base font-medium text-[var(--color-text)]">
            {t('REGIONS.SERVICE_ROUTING.ROUTING_MODE')}
          </h3>
        </Surface.Header>
        <Surface.Body>
          <RadioGroup value={routingMode} onChange={(v) => setRoutingMode(v as RoutingMode)}>
            <div className="space-y-3">
              <Radio value="auto">
                <div>
                  <span className="font-medium text-sm">
                    {t('REGIONS.SERVICE_ROUTING.ROUTING_MODE_AUTO')}
                  </span>
                  <p className="text-xs text-[var(--color-text-secondary)]">
                    {t('REGIONS.SERVICE_ROUTING.ROUTING_MODE_AUTO_DESC')}
                  </p>
                </div>
              </Radio>
              <Radio value="local_only">
                <div>
                  <span className="font-medium text-sm">
                    {t('REGIONS.SERVICE_ROUTING.ROUTING_MODE_LOCAL_ONLY')}
                  </span>
                  <p className="text-xs text-[var(--color-text-secondary)]">
                    {t('REGIONS.SERVICE_ROUTING.ROUTING_MODE_LOCAL_ONLY_DESC')}
                  </p>
                </div>
              </Radio>
              <Radio value="proxy_only">
                <div>
                  <span className="font-medium text-sm">
                    {t('REGIONS.SERVICE_ROUTING.ROUTING_MODE_PROXY_ONLY')}
                  </span>
                  <p className="text-xs text-[var(--color-text-secondary)]">
                    {t('REGIONS.SERVICE_ROUTING.ROUTING_MODE_PROXY_ONLY_DESC')}
                  </p>
                </div>
              </Radio>
            </div>
          </RadioGroup>
        </Surface.Body>
      </Surface>

      {/* Proxy Regions */}
      <Surface variant="panel">
        <Surface.Header>
          <h3 className="text-base font-medium text-[var(--color-text)]">
            {t('REGIONS.SERVICE_ROUTING.PROXY_REGIONS')}
          </h3>
        </Surface.Header>
        <Surface.Body className="p-0">
          <ProxyRegionsTable proxyRegions={proxyRegions} />
        </Surface.Body>
      </Surface>

      {/* Capability Matrix */}
      <Surface variant="panel">
        <Surface.Header>
          <div className="flex items-center justify-between">
            <div>
              <h3 className="text-base font-medium text-[var(--color-text)]">
                {t('REGIONS.SERVICE_ROUTING.CAPABILITY_MATRIX')}
              </h3>
              <p className="text-xs text-[var(--color-text-secondary)] mt-0.5">
                {t('REGIONS.SERVICE_ROUTING.CAPABILITY_MATRIX_DESC')}
              </p>
            </div>
            <Button variant="primary" size="sm" onPress={handleSaveOverrides} isDisabled={isSaving}>
              {isSaving
                ? t('REGIONS.SERVICE_ROUTING.SAVING')
                : t('REGIONS.SERVICE_ROUTING.SAVE_OVERRIDES')}
            </Button>
          </div>
        </Surface.Header>
        <Surface.Body className="p-0">
          <CapabilityMatrix routes={routes} />
        </Surface.Body>
      </Surface>
    </div>
  );
}
