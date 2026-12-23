/**
 * The playground's variables form: a field per declared variable — text,
 * number, boolean, list, JSON, an asset picker for media (browsing the library with
 * a search), and a reference-library picker that shows each collection's prepared
 * and stale status for the chosen provider.
 */

import { useMemo, useState } from 'react';
import { useI18n } from '@/i18n';
import {
  Checkbox,
  Chip,
  Input,
  Select,
  SelectItem,
  TextArea,
} from '@/shared/components/ui/primitives';
import { useAssetBrowse, ASSET_BROWSE_BASE_FIELDS } from '@/features/assets/api/browse';
import { useCollections } from '@/features/collections/api';
import type { AssetSearchItem } from '@/features/search/types';
import { LIBRARY_VARIABLE_TYPES, MEDIA_VARIABLE_TYPES, type PromptVariable } from '../../types';
import { useLibraryStatus } from '../../api/playground';

export interface VariableInputsProps {
  variables: PromptVariable[];
  values: Record<string, unknown>;
  onChange: (values: Record<string, unknown>) => void;
  /** The chosen model's provider, for the library status chip. */
  providerId?: string;
}

export function VariableInputs({ variables, values, onChange, providerId }: VariableInputsProps) {
  const { t } = useI18n(['prompts']);
  const set = (name: string, value: unknown) => onChange({ ...values, [name]: value });

  if (variables.length === 0) {
    return <p className="text-sm text-text-secondary">{t('PLAYGROUND.NO_VARIABLES')}</p>;
  }
  return (
    <div className="flex flex-col gap-3" data-testid="playground-variables">
      {variables.map((variable) => {
        const label = `${variable.name}${variable.required ? ' *' : ''}`;
        if (MEDIA_VARIABLE_TYPES.includes(variable.type)) {
          return (
            <AssetVariable
              key={variable.name}
              variable={variable}
              label={label}
              value={values[variable.name]}
              onChange={(v) => set(variable.name, v)}
            />
          );
        }
        if (LIBRARY_VARIABLE_TYPES.includes(variable.type)) {
          return (
            <LibraryVariable
              key={variable.name}
              variable={variable}
              label={label}
              value={values[variable.name]}
              onChange={(v) => set(variable.name, v)}
              providerId={providerId}
            />
          );
        }
        if (variable.type === 'boolean') {
          return (
            <Checkbox
              key={variable.name}
              isSelected={Boolean(values[variable.name])}
              onChange={(v) => set(variable.name, v)}
            >
              {label}
            </Checkbox>
          );
        }
        if (variable.type === 'number') {
          return (
            <Input
              key={variable.name}
              label={label}
              type="number"
              size="sm"
              value={
                values[variable.name] === undefined || values[variable.name] === null
                  ? ''
                  : String(values[variable.name])
              }
              onChange={(v) => set(variable.name, v === '' ? undefined : Number(v))}
            />
          );
        }
        if (variable.allowedValues?.length) {
          return (
            <Select
              key={variable.name}
              label={label}
              items={variable.allowedValues.map((v) => ({ id: String(v) }))}
              selectedKey={
                values[variable.name] === undefined ? null : String(values[variable.name])
              }
              onSelectionChange={(key) => set(variable.name, key)}
            >
              {(item) => <SelectItem id={item.id}>{item.id}</SelectItem>}
            </Select>
          );
        }
        if (variable.type === 'list' || variable.type === 'json') {
          return (
            <JsonVariable
              key={variable.name}
              label={label}
              value={values[variable.name]}
              list={variable.type === 'list'}
              onChange={(v) => set(variable.name, v)}
            />
          );
        }
        return (
          <TextArea
            key={variable.name}
            label={label}
            rows={2}
            size="sm"
            value={(values[variable.name] as string | undefined) ?? ''}
            onChange={(v) => set(variable.name, v)}
          />
        );
      })}
    </div>
  );
}

function JsonVariable({
  label,
  value,
  list,
  onChange,
}: {
  label: string;
  value: unknown;
  list: boolean;
  onChange: (v: unknown) => void;
}) {
  const { t } = useI18n(['prompts']);
  const [text, setText] = useState(() =>
    value === undefined ? (list ? '[]' : '{}') : JSON.stringify(value, null, 2)
  );
  const [bad, setBad] = useState(false);
  return (
    <div>
      <TextArea
        label={label}
        rows={4}
        size="sm"
        textAreaClassName="font-mono text-xs"
        value={text}
        onChange={(next) => {
          setText(next);
          try {
            onChange(JSON.parse(next));
            setBad(false);
          } catch {
            setBad(true);
          }
        }}
      />
      {bad && <p className="text-xs text-status-error-text">{t('PLAYGROUND.INVALID_JSON')}</p>}
    </div>
  );
}

interface AssetValue {
  assetId: string;
  title?: string;
}

function readAssets(value: unknown): AssetValue[] {
  if (Array.isArray(value))
    return value.filter((v) => v && typeof v === 'object' && 'assetId' in v) as AssetValue[];
  if (value && typeof value === 'object' && 'assetId' in value) return [value as AssetValue];
  return [];
}

