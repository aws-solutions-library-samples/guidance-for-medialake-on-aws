/**
 * LanePicker — pick review subjects from a lane's rows.
 *
 * Beside hand-drawn ranges, a requester can pick rows of a time-based lane (shots,
 * speaker turns, transcript lines): each picked row becomes a subject whose extent is
 * the row's, with the row as provenance and the lane version it was read at pinned —
 * so the reviewer decides on exactly the rows the requester saw, even if the lane is
 * republished meanwhile. Reads the production alias.
 */

import { useMemo, useState } from 'react';
import { ListChecks } from 'lucide-react';
import { useI18n } from '@/i18n';
import { Button } from '@/shared/components/ui/primitives';
import { formatMediaTime } from '@/shared/utils/timecode';
import {
  segmentsFromPages,
  useMarkerBars,
  useNamespaceSegments,
} from '@/features/asset-detail/api/segments';
import { draftFromLaneRow, type DraftSegment } from './segmentAnchors';

export interface LanePickerProps {
  assetId: string;
  /** How many more subjects may be added (the request's remaining cap). */
  remaining: number;
  onPick: (drafts: DraftSegment[]) => void;
}

/** The text a row is best named by, from the common display fields. */
function rowLabel(payload: Record<string, unknown>): string {
  for (const key of ['label', 'text', 'title', 'speaker', 'notes']) {
    const value = payload[key];
    if (typeof value === 'string' && value.trim()) return value.trim();
  }
  return '';
}

export function LanePicker({ assetId, remaining, onPick }: LanePickerProps) {
  const { t } = useI18n('review');
  const bars = useMarkerBars(assetId);
  const lanes = useMemo(() => {
    const seen = new Set<string>();
    return (bars.data ?? []).filter((bar) => {
      if (bar.alias !== 'production' || seen.has(bar.namespace)) return false;
      seen.add(bar.namespace);
      return true;
    });
  }, [bars.data]);
  const [namespace, setNamespace] = useState<string>('');
  const rowsQuery = useNamespaceSegments(assetId, namespace, namespace ? 'production' : null, {
    enabled: Boolean(namespace),
    autoFetchAll: true,
  });
  const rows = useMemo(() => segmentsFromPages(rowsQuery.data), [rowsQuery.data]);
  const version = rowsQuery.data?.pages[0]?.version ?? null;
  const [picked, setPicked] = useState<Set<string>>(new Set());

  if (lanes.length === 0) return null;

  const toggle = (id: string) =>
    setPicked((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else if (next.size < remaining) next.add(id);
      return next;
    });

  const add = () => {
    if (!version) return;
    const drafts = rows
      .filter((row) => picked.has(row.id) && row.endMs >= row.startMs)
      .map((row) =>
        draftFromLaneRow({
          id: row.id,
          startMs: row.startMs,
          endMs: row.endMs,
          label: rowLabel(row.payload),
          namespace,
          version,
        })
      );
    onPick(drafts);
    setPicked(new Set());
  };

  return (
    <div
      className="space-y-2 rounded-lg border border-dashed border-border p-2"
      data-testid="lane-picker"
    >
      <label className="flex items-center gap-2 text-xs text-[var(--color-text-secondary)]">
        <ListChecks className="h-4 w-4" aria-hidden="true" />
        {t('REQUEST.SEGMENTS.PICK_FROM_LANE')}
        <select
          className="flex-1 rounded border border-border bg-surface px-1 py-0.5 text-xs text-text"
          value={namespace}
          onChange={(e) => {
            setNamespace(e.target.value);
            setPicked(new Set());
          }}
          aria-label={t('REQUEST.SEGMENTS.PICK_LANE_LABEL')}
        >
          <option value="">{t('REQUEST.SEGMENTS.PICK_LANE_PLACEHOLDER')}</option>
          {lanes.map((lane) => (
            <option key={lane.namespace} value={lane.namespace}>
              {lane.label}
            </option>
          ))}
        </select>
      </label>

      {namespace && rowsQuery.isLoading && (
        <p className="text-xs text-[var(--color-text-secondary)]" role="status">
          {t('REQUEST.SEGMENTS.PICK_LOADING')}
        </p>
      )}
      {namespace && rowsQuery.isError && (
        <p className="text-xs text-danger" role="alert">
          {t('REQUEST.SEGMENTS.PICK_FAILED')}
        </p>
      )}
      {namespace && rowsQuery.isSuccess && rows.length === 0 && (
        <p className="text-xs text-[var(--color-text-secondary)]">
          {t('REQUEST.SEGMENTS.PICK_EMPTY')}
        </p>
      )}

      {namespace && rows.length > 0 && (
        <ul
          className="max-h-48 space-y-0.5 overflow-auto"
          aria-label={t('REQUEST.SEGMENTS.PICK_ROWS')}
        >
          {rows.map((row) => {
            const label = rowLabel(row.payload);
            const window = `${formatMediaTime(row.startMs)} → ${formatMediaTime(row.endMs)}`;
            return (
              <li key={row.id}>
                <label className="flex items-center gap-2 text-xs">
                  <input
                    type="checkbox"
                    checked={picked.has(row.id)}
                    onChange={() => toggle(row.id)}
                    disabled={!picked.has(row.id) && picked.size >= remaining}
                    data-testid="lane-row"
                  />
                  <span className="tabular-nums text-[var(--color-text-secondary)]">{window}</span>
                  <span className="truncate text-text">{label}</span>
                </label>
              </li>
            );
          })}
        </ul>
      )}

      {namespace && (
        <Button
          variant="ghost"
          size="sm"
          onPress={add}
          isDisabled={picked.size === 0 || !version}
          data-testid="lane-picker-add"
        >
          {t('REQUEST.SEGMENTS.PICK_ADD', { count: picked.size })}
        </Button>
      )}
    </div>
  );
}
