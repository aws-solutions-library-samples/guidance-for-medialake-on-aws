/**
 * RegionsListPage
 *
 * Displays primary region and all satellite regions in a table.
 * Shows status, type, connector count, pipeline count, layer sync, artifact sync.
 */

import { useMemo, useState } from 'react';
import { QueryErrorResetBoundary } from '@tanstack/react-query';
import { useI18n } from '@/i18n';
import {
  Surface,
  Badge,
  Button,
  Segment,
  SegmentedGroup,
  Spinner,
} from '@/shared/components/ui/primitives';
import { useNavigate, useSearch } from '@tanstack/react-router';
import { usePermission } from '@/authorization';
import { FeatureErrorBoundary } from '@/shared/components/errors';
import { logger } from '@/utils/logger';
import {
  RegionOwnerContext,
  useRegionOwner,
  useRegions,
  useSyncRegion,
  type RegionOwner,
} from '../api';
import { EnableRegionDialog } from './EnableRegionDialog';
import { CrossAccountOnboardingDialog } from './CrossAccountOnboardingDialog';
import { DecommissionDialog } from './DecommissionDialog';
import { UpdateRegionsDialog } from './UpdateRegionsDialog';
import { SatelliteRegionsGrid, isCrossAccountSatellite } from './satellite-columns';
import type { PrimaryRegionEntry, RegionEntry, SatelliteRecord } from '../types';

// Type guards

function isPrimary(entry: RegionEntry): entry is PrimaryRegionEntry {
  return 'isPrimary' in entry && entry.isPrimary === true;
}

// Status label helpers

function getStatusKey(status: 'active'): string {
  return `REGIONS.STATUS.${(status ?? 'active').toUpperCase()}`;
}

// Primary region strip (bespoke — non-uniform singleton, kept out of the grid)

function PrimaryRegionStrip({ primary }: { primary: PrimaryRegionEntry }) {
  const { t } = useI18n('settings');

  return (
    <div className="flex flex-wrap items-center gap-3 border-b border-[var(--color-border)] px-4 py-3">
      <div>
        <div className="flex items-center gap-2">
          <span className="font-medium text-[var(--color-text)]">{primary.displayName}</span>
          <Badge variant="primary">{t('REGIONS.PRIMARY')}</Badge>
        </div>
        <span className="text-xs text-[var(--color-text-secondary)]">{primary.region}</span>
      </div>
      <Badge variant="success">{t(getStatusKey('active'))}</Badge>
    </div>
  );
}

// Regions view: bespoke primary strip + satellites grid

function RegionsView({ regions }: { regions: RegionEntry[] }) {
  const syncRegion = useSyncRegion();
  const [decommissionTarget, setDecommissionTarget] = useState<SatelliteRecord | null>(null);
  const [updateTarget, setUpdateTarget] = useState<SatelliteRecord | null>(null);

  const { primary, satellites } = useMemo(() => {
    const p: PrimaryRegionEntry[] = [];
    const s: SatelliteRecord[] = [];
    for (const entry of regions) {
      if (isPrimary(entry)) {
        p.push(entry);
      } else {
        s.push(entry as SatelliteRecord);
      }
    }
    return { primary: p[0] ?? null, satellites: s };
  }, [regions]);

  const handleSync = (sat: SatelliteRecord) => {
    logger.info('[RegionsListPage] Sync triggered', { satelliteId: sat.id });
    syncRegion.mutate(sat.id);
  };

  const handleUpdate = (sat: SatelliteRecord) => {
    if (isCrossAccountSatellite(sat) && sat.accountId) {
      setUpdateTarget(sat);
    }
  };

  return (
    <div>
      {/* Primary region — bespoke static strip, NOT part of the grid */}
      {primary && <PrimaryRegionStrip primary={primary} />}

      {/* Satellite regions — migrated onto the shared data-grid */}
      {satellites.length > 0 && (
        <SatelliteRegionsGrid
          satellites={satellites}
          onSync={handleSync}
          onUpdate={handleUpdate}
          onDecommission={setDecommissionTarget}
        />
      )}

      {decommissionTarget && (
        <DecommissionDialog
          isOpen
          onClose={() => setDecommissionTarget(null)}
          satelliteId={decommissionTarget.id}
          satelliteName={decommissionTarget.displayName}
          satelliteRegion={decommissionTarget.region}
        />
      )}

      {updateTarget && updateTarget.accountId && (
        <UpdateRegionsDialog
          isOpen
          onClose={() => setUpdateTarget(null)}
          accountId={updateTarget.accountId}
          displayName={updateTarget.displayName}
        />
      )}
    </div>
  );
}

// Empty state

function EmptyState() {
  const { t } = useI18n('settings');
  const platform = useRegionOwner() === 'platform';

  return (
    <div className="py-16 text-center">
      <p className="text-lg font-medium text-[var(--color-text)]">
        {t(platform ? 'REGIONS.OWNER.PLATFORM_EMPTY_TITLE' : 'REGIONS.EMPTY_TITLE')}
      </p>
      <p className="text-sm text-[var(--color-text-secondary)] mt-1">
        {t(platform ? 'REGIONS.OWNER.PLATFORM_EMPTY_DESC' : 'REGIONS.EMPTY_DESC')}
      </p>
    </div>
  );
}

// Main page component

