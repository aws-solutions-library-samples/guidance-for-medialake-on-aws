import { createFileRoute, useNavigate } from '@tanstack/react-router';
import { useState, useCallback, useMemo } from 'react';
import { motion } from 'framer-motion';
import { Building2, Plus, Pencil, Trash2, Power, PowerOff, Ban, ScanFace } from 'lucide-react';
import { useI18n } from '@/i18n';
import { logger } from '@/utils/logger';
import { RequirePermission, PermissionGate, usePermission } from '@/authorization';
import { Button, Spinner, Surface } from '@/shared/components/ui/primitives';
import { DataGrid, useDataGrid, type RowAction } from '@/shared/components/ui/data-grid';
import {
  useTenants,
  useTenant,
  useCreateTenant,
  useUpdateTenant,
  useUpdateTenantLimits,
  useUpdateTenantFeatures,
  useUpdateTenantBranding,
  useDeactivateTenant,
  useSuspendTenant,
  useReactivateTenant,
  useDeleteTenant,
} from '@/features/tenants/api/tenantHooks';
import { TenantCreateModal } from '@/features/config/components/TenantCreateModal';
import { TenantEditModal } from '@/features/config/components/TenantEditModal';
import { TenantDeleteDialog } from '@/features/config/components/TenantDeleteDialog';
import type { Tenant, CreateTenantInput } from '@/features/tenants/types';
import { buildTenantColumns } from './tenants-columns';

export const Route = createFileRoute('/_layout/platform/tenants')({
  component: TenantsPage,
});

