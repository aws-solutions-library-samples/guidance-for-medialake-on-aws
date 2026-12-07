/**
 * ToolPicker: choose tools for a skill version or an agent version.
 *
 * Tools are grouped by server, Media Lake's own first and then tenant, team and
 * personal servers by name, so two servers' `delete_note` can be told apart.
 * A search filters on name and description; "Show selected only" reviews the
 * choice. Only active tools are offered; a selected tool that is no longer
 * active stays listed as no longer available, with a Remove control, so editing
 * a version neither drops it silently nor fails on it.
 */
import { useMemo, useState } from 'react';
import { useI18n } from '@/i18n';
import { Checkbox } from '@/shared/components/ui/primitives';
import type { ToolDefinition } from '../types';
import { groupTools, type PickerServer, type ToolGroup } from './toolGroups';

export function ToolPicker({
  label,
  tools,
  servers,
  value,
  onChange,
}: {
  label: string;
  /** Every tool row, retired ones included (to name what a version still requests). */
  tools: ToolDefinition[];
  servers: PickerServer[];
  value: string[];
  onChange: (next: string[]) => void;
}) {
  const { t } = useI18n('agents');
  const [search, setSearch] = useState('');
  const [selectedOnly, setSelectedOnly] = useState(false);
  const chosen = new Set(value);
  const groups = useMemo(() => groupTools(tools, servers), [tools, servers]);
  const active = new Set(groups.flatMap((g) => g.tools.map((x) => x.id)));
  const unavailable = value.filter((id) => !active.has(id));
  const needle = search.trim().toLowerCase();
  const shown = groups
    .map((g) => ({
      ...g,
      tools: g.tools.filter(
        (x) =>
          (!selectedOnly || chosen.has(x.id)) &&
          (!needle ||
            x.name.toLowerCase().includes(needle) ||
            (x.description ?? '').toLowerCase().includes(needle))
      ),
    }))
    .filter((g) => g.tools.length > 0);
  const toggle = (id: string, on: boolean) =>
    onChange(on ? [...value.filter((v) => v !== id), id] : value.filter((v) => v !== id));
  const nameOf = (id: string) => tools.find((x) => x.id === id)?.name ?? id;
  const groupLabel = (g: ToolGroup) => (g.label === 'TOOLS.MEDIA_LAKE' ? t(g.label) : g.label);

  return (
    <fieldset className="flex flex-col gap-2">
      <legend className="text-sm font-medium text-text">{label}</legend>
      <div className="flex flex-wrap items-center gap-3">
        <input
          type="search"
          aria-label={t('TOOLS.SEARCH')}
          placeholder={t('TOOLS.SEARCH_PLACEHOLDER')}
          value={search}
          onChange={(e) => setSearch(e.target.value)}
          className="min-w-[200px] flex-1 rounded border border-border bg-transparent px-2 py-1 text-sm"
        />
        <Checkbox isSelected={selectedOnly} onChange={setSelectedOnly}>
          {t('TOOLS.SELECTED_ONLY')}
        </Checkbox>
        <span className="text-xs text-text-tertiary">
          {t('TOOLS.SELECTED', { count: value.length })}
        </span>
      </div>
      {unavailable.length > 0 && (
        <ul className="flex flex-col gap-1" aria-label={t('TOOLS.UNAVAILABLE_LIST')}>
          {unavailable.map((id) => (
            <li
              key={id}
              aria-label={nameOf(id)}
              className="flex items-center justify-between gap-2 rounded border border-warning/40 px-2 py-1 text-sm"
            >
              <span>
                {nameOf(id)} <span className="text-xs text-warning">{t('TOOLS.UNAVAILABLE')}</span>
              </span>
              <button
                type="button"
                className="text-xs underline"
                aria-label={t('TOOLS.REMOVE', { name: nameOf(id) })}
                onClick={() => toggle(id, false)}
              >
                {t('TOOLS.REMOVE_SHORT')}
              </button>
            </li>
          ))}
        </ul>
      )}
      <div className="flex max-h-80 flex-col gap-3 overflow-y-auto pr-1">
        {shown.length === 0 ? (
          <p className="text-xs text-text-tertiary">{t('TOOLS.NONE_MATCH')}</p>
        ) : (
          shown.map((g) => (
            <div
              key={g.key}
              role="group"
              aria-label={groupLabel(g)}
              className="flex flex-col gap-1"
            >
              <h4 className="text-xs font-semibold uppercase tracking-wide text-text-tertiary">
                {groupLabel(g)}
              </h4>
              {g.tools.map((tool) => (
                <Checkbox
                  key={tool.id}
                  isSelected={chosen.has(tool.id)}
                  onChange={(on) => toggle(tool.id, on)}
                >
                  <span className="flex flex-col">
                    <span>{tool.name}</span>
                    {tool.description && (
                      <span className="text-xs text-text-tertiary line-clamp-1">
                        {tool.description}
                      </span>
                    )}
                  </span>
                </Checkbox>
              ))}
            </div>
          ))
        )}
      </div>
    </fieldset>
  );
}
