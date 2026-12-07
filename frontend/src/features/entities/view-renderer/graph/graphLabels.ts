/**
 * This feature's copy, in the shape the shared graph surface asks for.
 *
 * The keys stay where they already are (`entities:VIEW_RENDERER.GRAPH_*`) and this
 * hook is the only place that names them. That is the whole point of the shared
 * package taking labels as a prop: the component is neutral, the namespace stays
 * owned by the feature that wrote the sentences, and moving the copy later is an edit
 * to this file alone.
 */

import { useMemo } from 'react';

import type {
  GraphFilterLabels,
  GraphLegendLabels,
  GraphSurfaceLabels,
} from '@/shared/components/graph';
import { useI18n } from '@/i18n';

export function useGraphLabels(): GraphSurfaceLabels {
  const { t } = useI18n('entities');
  return useMemo(
    () => ({
      loading: t('VIEW_RENDERER.GRAPH_LOADING'),
      error: t('VIEW_RENDERER.GRAPH_ERROR'),
      errorDesc: t('VIEW_RENDERER.GRAPH_ERROR_DESC'),
      retry: t('VIEW_RENDERER.GRAPH_RETRY'),
      timeout: t('VIEW_RENDERER.GRAPH_TIMEOUT'),
      timeoutDesc: t('VIEW_RENDERER.GRAPH_TIMEOUT_DESC'),
      shallower: t('VIEW_RENDERER.GRAPH_SHALLOWER'),
      empty: t('VIEW_RENDERER.GRAPH_EMPTY'),
      emptyDesc: t('VIEW_RENDERER.GRAPH_EMPTY_DESC'),
      filteredEmpty: t('VIEW_RENDERER.GRAPH_FILTERED_EMPTY'),
      filteredEmptyDesc: t('VIEW_RENDERER.GRAPH_FILTERED_EMPTY_DESC'),
      filterClear: t('VIEW_RENDERER.GRAPH_FILTER_CLEAR'),
      canvasLabel: t('VIEW_RENDERER.GRAPH_TITLE'),
      zoomIn: t('VIEW_RENDERER.GRAPH_ZOOM_IN'),
      zoomOut: t('VIEW_RENDERER.GRAPH_ZOOM_OUT'),
      zoomReset: t('VIEW_RENDERER.GRAPH_ZOOM_RESET'),
      untitled: t('VIEW_RENDERER.UNTITLED_ENTITY'),
      tombstone: t('VIEW_RENDERER.GRAPH_TOMBSTONE_ANNOUNCEMENT'),
      listCaption: t('VIEW_RENDERER.GRAPH_LIST_CAPTION'),
      listCaptionTruncated: (vars) => t('VIEW_RENDERER.GRAPH_LIST_CAPTION_TRUNCATED', vars),
      columnName: t('VIEW_RENDERER.GRAPH_LIST_COLUMN_NAME'),
      columnType: t('VIEW_RENDERER.GRAPH_LIST_COLUMN_TYPE'),
      columnDirection: t('VIEW_RENDERER.GRAPH_LIST_COLUMN_DIRECTION'),
      columnRelationship: t('VIEW_RENDERER.GRAPH_LIST_COLUMN_RELATIONSHIP'),
      columnRange: t('VIEW_RENDERER.GRAPH_LIST_COLUMN_RANGE'),
      columnConnected: t('VIEW_RENDERER.GRAPH_LIST_COLUMN_CONNECTED'),
      columnHop: t('VIEW_RENDERER.GRAPH_LIST_COLUMN_HOP'),
      directionOutgoing: t('VIEW_RENDERER.GRAPH_LIST_DIRECTION_OUTGOING'),
      directionIncoming: t('VIEW_RENDERER.GRAPH_LIST_DIRECTION_INCOMING'),
      focusMarker: t('VIEW_RENDERER.GRAPH_LIST_FOCUS'),
      rangeBoth: (vars) => t('VIEW_RENDERER.GRAPH_LIST_RANGE_BOTH', vars),
      rangeFrom: (vars) => t('VIEW_RENDERER.GRAPH_LIST_RANGE_FROM', vars),
      rangeUntil: (vars) => t('VIEW_RENDERER.GRAPH_LIST_RANGE_UNTIL', vars),
      // `count` drives i18next's plural selection, so it is passed as `count` and
      // not as a pre-formatted number — `GRAPH_LIST_WITHHELD` has `_one`/`_other`.
      withheld: (count) => t('VIEW_RENDERER.GRAPH_LIST_WITHHELD', { count }),
    }),
    [t]
  );
}

export function useGraphLegendLabels(): GraphLegendLabels {
  const { t } = useI18n('entities');
  return useMemo(
    () => ({
      timeAnchored: t('VIEW_RENDERER.GRAPH_LEGEND_TIME_ANCHORED'),
      truncation: t('VIEW_RENDERER.GRAPH_LEGEND_TRUNCATION'),
      click: t('VIEW_RENDERER.GRAPH_LEGEND_CLICK'),
      rowClick: t('VIEW_RENDERER.GRAPH_LEGEND_ROW_CLICK'),
      cap: (vars) => t('VIEW_RENDERER.GRAPH_CAP', vars),
    }),
    [t]
  );
}

export function useGraphFilterLabels(): GraphFilterLabels {
  const { t } = useI18n('entities');
  return useMemo(
    () => ({
      all: t('VIEW_RENDERER.GRAPH_FILTER_ALL'),
      relationships: t('VIEW_RENDERER.GRAPH_RELATIONSHIPS'),
      kinds: t('VIEW_RENDERER.GRAPH_FILTER_KINDS'),
    }),
    [t]
  );
}

/**
 * A node kind as words.
 *
 * The shared filter bar takes this as a prop because `asset` / `entity` / `segment` are
 * THIS platform's vocabulary, not the graph component's — and an unmapped kind falls
 * through to its own slug rather than to a blank chip, so a kind the backend adds
 * tomorrow is legible before anyone writes copy for it.
 */
export function useGraphKindLabel(): (kind: string) => string {
  const { t } = useI18n('entities');
  return useMemo(() => {
    const known: Record<string, string> = {
      entity: t('VIEW_RENDERER.GRAPH_KIND_ENTITY'),
      asset: t('VIEW_RENDERER.GRAPH_KIND_ASSET'),
      segment: t('VIEW_RENDERER.GRAPH_KIND_SEGMENT'),
    };
    return (kind: string) => known[kind] ?? kind;
  }, [t]);
}
