/**
 * Collection types admin: the list of the tenant's types with create, edit and delete.
 * The system type is listed but read-only. A delete the API refuses because collections still
 * use the type says so (`COLLECTION_TYPE_IN_USE`). Write buttons follow the caller's
 * `collection-types` capabilities; the API enforces them again.
 */

import { useState } from 'react';
import { Lock, Pencil, Plus, Trash2 } from 'lucide-react';
import { Badge, Button, Dialog, Spinner, toast } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import { usePermission } from '@/authorization';
import { ApiError } from '@/shared/api';
import { useCollectionTypes, useDeleteCollectionType } from '../../api';
import type { CollectionType } from '../../types';
import { TypeEditorDialog } from './TypeEditorDialog';
import { TypeBlockLink } from './TypeBlockLink';
import { typeName } from '../../typeName';

export function TypesAdminPage() {
  const { t } = useI18n(['collections', 'common']);
  const { can } = usePermission();
  const types = useCollectionTypes();
  const [editing, setEditing] = useState<CollectionType | null>(null);
  const [creating, setCreating] = useState(false);
  const [deleting, setDeleting] = useState<CollectionType | null>(null);

  const canCreate = can('create', 'CollectionType');
  const canUpdate = can('update', 'CollectionType');
  const canDelete = can('delete', 'CollectionType');

  return (
    <div className="space-y-4 p-6" data-testid="collection-types-admin">
      <div className="flex items-center justify-between gap-3">
        <div>
          <h1 className="text-xl font-semibold text-text">{t('collections:TYPES_ADMIN.TITLE')}</h1>
          <p className="text-sm text-text-secondary">{t('collections:TYPES_ADMIN.SUBTITLE')}</p>
        </div>
        {canCreate && (
          <Button variant="primary" onPress={() => setCreating(true)} data-testid="type-create">
            <Plus className="mr-1 h-4 w-4" aria-hidden="true" />
            {t('collections:TYPES_ADMIN.CREATE')}
          </Button>
        )}
      </div>

      {types.isLoading && <Spinner />}
      {types.isError && (
        <p role="alert" className="text-sm text-[var(--tier-danger-ink)]">
          {t('collections:TYPES_ADMIN.LOAD_ERROR')}
        </p>
      )}
      {types.data && types.data.length === 0 && (
        <p className="text-sm text-text-secondary">{t('collections:TYPES_ADMIN.EMPTY')}</p>
      )}

      <ul
        className="divide-y divide-border rounded-lg border border-border"
        aria-label={t('collections:TYPES_ADMIN.TITLE')}
      >
        {(types.data ?? []).map((type) => (
          <li
            key={type.typeId}
            className="flex items-center justify-between gap-3 p-3"
            data-testid="type-row"
          >
            <div className="min-w-0">
              <p className="flex items-center gap-2 text-sm font-medium text-text">
                {typeName(type, t)}
                <Badge>{type.typeId}</Badge>
                {type.isSystem && (
                  <span className="flex items-center gap-1 text-xs text-text-secondary">
                    <Lock className="h-3 w-3" aria-hidden="true" />
                    {t('collections:TYPES_ADMIN.SYSTEM')}
                  </span>
                )}
              </p>
              {type.description && (
                <p className="truncate text-xs text-text-secondary">{type.description}</p>
              )}
              {type.block?.namespace && (
                <p className="flex items-center gap-1 text-xs text-text-secondary">
                  {t('collections:TYPES_ADMIN.BLOCK_LINK_LABEL')}
                  <TypeBlockLink namespace={type.block.namespace} />
                </p>
              )}
            </div>
            <div className="flex gap-1">
              <Button
                variant="ghost"
                size="sm"
                aria-label={t(
                  type.isSystem || !canUpdate
                    ? 'collections:TYPES_ADMIN.VIEW_NAMED'
                    : 'collections:TYPES_ADMIN.EDIT_NAMED',
                  { name: type.name }
                )}
                onPress={() => setEditing(type)}
                data-testid="type-edit"
              >
                <Pencil className="h-4 w-4" aria-hidden="true" />
              </Button>
              {canDelete && !type.isSystem && (
                <Button
                  variant="ghost"
                  size="sm"
                  aria-label={t('collections:TYPES_ADMIN.DELETE_NAMED', { name: type.name })}
                  onPress={() => setDeleting(type)}
                  data-testid="type-delete"
                >
                  <Trash2 className="h-4 w-4" aria-hidden="true" />
                </Button>
              )}
            </div>
          </li>
        ))}
      </ul>

      <TypeEditorDialog isOpen={creating} onClose={() => setCreating(false)} />
      <TypeEditorDialog isOpen={editing !== null} onClose={() => setEditing(null)} type={editing} />
      <DeleteTypeDialog type={deleting} onClose={() => setDeleting(null)} />
    </div>
  );
}

function DeleteTypeDialog({ type, onClose }: { type: CollectionType | null; onClose: () => void }) {
  return <DeleteTypeBody key={type?.typeId ?? 'none'} type={type} onClose={onClose} />;
}

function DeleteTypeBody({ type, onClose }: { type: CollectionType | null; onClose: () => void }) {
  const { t } = useI18n(['collections', 'common']);
  const remove = useDeleteCollectionType();
  const [error, setError] = useState<string | null>(null);
  const title = t('collections:TYPES_ADMIN.DELETE_TITLE');

  const confirm = () => {
    if (!type) return;
    setError(null);
    remove.mutate(type.typeId, {
      onSuccess: () => {
        toast.success(t('collections:TYPES_ADMIN.DELETED'));
        onClose();
      },
      onError: (failure) =>
        setError(
          failure instanceof ApiError && String(failure.code) === 'COLLECTION_TYPE_IN_USE'
            ? t('collections:TYPES_ADMIN.DELETE_IN_USE')
            : t('collections:TYPES_ADMIN.DELETE_ERROR')
        ),
    });
  };

  return (
    <Dialog isOpen={type !== null} onClose={onClose} size="md" aria-label={title}>
      <h2 className="text-lg font-semibold text-[var(--color-text)]">{title}</h2>
      <p className="mt-2 text-sm text-text-secondary">
        {t('collections:TYPES_ADMIN.DELETE_BODY', { name: type?.name ?? '' })}
      </p>
      {error && (
        <p
          role="alert"
          className="mt-3 text-sm text-[var(--tier-danger-ink)]"
          data-testid="type-delete-error"
        >
          {error}
        </p>
      )}
      <div className="flex justify-end gap-2 pt-6">
        <Button variant="ghost" onPress={onClose} isDisabled={remove.isPending}>
          {t('common:ACTIONS.CANCEL')}
        </Button>
        <Button
          variant="danger"
          onPress={confirm}
          isDisabled={remove.isPending}
          isPending={remove.isPending}
          data-testid="type-delete-confirm"
        >
          {t('common:ACTIONS.DELETE')}
        </Button>
      </div>
    </Dialog>
  );
}
