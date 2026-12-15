/**
 * IntegrationPickerField
 *
 * A ComboBox-style picker for selecting integrations. Accepts a `type` prop
 * to filter integrations by IntegrationType, and optional `provider` /
 * `authMethods` props that narrow the list to integrations the deploy will
 * accept for a node field. Displays health status Badge
 * for each integration in the dropdown. Includes a "Create New Integration"
 * footer action that opens CreateIntegrationDialog (prefilled with the field's
 * type, provider and auth method) and auto-selects the
 * newly created integration.
 */

import { bandLabelKey, resolveBand } from '@/shared/types/health';
import { useState, useMemo, useCallback, useRef, useEffect } from 'react';
import { useI18n } from '@/i18n';
import { isEligible } from './integrationEligibility';
import { Input, Badge, Spinner } from '@/shared/components/ui/primitives';
import { Plus } from 'lucide-react';
import { useIntegrations } from '@/features/integrations/api';
import type { IntegrationType, HealthStatusLevel } from '@/features/integrations/types';
import { CreateIntegrationDialog } from './CreateIntegrationDialog';
import { IntegrationSignInState } from './IntegrationSignInState';
import { surfaceClasses } from '@/config/surface';
import { clsx } from 'clsx';
import type { BadgeVariant } from '@/shared/components/ui/primitives/Badge';

// Types

export interface IntegrationPickerFieldProps {
  type?: IntegrationType;
  /**
   * List only integrations for this provider, plus those with no provider (which
   * the deploy accepts). Also prefills the provider of "Create new".
   */
  provider?: string | null;
  /**
   * List only integrations using one of these auth methods. The first one is
   * preselected in "Create new" (default `api_key`).
   */
  authMethods?: readonly string[] | null;
  /** The node type binding it (the deploy checks integrations' node-type lists). */
  nodeType?: string | null;
  /** Node-type-scoped field: only integrations classified for `nodeType`. */
  requireNodeType?: boolean;
  /** Provider page where a key can be obtained; linked from "Create new". */
  helpUrl?: string | null;
  value: string | null;
  onSelect: (integrationId: string) => void;
  label?: string;
  isRequired?: boolean;
  /** Shows the bound integration without letting it change (a fixed setting). */
  isDisabled?: boolean;
}

// Helpers

function getHealthVariant(status: HealthStatusLevel): BadgeVariant {
  switch (status) {
    case 'healthy':
      return 'success';
    case 'degraded':
      return 'warning';
    case 'error':
      return 'danger';
    default:
      return 'default';
  }
}

// Component

