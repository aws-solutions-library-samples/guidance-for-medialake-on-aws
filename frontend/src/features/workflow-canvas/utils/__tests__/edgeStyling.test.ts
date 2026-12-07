/**
 * edgeStyling — data-type edge colour + selection emphasis.
 */

import { describe, it, expect } from 'vitest';
import type { Edge } from '@xyflow/react';
import {
  edgeTypeColor,
  styleEdges,
  EDGE_BASE_OPACITY,
  EDGE_DIMMED_OPACITY,
  EDGE_BASE_WIDTH,
  EDGE_EMPHASIS_WIDTH,
  type StyleableNode,
} from '../edgeStyling';
import {
  handleColors,
  familyColors,
  dataTypeFamily,
  getHandleColor,
} from '../../config/handleColors';

const src: StyleableNode = {
  id: 'src',
  data: {
    config: {
      outputs: [
        { id: 'vid', type: 'video', label: 'Video', dataTypes: ['video'] },
        { id: 'aud', type: 'audio', label: 'Audio', dataTypes: ['audio'] },
      ],
    },
  } as StyleableNode['data'],
};
const single: StyleableNode = {
  id: 'single',
  data: {
    config: { outputs: [{ id: 'only', type: 'json', label: 'J', dataTypes: ['json'] }] },
  } as StyleableNode['data'],
};
const plain: StyleableNode = { id: 'plain' };

const e = (id: string, source: string, target: string, sourceHandle?: string): Edge =>
  ({ id, source, target, ...(sourceHandle ? { sourceHandle } : {}) }) as Edge;

describe('edgeTypeColor', () => {
  it('resolves the colour from the source handle it leaves', () => {
    expect(edgeTypeColor([src], e('1', 'src', 'x', 'vid'))).toBe(familyColors.video);
    expect(edgeTypeColor([src], e('2', 'src', 'x', 'aud'))).toBe(familyColors.audio);
  });

  it('needs no handle id when the source has exactly one output', () => {
    expect(edgeTypeColor([single], e('3', 'single', 'x'))).toBe(familyColors.text);
  });

  it('is undefined when the handle cannot be resolved (falls back to the theme)', () => {
    // Ambiguous: two outputs, no handle id.
    expect(edgeTypeColor([src], e('4', 'src', 'x'))).toBeUndefined();
    // Unknown handle id.
    expect(edgeTypeColor([src], e('5', 'src', 'x', 'ghost'))).toBeUndefined();
    // Source carries no config at all (legacy graph).
    expect(edgeTypeColor([plain], e('6', 'plain', 'x'))).toBeUndefined();
    // Source not on the canvas.
    expect(edgeTypeColor([src], e('7', 'missing', 'x', 'vid'))).toBeUndefined();
  });
});

describe('styleEdges', () => {
  it('paints the type colour and a base weight with no selection', () => {
    const [styled] = styleEdges([src], [e('1', 'src', 'x', 'vid')]);
    expect(styled.style).toMatchObject({
      stroke: familyColors.video,
      strokeWidth: EDGE_BASE_WIDTH,
      opacity: EDGE_BASE_OPACITY,
    });
  });

  it('emphasises edges attached to the selection and fades the rest', () => {
    const nodes = [src, single];
    const edges = [e('a', 'src', 'mid', 'vid'), e('b', 'single', 'other')];
    const styled = styleEdges(nodes, edges, { selectedNodeIds: new Set(['src']) });
    expect(styled[0].style).toMatchObject({
      strokeWidth: EDGE_EMPHASIS_WIDTH,
      opacity: EDGE_BASE_OPACITY,
    });
    expect(styled[1].style).toMatchObject({
      strokeWidth: EDGE_BASE_WIDTH,
      opacity: EDGE_DIMMED_OPACITY,
    });
  });

  it('treats an edge INTO the selection as attached too', () => {
    const styled = styleEdges([src], [e('a', 'src', 'sel', 'vid')], {
      selectedNodeIds: new Set(['sel']),
    });
    expect(styled[0].style).toMatchObject({ strokeWidth: EDGE_EMPHASIS_WIDTH });
  });

  it("preserves a caller's own style — derived links keep their dash and stroke", () => {
    const derived = {
      ...e('d', 'src', 'proc', 'vid'),
      style: { strokeDasharray: '4 4', stroke: 'var(--color-text-secondary)', strokeWidth: 1.5 },
    } as Edge;
    const [styled] = styleEdges([src], [derived]);
    expect(styled.style).toMatchObject({
      strokeDasharray: '4 4',
      stroke: 'var(--color-text-secondary)',
      strokeWidth: 1.5,
    });
  });
});

describe('data-type families', () => {
  it('keeps the media essences individually distinct', () => {
    const media = [getHandleColor('video'), getHandleColor('audio'), getHandleColor('image')];
    expect(new Set(media).size).toBe(3);
  });

  it('classifies the real manifest types the UI used to not know about', () => {
    // These are all declared by shipped manifests and previously fell through to
    // the `data` colour, which is why a well-typed graph looked monochrome.
    expect(dataTypeFamily('s3_uri')).toBe('reference');
    expect(dataTypeFamily('component')).toBe('reference');
    expect(dataTypeFamily('async_job_handle')).toBe('job');
    expect(dataTypeFamily('async_job_result')).toBe('job');
    expect(dataTypeFamily('manifest')).toBe('structured');
    expect(dataTypeFamily('asset_metadata')).toBe('structured');
    expect(dataTypeFamily('face_clusters')).toBe('analysis');
    expect(dataTypeFamily('review_decision')).toBe('analysis');
    expect(dataTypeFamily('document')).toBe('text');
  });

  it('separates textual payloads from structured data', () => {
    expect(getHandleColor('text')).not.toBe(getHandleColor('data'));
    expect(dataTypeFamily('json')).toBe('text');
    expect(dataTypeFamily('metadata')).toBe('structured');
  });

  it('resolves an unknown type to the neutral grey, not to data yellow', () => {
    // A typo or a brand-new type should look unknown rather than quietly claim
    // to be structured data.
    expect(dataTypeFamily('totally_new_type')).toBe('any');
    expect(getHandleColor('totally_new_type')).toBe(familyColors.any);
    expect(getHandleColor('totally_new_type')).not.toBe(familyColors.structured);
    expect(getHandleColor(undefined)).toBe(familyColors.any);
  });

  it('keeps error saturated and distinct from every payload family', () => {
    const payloads = (
      [
        'video',
        'audio',
        'image',
        'text',
        'structured',
        'reference',
        'job',
        'analysis',
        'any',
      ] as const
    ).map((f) => familyColors[f]);
    expect(payloads).not.toContain(familyColors.error);
  });

  it('no data-type colour collides with a category colour', async () => {
    // The two palettes speak about different dimensions (what flows through a
    // port vs what kind of node this is); sharing hex values made a colour
    // ambiguous. `error` is deliberately saturated and excluded.
    const { categoryColors } = await import('../../config/categoryColors');
    const categories = new Set(Object.values(categoryColors));
    const collisions = Object.entries(handleColors)
      .filter(([family]) => family !== 'error')
      .filter(([, hex]) => categories.has(hex))
      .map(([family]) => family);
    expect(collisions).toEqual([]);
  });
});
