/**
 * AliasDetail — detail panel for a single alias: capability, status, and routes
 * (passthrough vs. prioritized routing), with edit/delete actions.
 */

import { Surface, Button, Spinner, Badge } from '@/shared/components/ui/primitives';
import { ArrowLeft, Pencil, Trash2 } from 'lucide-react';
import { useI18n } from '@/i18n';
import { PermissionGate } from '@/authorization';
import { useAlias } from '../api';
import { CapabilityBadge } from './CapabilityBadge';
import { ModelStatusBadge } from './ModelStatusBadge';
import type { Alias } from '../types';
import { providerTypeLabel } from '../utils/providerTypeLabel';

interface AliasDetailProps {
  aliasId: string;
  onBack: () => void;
  onEdit: (alias: Alias) => void;
  onDelete: (alias: Alias) => void;
}

export function AliasDetail({ aliasId, onBack, onEdit, onDelete }: AliasDetailProps) {
  const { t } = useI18n(['workflows', 'common']);
  const { data: alias, isLoading } = useAlias(aliasId);

  if (isLoading) {
    return (
      <div className="flex justify-center py-12">
        <Spinner size="lg" />
      </div>
    );
  }
  if (!alias) return null;

  const isPassthrough = alias.routes.length === 1 && !alias.routes[0]?.conditions;

  return (
    <div className="space-y-4">
      <div className="flex items-center justify-between">
        <Button variant="ghost" onPress={onBack}>
          <ArrowLeft className="w-4 h-4" />
          {t('common:ACTIONS.BACK')}
        </Button>
        <div className="flex gap-2">
          <PermissionGate action="update" subject="Alias">
            <Button variant="ghost" onPress={() => onEdit(alias)}>
              <Pencil className="w-4 h-4" />
              {t('common:ACTIONS.EDIT')}
            </Button>
          </PermissionGate>
          <PermissionGate action="delete" subject="Alias">
            <Button variant="danger" onPress={() => onDelete(alias)}>
              <Trash2 className="w-4 h-4" />
              {t('common:ACTIONS.DELETE')}
            </Button>
          </PermissionGate>
        </div>
      </div>

      <Surface variant="card">
        <Surface.Body className="space-y-4">
          <div className="flex items-center gap-2 flex-wrap">
            <h2 className="text-xl font-semibold text-text">{alias.displayName}</h2>
            <CapabilityBadge capability={alias.capability} />
            <ModelStatusBadge status={alias.status} />
            <Badge variant="default">
              {isPassthrough ? t('AI_MODELS.ALIASES.PASSTHROUGH') : t('AI_MODELS.ALIASES.ROUTED')}
            </Badge>
            {!isPassthrough && (
              <Badge variant="primary">
                {t(`AI_MODELS.ALIASES.STRATEGY.${alias.routingStrategy.toUpperCase()}`)}
              </Badge>
            )}
          </div>
          <p className="text-sm text-text-secondary">{alias.aliasId}</p>
          {alias.description && <p className="text-text-secondary">{alias.description}</p>}

          <div>
            <h3 className="text-sm font-medium text-text mb-2">{t('AI_MODELS.ALIASES.ROUTES')}</h3>
            <div className="space-y-2">
              {alias.routes.map((route, index) => (
                <div
                  key={`${route.target.providerId}/${route.target.providerModelId}/${index}`}
                  className="flex items-center justify-between gap-2 rounded-lg border border-[var(--surface-border)] px-3 py-2"
                >
                  <span className="text-sm text-text truncate">
                    {providerTypeLabel(t, route.target.providerId)}/{route.target.providerModelId}
                  </span>
                  {route.conditions && (
                    <span className="flex items-center gap-1">
                      <Badge variant="default">
                        {t('AI_MODELS.ALIASES.PRIORITY')}: {route.conditions.priority}
                      </Badge>
                      {alias.routingStrategy === 'weighted' && (
                        <Badge variant="default">
                          {t('AI_MODELS.ALIASES.WEIGHT')}: {route.conditions.weight ?? 0}
                        </Badge>
                      )}
                    </span>
                  )}
                </div>
              ))}
            </div>
          </div>
        </Surface.Body>
      </Surface>
    </div>
  );
}
