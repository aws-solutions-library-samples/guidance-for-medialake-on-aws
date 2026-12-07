/**
 * Who may use an integration and where its credential may go.
 *
 * - **Node types**: pipeline node types (`http-request`) allowed to bind it. A node whose
 *   credential field is scoped by node type (HTTP Request) can bind only integrations
 *   that list it; for every other node, a non-empty list still restricts who may bind it.
 * - **Allowed hosts** (optional): `api.example.com` or `*.example.com`. Empty means the
 *   integration adds no host rule of its own.
 *
 * Enforced by the pipelines deploy step and the node middleware, not here; the Integration
 * Service normalises and validates both lists (it answers 400 for a bad value). The checks
 * below only give earlier feedback.
 */

import { useState } from 'react';
import { Input } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import { MAX_ACCESS_ENTRIES, normalizeAccessEntry } from './integrationAccess';

interface ListProps {
  kind: 'nodeType' | 'host';
  label: string;
  placeholder: string;
  hint: string;
  invalid: string;
  values: string[];
  onChange: (next: string[]) => void;
}

function AccessList({ kind, label, placeholder, hint, invalid, values, onChange }: ListProps) {
  const { t } = useI18n(['integrations', 'common']);
  const [draft, setDraft] = useState('');
  const [error, setError] = useState<string | null>(null);

  const add = () => {
    if (!draft.trim()) return;
    const value = normalizeAccessEntry(kind, draft);
    if (!value) {
      setError(invalid);
      return;
    }
    if (!values.includes(value) && values.length < MAX_ACCESS_ENTRIES) {
      onChange([...values, value]);
    }
    setDraft('');
    setError(null);
  };

  return (
    <div>
      <Input
        label={label}
        placeholder={placeholder}
        value={draft}
        onChange={(v) => {
          setDraft(v);
          setError(null);
        }}
        onKeyDown={(e: React.KeyboardEvent<HTMLInputElement>) => {
          if (e.key === 'Enter') {
            e.preventDefault();
            add();
          }
        }}
      />
      <p className="mt-1 text-xs text-[var(--color-text-secondary)]">{hint}</p>
      {error && <p className="mt-1 text-xs text-danger">{error}</p>}
      {values.length > 0 && (
        <div className="mt-2 flex flex-wrap gap-1.5">
          {values.map((value) => (
            <span
              key={value}
              className="inline-flex items-center gap-1 rounded-full border border-[var(--color-border)] px-2 py-0.5 font-mono text-xs"
            >
              {value}
              <button
                type="button"
                onClick={() => onChange(values.filter((v) => v !== value))}
                className="cursor-pointer hover:text-danger"
                aria-label={`${t('common:ACTIONS.DELETE')} ${value}`}
              >
                ×
              </button>
            </span>
          ))}
        </div>
      )}
    </div>
  );
}

export interface IntegrationAccessFieldsProps {
  nodeTypes: string[];
  onNodeTypesChange: (next: string[]) => void;
  allowedHosts: string[];
  onAllowedHostsChange: (next: string[]) => void;
}

export function IntegrationAccessFields({
  nodeTypes,
  onNodeTypesChange,
  allowedHosts,
  onAllowedHostsChange,
}: IntegrationAccessFieldsProps) {
  const { t } = useI18n('integrations');
  return (
    <div className="space-y-3">
      <AccessList
        kind="nodeType"
        label={t('FORM.NODE_TYPES')}
        placeholder={t('FORM.NODE_TYPES_PLACEHOLDER')}
        hint={t('FORM.NODE_TYPES_HINT')}
        invalid={t('VALIDATION.NODE_TYPE_INVALID')}
        values={nodeTypes}
        onChange={onNodeTypesChange}
      />
      <AccessList
        kind="host"
        label={t('FORM.ALLOWED_HOSTS')}
        placeholder={t('FORM.ALLOWED_HOSTS_PLACEHOLDER')}
        hint={t('FORM.ALLOWED_HOSTS_HINT')}
        invalid={t('VALIDATION.HOST_INVALID')}
        values={allowedHosts}
        onChange={onAllowedHostsChange}
      />
    </div>
  );
}