function TenantsPage() {
  const { t } = useI18n(['settings', 'common']);
  const navigate = useNavigate();
  const { can } = usePermission();
  const canReadFaceIndexes = can('read', 'PlatformFaceIndex');
  const { data: tenants, isLoading, error } = useTenants();

  const [showCreate, setShowCreate] = useState(false);
  const [editTenant, setEditTenant] = useState<Tenant | null>(null);
  const [deleteTenant, setDeleteTenant] = useState<Tenant | null>(null);

  const createMutation = useCreateTenant();
  const deactivateMutation = useDeactivateTenant();
  const suspendMutation = useSuspendTenant();
  const reactivateMutation = useReactivateTenant();
  const deleteMutation = useDeleteTenant();

  const isToggling =
    deactivateMutation.isPending || reactivateMutation.isPending || suspendMutation.isPending;

  const handleCreate = useCallback(
    (input: CreateTenantInput) => {
      createMutation.mutate(input, {
        onSuccess: (created) => {
          setShowCreate(false);
          logger.info('[TenantsPage] Tenant created', { tenantId: created?.tenantId });
        },
      });
    },
    [createMutation]
  );

  const handleDelete = useCallback(() => {
    if (!deleteTenant) return;
    deleteMutation.mutate(deleteTenant.tenantId, {
      onSuccess: () => {
        setDeleteTenant(null);
        logger.info('[TenantsPage] Tenant deleted', { tenantId: deleteTenant.tenantId });
      },
    });
  }, [deleteTenant, deleteMutation]);

  const columns = useMemo(() => buildTenantColumns(t), [t]);

  const rowActions = useMemo<RowAction<Tenant>[]>(
    () => [
      {
        id: 'edit',
        label: t('common:ACTIONS.EDIT'),
        icon: <Pencil size={16} />,
        onAction: (tenant) => setEditTenant(tenant),
      },
      {
        id: 'face-indexes',
        label: t('FACE_INDEXES.TITLE'),
        icon: <ScanFace size={16} />,
        // Face indexes are a platform-plane capability distinct from tenant management:
        // an operator with `platform.*:manage` but not `platform.faces:read` should not
        // be sent to a page that refuses them.
        isHidden: () => !canReadFaceIndexes,
        onAction: (tenant) =>
          void navigate({
            to: '/platform/tenants/$tenantId/face-indexes',
            params: { tenantId: tenant.tenantId },
          }),
      },
      {
        id: 'deactivate',
        label: t('TENANTS.DEACTIVATE'),
        icon: <PowerOff size={16} />,
        // Active, non-default tenants can be deactivated.
        isHidden: (tenant) => tenant.isDefault || tenant.status !== 'active',
        isDisabled: () => isToggling,
        onAction: (tenant) => deactivateMutation.mutate({ tenantId: tenant.tenantId }),
      },
      {
        id: 'reactivate',
        label: t('TENANTS.REACTIVATE'),
        icon: <Power size={16} />,
        // Inactive/suspended, non-default tenants can be reactivated.
        isHidden: (tenant) => tenant.isDefault || tenant.status === 'active',
        isDisabled: () => isToggling,
        onAction: (tenant) => reactivateMutation.mutate({ tenantId: tenant.tenantId }),
      },
      {
        id: 'suspend',
        label: t('TENANTS.SUSPEND'),
        icon: <Ban size={16} />,
        variant: 'danger',
        // Suspend is an active-only, non-default action.
        isHidden: (tenant) => tenant.isDefault || tenant.status !== 'active',
        isDisabled: () => isToggling,
        onAction: (tenant) => suspendMutation.mutate({ tenantId: tenant.tenantId }),
      },
      {
        id: 'delete',
        label: t('TENANTS.DELETE_TENANT'),
        icon: <Trash2 size={16} />,
        variant: 'danger',
        // Delete requires the tenant to be dormant first (inactive or suspended).
        isHidden: (tenant) =>
          tenant.isDefault || !(tenant.status === 'inactive' || tenant.status === 'suspended'),
        onAction: (tenant) => setDeleteTenant(tenant),
      },
    ],
    [
      t,
      isToggling,
      deactivateMutation,
      reactivateMutation,
      suspendMutation,
      canReadFaceIndexes,
      navigate,
    ]
  );

  const grid = useDataGrid<Tenant>({
    gridId: 'platform.tenants',
    columns,
    getRowId: (tenant) => tenant.tenantId,
    data: tenants ?? [],
    rowActions,
    rowActionsVariant: 'menu',
    'aria-label': t('TENANTS.TITLE'),
  });

  return (
    <RequirePermission action="manage" subject="Platform">
      <motion.div
        initial={{ opacity: 0, y: 20 }}
        animate={{ opacity: 1, y: 0 }}
        transition={{ duration: 0.3 }}
        className="space-y-6 p-6"
      >
        {/* Header */}
        <div className="flex items-center justify-between">
          <div>
            <h1 className="text-2xl font-bold text-text">{t('TENANTS.TITLE')}</h1>
            <p className="text-text-secondary mt-1">{t('TENANTS.DESC')}</p>
          </div>
          <PermissionGate action="manage" subject="Platform">
            <Button
              variant="primary"
              size="sm"
              onPress={() => setShowCreate(true)}
              aria-label={t('TENANTS.ADD_TENANT')}
              data-onboarding="platform-tenants-new"
            >
              <Plus className="w-4 h-4 mr-1.5" />
              {t('TENANTS.ADD_TENANT')}
            </Button>
          </PermissionGate>
        </div>

        {/* Tenant table */}
        {isLoading ? (
          <div className="flex items-center justify-center py-24">
            <Spinner size="lg" />
          </div>
        ) : error ? (
          <div className="py-12 text-center text-danger">{t('common:ERRORS.LOAD_FAILED')}</div>
        ) : !tenants?.length ? (
          <div className="py-16 text-center">
            <Building2 className="w-12 h-12 text-text-secondary mx-auto mb-3 opacity-50" />
            <p className="text-text-secondary">{t('TENANTS.NO_TENANTS')}</p>
          </div>
        ) : (
          <Surface variant="card">
            <DataGrid controller={grid} />
          </Surface>
        )}

        {/* Modals */}
        <TenantCreateModal
          isOpen={showCreate}
          onClose={() => setShowCreate(false)}
          onSubmit={handleCreate}
          isPending={createMutation.isPending}
        />

        {editTenant && (
          <EditTenantWrapper tenant={editTenant} onClose={() => setEditTenant(null)} />
        )}

        {deleteTenant && (
          <TenantDeleteDialog
            isOpen={!!deleteTenant}
            onClose={() => setDeleteTenant(null)}
            onConfirm={handleDelete}
            tenantName={deleteTenant.name}
            tenantId={deleteTenant.tenantId}
            isPending={deleteMutation.isPending}
          />
        )}
      </motion.div>
    </RequirePermission>
  );
}

// Edit wrapper — fetches full tenant detail (limits/features) for the modal.

interface EditTenantWrapperProps {
  tenant: Tenant;
  onClose: () => void;
}

function EditTenantWrapper({ tenant, onClose }: EditTenantWrapperProps) {
  // The tenant LIST endpoint returns a compact summary WITHOUT limits/features
  // (TenantSummary), so fetch the FULL tenant detail (GET /tenants/{id}) for the
  // modal, falling back to the summary row while it loads.
  const { data: fullTenant } = useTenant(tenant.tenantId);
  const editTenant = fullTenant ?? tenant;

  const updateName = useUpdateTenant(tenant.tenantId);
  const updateLimits = useUpdateTenantLimits(tenant.tenantId);
  const updateFeatures = useUpdateTenantFeatures(tenant.tenantId);
  const updateBranding = useUpdateTenantBranding(tenant.tenantId);

  const isPending =
    updateName.isPending ||
    updateLimits.isPending ||
    updateFeatures.isPending ||
    updateBranding.isPending;

  return (
    <TenantEditModal
      isOpen
      onClose={onClose}
      tenant={editTenant}
      onUpdateName={(name) => updateName.mutate({ name })}
      onUpdateLimits={(limits) => updateLimits.mutate(limits)}
      onUpdateFeatures={(features) => updateFeatures.mutate(features)}
      onUpdateBranding={(branding) => updateBranding.mutate(branding)}
      isPending={isPending}
    />
  );
}
