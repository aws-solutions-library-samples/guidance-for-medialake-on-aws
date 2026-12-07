/**
 * AliasList — browse aliases (passthrough + routed), with create/edit/delete
 * and a detail view. Replaces the former Catalog + Routers tabs.
 */

import { useState } from 'react';
import { Surface, Button, Input, Badge, Spinner } from '@/shared/components/ui/primitives';
import { Plus } from 'lucide-react';
import { useI18n } from '@/i18n';
import { PermissionGate } from '@/authorization';
import { useAliases } from '../api';
import { CapabilityBadge } from './CapabilityBadge';
import { ModelStatusBadge } from './ModelStatusBadge';
import { CreateAliasDialog } from './CreateAliasDialog';
import { EditAliasDialog } from './EditAliasDialog';
import { DeleteAliasDialog } from './DeleteAliasDialog';
import { AliasDetail } from './AliasDetail';
import type { Alias } from '../types';

export function AliasList() {
  const { t } = useI18n('workflows');
  const [search, setSearch] = useState('');
  const [isCreateOpen, setIsCreateOpen] = useState(false);
  const [selectedAliasId, setSelectedAliasId] = useState<string | null>(null);
  const [editAlias, setEditAlias] = useState<Alias | null>(null);
  const [deleteAlias, setDeleteAlias] = useState<Alias | null>(null);

  const { data, isLoading } = useAliases({});
  const allAliases: Alias[] = data ?? [];
  const query = search.trim().toLowerCase();
  const aliases = query
    ? allAliases.filter(
        (a) =>
          a.displayName.toLowerCase().includes(query) || a.aliasId.toLowerCase().includes(query)
      )
    : allAliases;

  // The edit/delete dialogs are rendered outside the detail/list switch so they
  // stay mounted when an action taken from the detail view also leaves detail
  // (clears `selectedAliasId`). Rendering them only inside the detail branch
  // would unmount them on that same render, so the dialog would never open.
  return (
    <>
      {selectedAliasId ? (
        <AliasDetail
          aliasId={selectedAliasId}
          onBack={() => setSelectedAliasId(null)}
          onEdit={(a) => {
            setSelectedAliasId(null);
            setEditAlias(a);
          }}
          onDelete={(a) => {
            setSelectedAliasId(null);
            setDeleteAlias(a);
          }}
        />
      ) : (
        <div className="space-y-4">
          <div className="flex items-end gap-3 flex-wrap">
            <div className="flex-1 min-w-48">
              <Input
                placeholder={t('AI_MODELS.ALIASES.SEARCH_PLACEHOLDER')}
                value={search}
                onChange={setSearch}
              />
            </div>
            <PermissionGate action="create" subject="Alias">
              <Button variant="primary" onPress={() => setIsCreateOpen(true)}>
                <Plus className="w-4 h-4" />
                {t('AI_MODELS.ALIASES.CREATE')}
              </Button>
            </PermissionGate>
          </div>

          {isLoading ? (
            <div className="flex justify-center py-12">
              <Spinner size="lg" />
            </div>
          ) : aliases.length === 0 ? (
            <Surface variant="card">
              <Surface.Body>
                <div className="text-center py-8">
                  <p className="text-text-secondary">{t('AI_MODELS.ALIASES.EMPTY')}</p>
                </div>
              </Surface.Body>
            </Surface>
          ) : (
            <div className="grid gap-3">
              {aliases.map((alias) => {
                const isPassthrough = alias.routes.length === 1 && !alias.routes[0]?.conditions;
                return (
                  <Surface
                    key={alias.aliasId}
                    variant="card"
                    hover
                    className="cursor-pointer"
                    onClick={() => setSelectedAliasId(alias.aliasId)}
                  >
                    <Surface.Body>
                      <div className="flex items-center justify-between">
                        <div className="space-y-1 min-w-0">
                          <div className="flex items-center gap-2 flex-wrap">
                            <span className="font-medium text-text truncate">
                              {alias.displayName}
                            </span>
                            <CapabilityBadge capability={alias.capability} />
                            <ModelStatusBadge status={alias.status} />
                          </div>
                          {alias.description && (
                            <p className="text-sm text-text-secondary truncate max-w-xl">
                              {alias.description}
                            </p>
                          )}
                          <p className="text-xs text-text-secondary truncate">{alias.aliasId}</p>
                        </div>
                        <div className="shrink-0 ml-4">
                          <Badge variant="default">
                            {isPassthrough
                              ? t('AI_MODELS.ALIASES.PASSTHROUGH')
                              : t('AI_MODELS.ALIASES.ROUTE_COUNT', { count: alias.routes.length })}
                          </Badge>
                        </div>
                      </div>
                    </Surface.Body>
                  </Surface>
                );
              })}
            </div>
          )}

          <CreateAliasDialog isOpen={isCreateOpen} onClose={() => setIsCreateOpen(false)} />
        </div>
      )}

      <EditAliasDialog
        key={editAlias?.aliasId ?? 'edit-none'}
        isOpen={!!editAlias}
        onClose={() => setEditAlias(null)}
        alias={editAlias}
      />
      <DeleteAliasDialog
        isOpen={!!deleteAlias}
        onClose={() => setDeleteAlias(null)}
        alias={deleteAlias}
      />
    </>
  );
}