export function IntegrationPickerField({
  type,
  provider,
  authMethods,
  nodeType,
  requireNodeType = false,
  helpUrl,
  value,
  onSelect,
  label,
  isRequired,
  isDisabled = false,
}: IntegrationPickerFieldProps) {
  const { t } = useI18n(['integrations', 'common']);
  const [search, setSearch] = useState('');
  const [isOpen, setIsOpen] = useState(false);
  const [createDialogOpen, setCreateDialogOpen] = useState(false);
  const containerRef = useRef<HTMLDivElement>(null);
  const requiredProvider = provider?.trim() ?? '';

  const filters = useMemo(() => (type ? { type } : undefined), [type]);
  const { data: integrations, isLoading } = useIntegrations(filters);

  // Flatten paginated data
  const items = useMemo(() => {
    if (!integrations) return [];
    if (Array.isArray(integrations)) return integrations;
    if ('data' in integrations && Array.isArray((integrations as { data: unknown[] }).data)) {
      return (
        integrations as {
          data: {
            integrationId: string;
            name: string;
            displayName?: string;
            provider?: string | null;
            authMethod?: string | null;
            nodeTypes?: string[] | null;
            health: { status: HealthStatusLevel };
          }[];
        }
      ).data;
    }
    return [];
  }, [integrations]);

  // Provider/auth filtering is client-side: the list endpoint filters by type
  // only, and a tenant's integrations fit in one response.
  const filtered = useMemo(() => {
    const eligible = items.filter((item) =>
      isEligible(item, requiredProvider, authMethods, nodeType, requireNodeType)
    );
    if (!search.trim()) return eligible;
    const q = search.toLowerCase();
    return eligible.filter(
      (item) =>
        item.name.toLowerCase().includes(q) ||
        (item.displayName && item.displayName.toLowerCase().includes(q))
    );
  }, [items, search, requiredProvider, authMethods, nodeType, requireNodeType]);

  // Looked up in ALL fetched items, not just eligible ones, so an existing
  // binding still shows its name rather than rendering as unset.
  const selectedItem = useMemo(
    () => items.find((item) => item.integrationId === value),
    [items, value]
  );

  // Close dropdown on outside click
  useEffect(() => {
    function handleClickOutside(e: MouseEvent) {
      if (containerRef.current && !containerRef.current.contains(e.target as Node)) {
        setIsOpen(false);
      }
    }
    if (isOpen) {
      document.addEventListener('mousedown', handleClickOutside);
      return () => document.removeEventListener('mousedown', handleClickOutside);
    }
  }, [isOpen]);

  const handleSelect = useCallback(
    (integrationId: string) => {
      onSelect(integrationId);
      setIsOpen(false);
      setSearch('');
    },
    [onSelect]
  );

  const handleCreated = useCallback(
    (integrationId: string) => {
      if (integrationId) {
        onSelect(integrationId);
      }
      setCreateDialogOpen(false);
      setIsOpen(false);
      setSearch('');
    },
    [onSelect]
  );

  const handleInputFocus = useCallback(() => {
    if (!isDisabled) setIsOpen(true);
  }, [isDisabled]);

  const handleKeyDown = useCallback((e: React.KeyboardEvent<HTMLInputElement>) => {
    if (e.key === 'Escape') {
      setIsOpen(false);
    }
  }, []);

  const displayLabel = label ?? t('PICKER.LABEL');

  return (
    <div ref={containerRef} className="relative">
      <Input
        label={isRequired ? `${displayLabel} *` : displayLabel}
        placeholder={t('PICKER.PLACEHOLDER')}
        value={isOpen ? search : selectedItem?.displayName || selectedItem?.name || ''}
        onChange={(v) => {
          setSearch(v);
          if (!isOpen) setIsOpen(true);
        }}
        onKeyDown={handleKeyDown}
        autoFocus={false}
        isDisabled={isDisabled}
      />
      {/* Clickable overlay to open dropdown when not focused */}
      {!isOpen && !isDisabled && (
        <button
          type="button"
          className="absolute inset-0 top-6 cursor-pointer"
          onClick={handleInputFocus}
          aria-label={displayLabel}
          tabIndex={-1}
        />
      )}

      {/* Dropdown */}
      {isOpen && (
        <div
          className={clsx(
            surfaceClasses('dropdown'),
            'absolute z-50 mt-1 w-full rounded-xl p-1 max-h-60 overflow-auto'
          )}
        >
          {isLoading && (
            <div className="flex items-center justify-center py-4">
              <Spinner size="sm" />
              <span className="ml-2 text-sm text-[var(--color-text-secondary)]">
                {t('PICKER.LOADING')}
              </span>
            </div>
          )}

          {!isLoading && filtered.length === 0 && (
            <p className="px-3 py-2 text-sm text-[var(--color-text-secondary)]">
              {t('PICKER.NO_RESULTS')}
            </p>
          )}

          {!isLoading &&
            filtered.map((item) => (
              <button
                key={item.integrationId}
                type="button"
                className={clsx(
                  'flex items-center justify-between w-full px-3 py-2 text-sm rounded-lg',
                  'cursor-pointer outline-none text-left',
                  'text-[var(--color-text)] transition-colors duration-150',
                  'hover:bg-[var(--surface-bg-hover)]',
                  item.integrationId === value && 'bg-[var(--color-primary)]/10 font-medium'
                )}
                onClick={() => handleSelect(item.integrationId)}
              >
                <span className="truncate">{item.displayName || item.name}</span>
                <Badge variant={getHealthVariant(item.health.status)}>
                  {t(`common:HEALTH.BAND.${bandLabelKey(resolveBand(item.health.status))}`)}
                </Badge>
              </button>
            ))}

          {/* Create new footer action */}
          <div className="border-t border-[var(--surface-border)] mt-1 pt-1">
            <button
              type="button"
              className={clsx(
                'flex items-center gap-2 w-full px-3 py-2 text-sm rounded-lg',
                'cursor-pointer outline-none',
                'text-[var(--color-primary)] font-medium',
                'hover:bg-[var(--surface-bg-hover)]',
                'transition-colors duration-150'
              )}
              onClick={() => setCreateDialogOpen(true)}
            >
              <Plus className="w-4 h-4" />
              {t('PICKER.CREATE_NEW')}
            </button>
          </div>
        </div>
      )}

      {/* An integration that signs in through its provider says whether it has. */}
      {value && selectedItem?.authMethod === 'oauth2_authorization_code' && (
        <IntegrationSignInState integrationId={value} />
      )}

      <CreateIntegrationDialog
        isOpen={createDialogOpen}
        onClose={() => setCreateDialogOpen(false)}
        onCreated={handleCreated}
        defaultType={type}
        defaultProvider={requiredProvider || undefined}
        defaultAuthMethod={authMethods?.[0] ?? 'api_key'}
        helpUrl={helpUrl}
      />
    </div>
  );
}