function AssetVariable({
  variable,
  label,
  value,
  onChange,
}: {
  variable: PromptVariable;
  label: string;
  value: unknown;
  onChange: (v: unknown) => void;
}) {
  const { t } = useI18n(['prompts']);
  const [query, setQuery] = useState('');
  const max = variable.count?.max ?? 1;
  const chosen = readAssets(value);
  const browse = useAssetBrowse(
    {
      sort: 'updatedAt',
      order: 'desc',
      fields: ASSET_BROWSE_BASE_FIELDS,
      pageSize: 12,
      params: {
        q: query,
        filters: { values: { assetType: [variable.type === 'file' ? 'document' : variable.type] } },
      },
    },
    { enabled: query.length > 0 }
  );
  const hits = useMemo(
    () =>
      (browse.data?.pages ?? [])
        .flatMap((p) => p.items)
        .filter((i): i is AssetSearchItem => i.documentKind === 'asset'),
    [browse.data]
  );

  const commit = (next: AssetValue[]) => {
    const refs = next.map((a) => ({ assetId: a.assetId, title: a.title }));
    onChange(max > 1 ? refs : refs[0]);
  };

  return (
    <div
      className="rounded-lg border border-border p-2"
      data-testid={`playground-asset-${variable.name}`}
    >
      <div className="mb-1 flex items-center justify-between text-sm">
        <span className="font-medium text-text">{label}</span>
        <span className="text-text-secondary">
          {t(`VARIABLE_TYPE.${variable.type.toUpperCase()}`)} ·{' '}
          {t(`PURPOSE.${(variable.purpose ?? 'context').toUpperCase()}`)}
        </span>
      </div>
      <div className="flex flex-wrap gap-1">
        {chosen.map((a) => (
          <span key={a.assetId} className="inline-flex items-center gap-1">
            <Chip size="sm">{a.title || a.assetId}</Chip>
            <button
              type="button"
              className="text-xs text-text-secondary hover:text-text"
              aria-label={t('PLAYGROUND.REMOVE_ASSET', { name: a.title || a.assetId })}
              onClick={() => commit(chosen.filter((c) => c.assetId !== a.assetId))}
            >
              ×
            </button>
          </span>
        ))}
      </div>
      {chosen.length < max && (
        <>
          <Input
            aria-label={t('PLAYGROUND.SEARCH_ASSETS')}
            placeholder={t('PLAYGROUND.SEARCH_ASSETS')}
            size="sm"
            value={query}
            onChange={setQuery}
          />
          {query && (
            <ul
              className="mt-1 max-h-40 overflow-auto text-sm"
              role="listbox"
              aria-label={t('PLAYGROUND.SEARCH_ASSETS')}
            >
              {hits.slice(0, 12).map((hit) => (
                <li key={hit.assetId}>
                  <button
                    type="button"
                    className="w-full rounded px-2 py-1 text-left hover:bg-surface-elevated-bg"
                    onClick={() => {
                      commit([...chosen, { assetId: hit.assetId, title: hit.title }]);
                      setQuery('');
                    }}
                  >
                    {hit.title || hit.assetId}
                  </button>
                </li>
              ))}
              {hits.length === 0 && !browse.isLoading && (
                <li className="px-2 py-1 text-text-secondary">{t('PLAYGROUND.NO_ASSETS')}</li>
              )}
            </ul>
          )}
        </>
      )}
    </div>
  );
}

function LibraryVariable({
  variable,
  label,
  value,
  onChange,
  providerId,
}: {
  variable: PromptVariable;
  label: string;
  value: unknown;
  onChange: (v: unknown) => void;
  providerId?: string;
}) {
  const { t } = useI18n(['prompts']);
  const { data: collections } = useCollections({ typeId: variable.type });
  const collectionId =
    value && typeof value === 'object' && 'collectionId' in value
      ? String((value as { collectionId: string }).collectionId)
      : null;
  const { data: status } = useLibraryStatus(collectionId ?? undefined);
  const resource = status?.resources.find((r) => r.providerId === providerId);
  const items = (collections ?? []).map((c) => ({ id: c.id, label: c.name }));
  return (
    <div className="flex flex-col gap-1" data-testid={`playground-library-${variable.name}`}>
      <Select
        label={label}
        items={items}
        selectedKey={collectionId}
        placeholder={t('PLAYGROUND.PICK_LIBRARY', {
          kind: t(`VARIABLE_TYPE.${variable.type.toUpperCase()}`),
        })}
        onSelectionChange={(key) =>
          onChange(key ? { collectionId: key, kind: variable.type } : undefined)
        }
      >
        {(item) => <SelectItem id={item.id}>{item.label}</SelectItem>}
      </Select>
      {collectionId && providerId && (
        <span className="text-xs">
          {resource ? (
            <Chip
              size="sm"
              className={
                resource.status === 'ready'
                  ? 'bg-status-success-bg text-status-success-text'
                  : resource.status === 'stale'
                    ? 'bg-status-warning-bg text-status-warning-text'
                    : 'bg-status-error-bg text-status-error-text'
              }
            >
              {t(`LIBRARY.STATUS_${resource.status.toUpperCase()}`, { provider: providerId })}
            </Chip>
          ) : (
            <span className="text-text-secondary">
              {t('LIBRARY.NOT_PREPARED', { provider: providerId })}
            </span>
          )}
        </span>
      )}
    </div>
  );
}
