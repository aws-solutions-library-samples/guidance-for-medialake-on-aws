/**
 * FaceIndexesPage — one tenant's face indexes, for a platform administrator.
 *
 * Read is gated by the route (`read PlatformFaceIndex`); every write affordance here is
 * additionally gated on `manage PlatformFaceIndex` and on the deployment's enrollment
 * flag. When `faces.enrollment_enabled` is off, CREATE is absent and a notice says why —
 * but list, edit and erase remain, because erasure is exactly the thing an operator
 * needs after switching enrollment off.
 */

import { useCallback, useMemo, useState } from 'react';
import { Link } from '@tanstack/react-router';
import { motion } from 'framer-motion';
import { ArrowLeft, Pencil, Plus, ScanFace, Trash2 } from 'lucide-react';
import { useI18n } from '@/i18n';
import { PermissionGate, usePermission } from '@/authorization';
import { Button, Spinner, Surface } from '@/shared/components/ui/primitives';
import { DataGrid, useDataGrid, type RowAction } from '@/shared/components/ui/data-grid';
import { useEntityTypes } from '@/features/entities/api';
import { useTenant } from '@/features/tenants/api/tenantHooks';
import { useFaceIndexes } from '../api';
import type { FaceIndex } from '../types';
import { buildFaceIndexColumns } from './face-index-columns';
import { CreateFaceIndexDialog } from './CreateFaceIndexDialog';
import { EditFaceIndexDialog } from './EditFaceIndexDialog';
import { EraseFaceIndexDialog } from './EraseFaceIndexDialog';

interface FaceIndexesPageProps {
  tenantId: string;
}

export function FaceIndexesPage({ tenantId }: FaceIndexesPageProps) {
  const { t } = useI18n(['settings', 'common']);
  const { can } = usePermission();
  const canManage = can('manage', 'PlatformFaceIndex');

  const { data, isLoading, error } = useFaceIndexes(tenantId);
  const { data: tenant } = useTenant(tenantId);
  const { data: entityTypes } = useEntityTypes();

  const [showCreate, setShowCreate] = useState(false);
  const [editIndex, setEditIndex] = useState<FaceIndex | null>(null);
  const [eraseIndex, setEraseIndex] = useState<FaceIndex | null>(null);

  const indexes = data?.items ?? [];
  const enrollmentOff = data?.enrollmentEnabled === false;
  const atCap = data ? data.customIndexCount >= data.maxCustomIndexes : false;

  const typeLabel = useCallback(
    (typeId: string) => entityTypes?.find((type) => type.id === typeId)?.displayName ?? typeId,
    [entityTypes]
  );

  const columns = useMemo(() => buildFaceIndexColumns(t, typeLabel), [t, typeLabel]);

  const rowActions = useMemo<RowAction<FaceIndex>[]>(
    () => [
      {
        id: 'edit',
        label: t('common:ACTIONS.EDIT'),
        icon: <Pencil size={16} />,
        // The default index has no routes to edit and no name worth changing; and a row
        // mid-erasure is being deleted.
        isHidden: (index) => !canManage || index.status === 'erasing',
        onAction: (index) => setEditIndex(index),
      },
      {
        id: 'erase',
        label: t('FACE_INDEXES.ERASE'),
        icon: <Trash2 size={16} />,
        variant: 'danger',
        // The default index is erased only with the tenant, never on its own.
        isHidden: (index) => !canManage || index.isDefault,
        onAction: (index) => setEraseIndex(index),
      },
    ],
    [t, canManage]
  );

  const grid = useDataGrid<FaceIndex>({
    gridId: 'platform.face-indexes',
    columns,
    getRowId: (index) => index.indexSlug,
    data: indexes,
    rowActions,
    rowActionsVariant: 'menu',
    'aria-label': t('FACE_INDEXES.TITLE'),
  });

  return (
    <motion.div
      initial={{ opacity: 0, y: 20 }}
      animate={{ opacity: 1, y: 0 }}
      transition={{ duration: 0.3 }}
      className="space-y-6 p-6"
    >
      <div className="flex items-center justify-between gap-4">
        <div className="min-w-0">
          <Link
            to="/platform/tenants"
            className="inline-flex items-center gap-1 text-xs text-text-secondary hover:text-text mb-2"
          >
            <ArrowLeft className="w-3.5 h-3.5" aria-hidden="true" />
            {t('FACE_INDEXES.BACK_TO_TENANTS')}
          </Link>
          <h1 className="text-2xl font-bold text-text">{t('FACE_INDEXES.TITLE')}</h1>
          <p className="text-text-secondary mt-1">
            {t('FACE_INDEXES.DESC_FOR_TENANT', { tenant: tenant?.name ?? tenantId })}
          </p>
        </div>
        {!enrollmentOff && data ? (
          <PermissionGate action="manage" subject="PlatformFaceIndex">
            <Button
              variant="primary"
              size="sm"
              onPress={() => setShowCreate(true)}
              isDisabled={atCap}
              aria-label={t('FACE_INDEXES.CREATE')}
              data-testid="face-index-create-btn"
            >
              <Plus className="w-4 h-4 mr-1.5" aria-hidden="true" />
              {t('FACE_INDEXES.CREATE')}
            </Button>
          </PermissionGate>
        ) : null}
      </div>

      {enrollmentOff ? (
        <Surface variant="card" className="p-4" data-testid="face-index-enrollment-off">
          <p className="text-sm text-text-secondary">{t('FACE_INDEXES.ENROLLMENT_OFF')}</p>
        </Surface>
      ) : null}

      {data && !enrollmentOff ? (
        <p className="text-xs text-text-secondary">
          {t('FACE_INDEXES.CAPACITY', {
            count: data.customIndexCount,
            max: data.maxCustomIndexes,
          })}
          {atCap ? ` ${t('FACE_INDEXES.AT_CAP')}` : ''}
        </p>
      ) : null}

      {isLoading ? (
        <div className="flex items-center justify-center py-24">
          <Spinner size="lg" />
        </div>
      ) : error ? (
        <div className="py-12 text-center text-danger">{t('common:ERRORS.LOAD_FAILED')}</div>
      ) : indexes.length === 0 ? (
        <div className="py-16 text-center">
          <ScanFace
            className="w-12 h-12 text-text-secondary mx-auto mb-3 opacity-50"
            aria-hidden="true"
          />
          <p className="text-text-secondary">{t('FACE_INDEXES.EMPTY')}</p>
        </div>
      ) : (
        <Surface variant="card">
          <DataGrid controller={grid} />
        </Surface>
      )}

      <CreateFaceIndexDialog
        tenantId={tenantId}
        isOpen={showCreate}
        onClose={() => setShowCreate(false)}
        indexes={indexes}
      />

      {editIndex ? (
        <EditFaceIndexDialog
          key={editIndex.indexSlug}
          tenantId={tenantId}
          index={editIndex}
          indexes={indexes}
          onClose={() => setEditIndex(null)}
        />
      ) : null}

      {eraseIndex ? (
        <EraseFaceIndexDialog
          key={eraseIndex.indexSlug}
          tenantId={tenantId}
          index={eraseIndex}
          onClose={() => setEraseIndex(null)}
        />
      ) : null}
    </motion.div>
  );
}
