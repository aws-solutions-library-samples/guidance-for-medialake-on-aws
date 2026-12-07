/**
 * SearchProfileSelector — choose the search profile a query runs under.
 *
 * A profile is the LENS: it decides what is searchable, which kinds come back, which
 * facets and sorts exist, and whether overlapping segments merge. `profileId` was
 * already plumbed through the API layer and nothing ever passed it, so every user was
 * silently pinned to the tenant default with no way to see or change it.
 *
 * Only rendered when there is a real choice to make (more than one selectable profile).
 * A single-item picker is a control that cannot do anything, and the list is already
 * permission-filtered server-side — an unauthorized profile is ABSENT rather than
 * disabled, because a disabled entry still discloses that it exists.
 */

import { memo } from 'react';
import { AlertTriangle, Check, Layers } from 'lucide-react';
import { useI18n } from '@/i18n';
import { Button, Menu, MenuItem, MenuSeparator } from '@/shared/components/ui/primitives';
import type { SelectableSearchProfile } from '../types';

/** The menu key meaning "stop pinning, follow the tenant default". */
const DEFAULT_KEY = '__tenant_default__';

export interface SearchProfileSelectorProps {
  profiles?: SelectableSearchProfile[];
  /** `null` when following the tenant default. */
  selectedProfileId: string | null;
  onChange: (profileId: string | null) => void;
  className?: string;
}

export const SearchProfileSelector = memo(function SearchProfileSelector({
  profiles,
  selectedProfileId,
  onChange,
  className,
}: SearchProfileSelectorProps) {
  const { t } = useI18n(['search']);

  // Nothing to choose between: one profile, or the list has not loaded. Rendering a
  // picker here would imply the search could be run some other way.
  if (!profiles || profiles.length < 2) return null;

  const selected = selectedProfileId
    ? profiles.find((p) => p.profileId === selectedProfileId)
    : undefined;
  const label = selected?.name ?? t('PROFILE.TENANT_DEFAULT');

  return (
    <Menu
      aria-label={t('PROFILE.LABEL')}
      onAction={(key) => onChange(String(key) === DEFAULT_KEY ? null : String(key))}
      menuChildren={[
        // The wrapper Menu exposes no selection API (same as the sort menu), so the
        // current choice is marked with an explicit check rather than RAC's
        // `selectedKeys` — a menu that cannot show what is active makes the trigger
        // label the only evidence.
        <MenuItem key={DEFAULT_KEY} id={DEFAULT_KEY}>
          <span className="flex items-center gap-1.5">
            {selectedProfileId === null && <Check size={12} aria-hidden="true" />}
            {t('PROFILE.TENANT_DEFAULT')}
          </span>
        </MenuItem>,
        <MenuSeparator key="sep" />,
        ...profiles.map((profile) => (
          <MenuItem key={profile.profileId} id={profile.profileId}>
            <span className="flex items-center gap-1.5">
              {selectedProfileId === profile.profileId && <Check size={12} aria-hidden="true" />}
              {profile.name}
              {/* Published-but-degraded is surfaced in the picker, not only after
                  searching: choosing a lens that cannot do what it claims should be
                  visible at the moment of choosing it. */}
              {profile.degraded && (
                <AlertTriangle
                  size={12}
                  aria-label={t('PROFILE.DEGRADED')}
                  className="text-status-warning-text"
                />
              )}
            </span>
          </MenuItem>
        )),
      ]}
    >
      <Button
        variant="outline"
        size="sm"
        className={className}
        data-testid="search-profile-trigger"
        data-onboarding="search-profile"
      >
        <Layers size={14} aria-hidden="true" className="mr-1.5" />
        {label}
        {selected?.degraded && (
          <AlertTriangle
            size={12}
            aria-label={t('PROFILE.DEGRADED')}
            className="ml-1.5 text-status-warning-text"
          />
        )}
      </Button>
    </Menu>
  );
});