/**
 * The page for one owner. A platform administrator (`platform.locations:manage`) switches
 * between the tenant's regions and the platform's: the `PLATFORM` satellites that AI Models
 * locations attach to. The choice is in the URL (`?owner=platform`), so AI Models can link here.
 */
export function RegionsListPage() {
  const { can } = usePermission();
  const canPlatform = can('manage', 'PlatformModel');
  const search = useSearch({ strict: false }) as { owner?: string };
  const navigate = useNavigate();
  const owner: RegionOwner = canPlatform && search.owner === 'platform' ? 'platform' : 'tenant';
  const setOwner = (next: RegionOwner) =>
    void navigate({
      to: '.',
      search: (prev: Record<string, unknown>) => {
        const rest = { ...prev };
        delete rest.owner;
        return next === 'platform' ? { ...rest, owner: 'platform' } : rest;
      },
      replace: true,
    });
  return (
    <RegionOwnerContext.Provider value={owner}>
      <RegionsListPageForOwner
        key={owner}
        owner={owner}
        canPlatform={canPlatform}
        onOwnerChange={setOwner}
      />
    </RegionOwnerContext.Provider>
  );
}

function OwnerSwitch({
  owner,
  onChange,
}: {
  owner: RegionOwner;
  onChange: (owner: RegionOwner) => void;
}) {
  const { t } = useI18n('settings');
  return (
    <div className="space-y-2" data-testid="regions-owner">
      <SegmentedGroup
        aria-label={t('REGIONS.OWNER.LABEL')}
        value={owner}
        onChange={(v) => onChange(v as RegionOwner)}
      >
        <Segment value="tenant" className="h-8 px-3 text-sm" data-testid="regions-owner-tenant">
          {t('REGIONS.OWNER.TENANT')}
        </Segment>
        <Segment value="platform" className="h-8 px-3 text-sm" data-testid="regions-owner-platform">
          {t('REGIONS.OWNER.PLATFORM')}
        </Segment>
      </SegmentedGroup>
      <p className="text-xs text-[var(--color-text-secondary)]">
        {t(owner === 'platform' ? 'REGIONS.OWNER.PLATFORM_DESC' : 'REGIONS.OWNER.TENANT_DESC')}
      </p>
    </div>
  );
}

function RegionsListPageForOwner({
  owner,
  canPlatform,
  onOwnerChange,
}: {
  owner: RegionOwner;
  canPlatform: boolean;
  onOwnerChange: (owner: RegionOwner) => void;
}) {
  const { t } = useI18n('settings');
  const [isEnableDialogOpen, setIsEnableDialogOpen] = useState(false);
  const [isCrossAccountDialogOpen, setIsCrossAccountDialogOpen] = useState(false);
  // The factory hook is typed as SatelliteRecord[] but the API returns RegionEntry[]
  const { data: regionsData, isLoading, error } = useRegions();

  const regions = useMemo(() => {
    if (!regionsData) return [];
    return Array.isArray(regionsData) ? (regionsData as unknown as RegionEntry[]) : [];
  }, [regionsData]);

  const hasSatellites = useMemo(() => regions.some((r) => !isPrimary(r)), [regions]);

  return (
    <QueryErrorResetBoundary>
      {({ reset }) => (
        <FeatureErrorBoundary feature="Regions" onReset={reset}>
          <div className="mx-auto max-w-screen-2xl px-6 py-6 space-y-6">
            <Surface variant="panel">
              <Surface.Header>
                <div className="flex items-center justify-between">
                  <div>
                    <h1 className="text-2xl font-semibold text-[var(--color-text)]">
                      {t('REGIONS.TITLE')}
                    </h1>
                    <p className="text-sm text-[var(--color-text-secondary)] mt-1">
                      {t('REGIONS.DESC')}
                    </p>
                  </div>
                  <Button variant="primary" size="sm" onPress={() => setIsEnableDialogOpen(true)}>
                    {t('REGIONS.ENABLE_REGION')}
                  </Button>
                  <Button
                    variant="ghost"
                    size="sm"
                    onPress={() => setIsCrossAccountDialogOpen(true)}
                    data-onboarding="platform-regions-add-account"
                  >
                    {t('REGIONS.CROSS_ACCOUNT.ADD_ACCOUNT')}
                  </Button>
                </div>
              </Surface.Header>
              {canPlatform && (
                <div className="border-b border-[var(--color-border)] px-4 py-3">
                  <OwnerSwitch owner={owner} onChange={onOwnerChange} />
                </div>
              )}
              <Surface.Body className="p-0">
                {isLoading && (
                  <div className="flex items-center justify-center py-24">
                    <Spinner size="lg" label={t('REGIONS.LOADING')} />
                  </div>
                )}

                {error && !isLoading && (
                  <div className="py-12 text-center text-danger">
                    {t('common:ERRORS.LOAD_FAILED')}
                  </div>
                )}

                {!isLoading && !error && !hasSatellites && regions.length <= 1 && <EmptyState />}

                {!isLoading && !error && regions.length > 0 && <RegionsView regions={regions} />}
              </Surface.Body>
            </Surface>

            <EnableRegionDialog
              isOpen={isEnableDialogOpen}
              onClose={() => setIsEnableDialogOpen(false)}
            />

            <CrossAccountOnboardingDialog
              isOpen={isCrossAccountDialogOpen}
              onClose={() => setIsCrossAccountDialogOpen(false)}
            />
          </div>
        </FeatureErrorBoundary>
      )}
    </QueryErrorResetBoundary>
  );
}
