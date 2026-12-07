/**
 * AgentReferenceField — picker for a node's `agent_reference` field.
 *
 * Reads the AgentList and keeps the agents a task node can run: status
 * active, a default version set, and not system-managed (ISPEC row
 * "Selectable-agents read").
 */

import { Bot } from 'lucide-react';
import { useQuery } from '@tanstack/react-query';
import { Select, SelectItem, Spinner } from '@/shared/components/ui/primitives';
import { Label } from '@/config/design-system';
import { useI18n } from '@/i18n';
import { isSelectableAgent, listAllAgents } from '@/features/agents/api/agentsApi';
import type { Agent } from '@/features/agents/types';

export interface AgentReferenceFieldProps {
  label: string;
  description?: string;
  required?: boolean;
  value: unknown;
  onChange: (value: unknown) => void;
  error?: string;
  showError?: boolean;
}

export function AgentReferenceField({
  label,
  description,
  required,
  value,
  onChange,
  error,
  showError,
}: AgentReferenceFieldProps) {
  const { t } = useI18n('workflows');
  const {
    data: agents = [],
    isLoading,
    isError,
  } = useQuery<Agent[]>({
    queryKey: ['agents', 'selectable'],
    queryFn: async () => (await listAllAgents()).filter(isSelectableAgent),
    staleTime: 30000,
    throwOnError: false,
    retry: 1,
  });

  const items = [
    { id: '', label: t('FORM.AGENT_SELECT_PLACEHOLDER') },
    ...agents.map((a) => ({
      id: a.id,
      label: `${a.displayName} (${a.defaultVersion})`,
    })),
  ];

  return (
    <div className="flex flex-col gap-1">
      <Label className="text-sm font-medium text-[var(--color-text)]">
        {label}
        {required && <span className="text-danger ml-1">*</span>}
      </Label>

      {isLoading ? (
        <div className="flex items-center gap-2 py-2">
          <Spinner size="sm" />
          <span className="text-sm text-text-secondary">{t('LABELS.LOADING')}</span>
        </div>
      ) : isError ? (
        <p className="text-xs text-danger">{t('FORM.ASYNC_OPTIONS_ERROR')}</p>
      ) : agents.length === 0 ? (
        <p className="text-xs text-text-secondary">{t('FORM.AGENT_REFERENCE_UNAVAILABLE')}</p>
      ) : (
        <Select
          items={items}
          selectedKey={(value as string) || ''}
          onSelectionChange={(key) => onChange(key as string)}
        >
          {(item: { id: string; label: string }) => (
            <SelectItem id={item.id} textValue={item.label}>
              <div className="flex items-center gap-2">
                {item.id && <Bot className="w-3.5 h-3.5 text-[var(--color-text-tertiary)]" />}
                <span>{item.label}</span>
              </div>
            </SelectItem>
          )}
        </Select>
      )}

      {description && <p className="text-xs text-[var(--color-text-secondary)]">{description}</p>}
      {showError && error && <p className="text-xs text-[var(--color-danger)]">{error}</p>}
    </div>
  );
}

export default AgentReferenceField;
