/**
 * Field catalog — the first step of authoring: a reusable typed definition with a
 * capability floor, which blocks then reference by id.
 *
 * A row opens the field's detail: where published versions use it, its display text, and
 * delete while no published version uses it.
 */

import { useCallback, useState } from 'react';
import { motion } from 'framer-motion';
import { Plus } from 'lucide-react';
import { QueryErrorResetBoundary } from '@tanstack/react-query';

import { useI18n } from '@/i18n';
import { logger } from '@/utils/logger';
import { PermissionGate, useSchemaPermissions } from '@/authorization';
import { FeatureErrorBoundary } from '@/shared/components/errors';
import { PageHeader } from '@/shared/components/layout';
import { Button, toast } from '@/shared/components/ui/primitives';

import { schemaErrorMessage, useCreateSchemaField } from './api';
import { CreateFieldDialog } from './components/CreateFieldDialog';
import { FieldDetailDialog } from './components/FieldDetailDialog';
import { FieldsList } from './components/FieldsList';
import type { CreateFieldInput, SchemaField } from './types';

export function FieldsPage() {
  const { t } = useI18n(['schema', 'common']);
  const permissions = useSchemaPermissions();

  // The query lives in `FieldsList` with the filter that shapes it; this only tracks what
  // the grid has loaded, for the heading count.
  const [listState, setListState] = useState<{ loaded: number; hasMore: boolean }>({
    loaded: 0,
    hasMore: false,
  });
  const [showCreate, setShowCreate] = useState(false);
  const [createError, setCreateError] = useState<string | null>(null);
  const [open, setOpen] = useState<SchemaField | null>(null);

  const createMutation = useCreateSchemaField();

  const handleCreate = useCallback(
    (input: CreateFieldInput) => {
      setCreateError(null);
      createMutation.mutate(input, {
        onSuccess: (created) => {
          setShowCreate(false);
          toast.success(t('FIELDS.CREATED', { name: created.displayName || created.fieldId }));
          logger.info('[Schema] Field created from UI', { fieldId: created.fieldId });
        },
        onError: (error) => {
          const message = schemaErrorMessage(error, t('FIELDS.CREATE_FAILED'));
          setCreateError(message);
          toast.error(message);
        },
      });
    },
    [createMutation, t]
  );

  return (
    <QueryErrorResetBoundary>
      {({ reset }) => (
        <FeatureErrorBoundary feature="SchemaFields" onReset={reset}>
          <motion.div
            initial={{ opacity: 0, y: 20 }}
            animate={{ opacity: 1, y: 0 }}
            transition={{ duration: 0.3 }}
            className="space-y-6 p-6"
          >
            <PageHeader
              title={t('FIELDS.TITLE')}
              description={t('FIELDS.DESC')}
              count={listState}
              actions={
                <PermissionGate action="create" subject="Schema">
                  <Button
                    variant="primary"
                    size="sm"
                    onPress={() => setShowCreate(true)}
                    aria-label={t('FIELDS.CREATE_FIELD')}
                  >
                    <Plus className="mr-1 h-4 w-4" aria-hidden="true" />
                    {t('FIELDS.CREATE_FIELD')}
                  </Button>
                </PermissionGate>
              }
            />

            <FieldsList onLoadedChange={setListState} onOpen={setOpen} />
          </motion.div>

          <CreateFieldDialog
            isOpen={showCreate}
            onClose={() => {
              setShowCreate(false);
              setCreateError(null);
            }}
            onSubmit={handleCreate}
            isPending={createMutation.isPending}
            error={createError}
          />

          {open && (
            <FieldDetailDialog
              key={open.fieldId}
              field={open}
              canEdit={permissions.canUpdate && permissions.mayChangeOrigin(open.origin)}
              canDelete={permissions.canDelete && permissions.mayChangeOrigin(open.origin)}
              onClose={() => setOpen(null)}
            />
          )}
        </FeatureErrorBoundary>
      )}
    </QueryErrorResetBoundary>
  );
}
