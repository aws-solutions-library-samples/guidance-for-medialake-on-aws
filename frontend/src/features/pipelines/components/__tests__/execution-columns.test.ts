import { describe, it, expect } from 'vitest';
import { shortExecutionId, formatDuration, buildExecutionColumns } from '../execution-columns';

describe('shortExecutionId', () => {
  it('shows the last-16 suffix with a leading ellipsis (prefix is shared)', () => {
    const id = '38b95769-c06c-44f8-b0aa-99b3659a0540-617c4f34c85e72a8';
    expect(shortExecutionId(id)).toBe('…-617c4f34c85e72a8');
  });

  it('returns the id unchanged when shorter than the tail', () => {
    expect(shortExecutionId('short')).toBe('short');
  });
});

describe('formatDuration', () => {
  it('formats seconds, minutes, and null', () => {
    expect(formatDuration(42)).toBe('42s');
    expect(formatDuration(90)).toBe('1m 30s');
    expect(formatDuration(120)).toBe('2m');
    expect(formatDuration(undefined)).toBe('—');
  });
});

describe('column layout', () => {
  const t = (key: string) => key;
  const cols = buildExecutionColumns(t);
  const meta = (id: string) =>
    (cols.find((c) => c.id === id)?.meta ?? {}) as { align?: string; width?: number | string };

  it('leaves Pipeline as the only left-aligned column', () => {
    // It is the row's identity, and a ragged left edge is what makes a list scannable.
    expect(meta('pipeline').align).toBeUndefined();
    for (const id of [
      'pipelineVersion',
      'assets',
      'status',
      'startTime',
      'endTime',
      'duration',
      'trigger',
      'executionId',
    ]) {
      expect(meta(id).align).toBe('center');
    }
  });

  it('gives Pipeline, File and Error the flexible tracks and bounds the rest', () => {
    // The columns whose text varies in length share what is left; the columns
    // whose text has a known width get exactly that width, so none of them wraps
    // a row to two lines.
    expect(meta('pipeline').width).toBe('minmax(0, 2.5fr)');
    expect(meta('file').width).toBe('minmax(0, 2fr)');
    expect(meta('error').width).toBe('minmax(0, 2fr)');
    for (const id of ['pipelineVersion', 'assets', 'status']) {
      expect(typeof meta(id).width).toBe('number');
      expect(meta(id).width as number).toBeLessThanOrEqual(128);
    }
  });

  it('sizes Duration for its sortable header and Trigger for its longest label', () => {
    // Measured on dev4: the "DURATION" header with its sort icon was cut at 128px,
    // and "Connectors — Object ingested" is 200px plus 32px of cell padding.
    expect(meta('duration').width).toBe(152);
    expect(meta('trigger').width).toBe(236);
  });

  it('sizes Started/Ended for a timestamp WITH seconds', () => {
    // The formatted string measures 174px + 32px padding, so the previous 200px track
    // wrapped it. Keep these in step with TIMESTAMP_FORMAT.
    expect(meta('startTime').width).toBe(216);
    expect(meta('endTime').width).toBe(216);
  });

  it('keeps every sortable column pointing at a backend field', () => {
    // Adding align/width must not disturb the sortability contract: a column is
    // sortable iff it declares meta.sortField.
    const sortable = cols.filter(
      (c) => (c.meta as { sortField?: string } | undefined)?.sortField != null
    );
    expect(sortable.map((c) => c.id)).toEqual([
      'pipeline',
      'status',
      'startTime',
      'endTime',
      'duration',
    ]);
  });

  it('sorts Pipeline by name, the companion to filtering by pipeline', () => {
    // Having narrowed the list to a few pipelines, "show me them one block at a time"
    // is the next question. The field must be `pipeline_name` (not `pipeline_id`, which
    // would group by an opaque id, and not `pipelineName`, which is the camelCase row
    // key rather than the backend's field) and must appear in
    // `_EXECUTION_SORT_SPEC` in backend/src/pipelines/infra/search_client.py.
    const sortField = (cols.find((c) => c.id === 'pipeline')?.meta as { sortField?: string })
      .sortField;
    expect(sortField).toBe('pipeline_name');
  });

  it('places rows with no pipeline name last, in both directions', () => {
    // `pipeline_name` is OPTIONAL in the projection
    // (`playback_state.build_state_document` writes it via `item.get(...)`), so a run
    // can reach the index without one. Stating the placement beats relying on the
    // datastore default: an unnamed row leading an A–Z sort reads as a broken sort, and
    // the cell shows nothing that would explain it.
    const meta = cols.find((c) => c.id === 'pipeline')?.meta as { sortNulls?: string };
    expect(meta.sortNulls).toBe('last');
  });
});
