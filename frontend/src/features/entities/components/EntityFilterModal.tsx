import { Checkbox, CheckboxGroup, Separator, Slider, Dialog, Button } from '@/config/design-system';
import { clsx } from 'clsx';
import {
  Filter,
  Box,
  Signal,
  Sparkles,
  User,
  Cpu,
  File,
  Check,
  ScanFace,
  ShieldCheck,
  GitMerge,
} from 'lucide-react';
import { DynamicIcon } from '@/shared/utils/iconMap';
import { useState, useEffect } from 'react';
import { useEntitiesActions, useIsFilterModalOpen, useEntityFilters } from '../store';
import { useEntityTypes } from '../api';
import { EntityFieldFilters } from './EntityFieldFilters';
import {
  IDENTITY_KINDS,
  IDENTITY_LIFECYCLE_STATES,
  IDENTITY_VERIFICATION_STATES,
  type EntityOrigin,
  type IdentityKind,
  type IdentityLifecycleState,
  type IdentityVerificationState,
} from '../types';
import { useI18n } from '@/i18n';

export function EntityFilterModal() {
  const { t } = useI18n(['entities', 'common']);
  const isOpen = useIsFilterModalOpen();
  const filters = useEntityFilters();
  const { closeFilterModal, applyFilters, resetFilters } = useEntitiesActions();
  // The type list comes from the live catalog, not a hardcoded table. The table
  // it replaces also carried a `count` per type, rendered as a badge — those
  // numbers were fixtures (5/5/4/3/3) that never moved, and the catalog endpoint
  // has no count to put there. A type's `origin` is real and more useful, so
  // that is what the badge shows now.
  const { data: entityTypes = [] } = useEntityTypes();

  // Local state for form
  const [localFilters, setLocalFilters] = useState(filters);

  // Sync local state when modal opens
  useEffect(() => {
    if (isOpen) {
      // eslint-disable-next-line react-hooks/set-state-in-effect -- Intentional: syncing local form state with store when modal opens
      setLocalFilters(filters);
    }
  }, [isOpen, filters]);

  const handleApply = () => {
    // Replace, not merge: the panel already cleared field filters when its own type
    // selection changed, so any fields it holds were chosen for that selection.
    applyFilters(localFilters);
    closeFilterModal();
  };

  const handleReset = () => {
    resetFilters();
    closeFilterModal();
  };

  const handleEntityTypeChange = (values: string[]) => {
    setLocalFilters((prev) => {
      const same =
        prev.entityTypes.length === values.length &&
        prev.entityTypes.every((type) => values.includes(type));
      // A field belongs to one type: a new type selection starts with no field filters.
      return { ...prev, entityTypes: values, fields: same ? prev.fields : {} };
    });
  };

  const handleFieldsChange = (fields: Record<string, string[]>) => {
    setLocalFilters((prev) => ({ ...prev, fields }));
  };

  const handleStatusChange = (values: string[]) => {
    setLocalFilters((prev) => ({
      ...prev,
      status: values as ('active' | 'inactive' | 'deprecated')[],
    }));
  };

  const handleOriginChange = (values: string[]) => {
    setLocalFilters((prev) => ({
      ...prev,
      origin: values as EntityOrigin[],
    }));
  };

  const handleIdentityKindChange = (values: string[]) => {
    setLocalFilters((prev) => ({
      ...prev,
      identityKinds: values as IdentityKind[],
    }));
  };

  const handleVerificationChange = (values: string[]) => {
    setLocalFilters((prev) => ({
      ...prev,
      verificationStates: values as IdentityVerificationState[],
    }));
  };

  const handleLifecycleChange = (values: string[]) => {
    setLocalFilters((prev) => ({
      ...prev,
      lifecycleStates: values as IdentityLifecycleState[],
    }));
  };

  const handleAssetCountChange = (value: number | number[]) => {
    if (Array.isArray(value)) {
      setLocalFilters((prev) => ({
        ...prev,
        minAssetCount: value[0],
        maxAssetCount: value[1],
      }));
    }
  };

  return (
    <Dialog isOpen={isOpen} onClose={closeFilterModal} size="lg">
      <div className="flex flex-col gap-1 mb-4">
        <div className="flex items-center gap-2">
          <Filter className="w-5 h-5 text-primary" />
          <h2 className="text-xl font-semibold text-text">{t('FILTER.TITLE')}</h2>
        </div>
        <p className="text-sm text-text-secondary font-normal">{t('FILTER.DESCRIPTION')}</p>
      </div>

      <div className="space-y-6 overflow-y-auto">
        {/* Entity Types */}
        <div className="space-y-3">
          <h3 className="text-sm font-semibold text-text flex items-center gap-2">
            <Box className="w-4 h-4" />
            {t('FILTER.ENTITY_TYPES')}
          </h3>
          <CheckboxGroup
            value={localFilters.entityTypes}
            onChange={handleEntityTypeChange}
            className="gap-2"
          >
            {entityTypes.map((type) => (
              <Checkbox
                key={type.id}
                value={type.id}
                className={clsx(
                  'inline-flex max-w-full w-full m-0',
                  // surface-variant hover — hover:bg-surface-bg stacked a
                  // second glass tint inside the modal.
                  'hover:bg-surface-variant items-center justify-start',
                  'cursor-pointer rounded-lg gap-2 p-3 border-2 border-transparent',
                  'data-[selected=true]:border-primary/50 data-[selected=true]:bg-primary/5',
                  '[&_[data-slot=label]]:w-full'
                )}
              >
                <div className="flex items-center gap-3 w-full">
                  <div
                    className={clsx(
                      'flex items-center justify-center w-8 h-8 rounded-lg',
                      'bg-primary/10'
                    )}
                  >
                    <DynamicIcon icon={type.icon} className="w-4 h-4 text-primary" />
                  </div>
                  <div className="flex-1">
                    <p className="text-sm font-medium text-text">{type.pluralDisplayName}</p>
                    <p className="text-xs text-text-secondary">{type.displayName}</p>
                  </div>
                  <span className="text-xs text-text-secondary bg-surface-raised-bg px-2 py-0.5 rounded-full">
                    {type.origin === 'system' ? t('ORIGIN.SYSTEM') : t('ORIGIN.TENANT')}
                  </span>
                </div>
              </Checkbox>
            ))}
          </CheckboxGroup>
          {entityTypes.length === 0 && (
            <p className="text-xs text-text-secondary">{t('TYPES.NONE_AVAILABLE')}</p>
          )}
        </div>

        <Separator className="bg-surface-border" />

        {/* The selected type's own metadata fields, filtered by the server. */}
        <EntityFieldFilters
          entityTypes={localFilters.entityTypes}
          value={localFilters.fields}
          onChange={handleFieldsChange}
          lifecycleStates={localFilters.lifecycleStates}
        />

        <Separator className="bg-surface-border" />

        {/* Status Filter */}
        <div className="space-y-3">
          <h3 className="text-sm font-semibold text-text flex items-center gap-2">
            <Signal className="w-4 h-4" />
            {t('LABELS.STATUS')}
          </h3>
          <CheckboxGroup
            value={localFilters.status}
            onChange={handleStatusChange}
            className="gap-3 flex flex-row"
          >
            <Checkbox value="active">
              <div className="flex items-center gap-2">
                <span className="w-2 h-2 rounded-full bg-success" />
                <span className="text-sm">{t('STATUS.ACTIVE')}</span>
              </div>
            </Checkbox>
            <Checkbox value="inactive">
              <div className="flex items-center gap-2">
                <span className="w-2 h-2 rounded-full bg-warning" />
                <span className="text-sm">{t('STATUS.INACTIVE')}</span>
              </div>
            </Checkbox>
            <Checkbox value="deprecated">
              <div className="flex items-center gap-2">
                <span className="w-2 h-2 rounded-full bg-danger" />
                <span className="text-sm">{t('FILTER.DEPRECATED')}</span>
              </div>
            </Checkbox>
          </CheckboxGroup>
        </div>

        <Separator className="bg-surface-border" />

        {/* Origin Filter */}
        <div className="space-y-3">
          <h3 className="text-sm font-semibold text-text flex items-center gap-2">
            <Sparkles className="w-4 h-4" />
            {t('FILTER.ORIGIN')}
          </h3>
          <CheckboxGroup
            value={localFilters.origin}
            onChange={handleOriginChange}
            className="gap-3 flex flex-row"
          >
            <Checkbox value="manual">
              <div className="flex items-center gap-2">
                <User className="w-3.5 h-3.5 text-text-secondary" />
                <span className="text-sm">{t('FILTER.MANUAL')}</span>
              </div>
            </Checkbox>
            <Checkbox value="workflow">
              <div className="flex items-center gap-2">
                <Cpu className="w-3.5 h-3.5 text-text-secondary" />
                <span className="text-sm">{t('DETAIL.AI_GENERATED')}</span>
              </div>
            </Checkbox>
          </CheckboxGroup>
        </div>

        <Separator className="bg-surface-border" />

        {/*
          Identity facets. Shown for every entity type
          rather than only when a person type is selected: an entity with no
          identity model simply matches nothing on these axes, and hiding the
          controls behind a type selection would make the person case feel like a
          different screen.
        */}
        <div className="space-y-3">
          <h3 className="text-sm font-semibold text-text flex items-center gap-2">
            <ScanFace className="w-4 h-4" />
            {t('FILTER.IDENTITY_KIND')}
          </h3>
          <CheckboxGroup
            value={localFilters.identityKinds}
            onChange={handleIdentityKindChange}
            className="gap-3 flex flex-row flex-wrap"
          >
            {IDENTITY_KINDS.map((kind) => (
              <Checkbox key={kind} value={kind}>
                <span className="text-sm">{t(`IDENTITY.KIND.${kind.toUpperCase()}`)}</span>
              </Checkbox>
            ))}
          </CheckboxGroup>
        </div>

        <Separator className="bg-surface-border" />

        <div className="space-y-3">
          <h3 className="text-sm font-semibold text-text flex items-center gap-2">
            <ShieldCheck className="w-4 h-4" />
            {t('FILTER.VERIFICATION')}
          </h3>
          <CheckboxGroup
            value={localFilters.verificationStates}
            onChange={handleVerificationChange}
            className="gap-3 flex flex-row flex-wrap"
          >
            {IDENTITY_VERIFICATION_STATES.map((state) => (
              <Checkbox key={state} value={state}>
                <span className="text-sm">{t(`IDENTITY.VERIFICATION.${state.toUpperCase()}`)}</span>
              </Checkbox>
            ))}
          </CheckboxGroup>
        </div>

        <Separator className="bg-surface-border" />

        <div className="space-y-3">
          <h3 className="text-sm font-semibold text-text flex items-center gap-2">
            <GitMerge className="w-4 h-4" />
            {t('FILTER.LIFECYCLE')}
          </h3>
          <p className="text-xs text-text-secondary">{t('FILTER.LIFECYCLE_HINT')}</p>
          <CheckboxGroup
            value={localFilters.lifecycleStates}
            onChange={handleLifecycleChange}
            className="gap-3 flex flex-row flex-wrap"
          >
            {IDENTITY_LIFECYCLE_STATES.map((state) => (
              <Checkbox key={state} value={state}>
                <span className="text-sm">{t(`IDENTITY.LIFECYCLE.${state.toUpperCase()}`)}</span>
              </Checkbox>
            ))}
          </CheckboxGroup>
        </div>

        <Separator className="bg-surface-border" />

        {/* Asset Count Range */}
        <div className="space-y-4">
          <h3 className="text-sm font-semibold text-text flex items-center gap-2">
            <File className="w-4 h-4" />
            {t('FILTER.LINKED_ASSETS')}
          </h3>
          <Slider
            step={1}
            minValue={0}
            maxValue={100}
            value={[localFilters.minAssetCount ?? 0, localFilters.maxAssetCount ?? 100]}
            onChange={handleAssetCountChange}
            className="max-w-full gap-3"
            aria-label={t('FILTER.ASSET_COUNT_RANGE')}
          />
          <div className="flex justify-between text-xs text-text-secondary">
            <span>
              {t('FILTER.MIN')} {localFilters.minAssetCount ?? 0}
            </span>
            <span>
              {t('FILTER.MAX')} {localFilters.maxAssetCount ?? 100}+
            </span>
          </div>
        </div>
      </div>

      <div className="flex justify-end gap-2 pt-6">
        <Button variant="ghost" className="bg-surface-raised-bg" onPress={handleReset}>
          {t('FILTER.RESET_ALL')}
        </Button>
        <Button variant="ghost" onPress={closeFilterModal}>
          {t('ACTIONS.CANCEL')}
        </Button>
        <Button variant="primary" onPress={handleApply}>
          <Check className="w-4 h-4" />
          {t('FILTER.APPLY')}
        </Button>
      </div>
    </Dialog>
  );
}
