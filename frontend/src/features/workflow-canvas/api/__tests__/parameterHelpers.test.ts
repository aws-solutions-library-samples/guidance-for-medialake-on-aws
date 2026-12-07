/**
 * Parameter helpers: the one declared shape, read for the form and for defaults.
 */
import { describe, expect, it } from 'vitest';
import {
  formParameters,
  nodeVersionParameters,
  parameterDefaults,
  parametersFromLegacyFields,
  type NodeFieldDescriptor,
} from '../nodeTypes';

const wired = (name: string): NodeFieldDescriptor =>
  ({ name, type: 'text', label: name, inputMode: 'wired' }) as NodeFieldDescriptor;
const text = (name: string, extra: Record<string, unknown> = {}): NodeFieldDescriptor =>
  ({ name, type: 'text', label: name, ...extra }) as NodeFieldDescriptor;

describe('formParameters', () => {
  it('drops wired parameters at every depth and keeps the rest in order', () => {
    const params: NodeFieldDescriptor[] = [
      text('a'),
      wired('payload_id'),
      {
        name: 'g',
        type: 'group',
        label: 'g',
        children: [text('b'), wired('c')],
      } as NodeFieldDescriptor,
      {
        name: 'cond',
        type: 'conditional',
        label: 'cond',
        thenFields: [wired('d'), text('e')],
        elseFields: [text('f')],
      } as NodeFieldDescriptor,
    ];
    const out = formParameters(params);
    expect(out.map((p) => p.name)).toEqual(['a', 'g', 'cond']);
    expect((out[1] as { children: NodeFieldDescriptor[] }).children.map((c) => c.name)).toEqual([
      'b',
    ]);
    const cond = out[2] as { thenFields: NodeFieldDescriptor[]; elseFields: NodeFieldDescriptor[] };
    expect(cond.thenFields.map((c) => c.name)).toEqual(['e']);
    expect(cond.elseFields.map((c) => c.name)).toEqual(['f']);
    // The input is not mutated.
    expect((params[2] as { children: NodeFieldDescriptor[] }).children).toHaveLength(2);
  });
});

describe('parameterDefaults', () => {
  it('collects declared defaults, including falsy ones, and skips undeclared', () => {
    expect(
      parameterDefaults([
        text('a', { default: 0 }),
        text('b', { default: false }),
        text('c', { default: '' }),
        text('d'),
      ])
    ).toEqual({ a: 0, b: false, c: '' });
  });
});

/**
 * The absences that reach these helpers from a real deployment.
 *
 * `NodeVersion.parameters` was typed as required, so nothing forced a call site to consider
 * it missing — and it IS missing: a version record published before the `parameters` shape describes its inputs
 * with `fields` + `defaultValues` and carries no `parameters` key at all. `GET
 * nodes/{id}/versions/{v}` returned exactly that for every node on a live deployment.
 *
 * Both helpers then walked straight into `for (const p of undefined)`. Minified, that reads
 * "t is not iterable", and because the node settings surface has no boundary of its own it
 * escaped to the canvas boundary — so opening the gear on ANY node replaced the whole canvas
 * with an error screen.
 */
describe('absent parameter collections', () => {
  it('formParameters treats a missing list as empty rather than throwing', () => {
    expect(formParameters(undefined)).toEqual([]);
  });

  it('parameterDefaults treats a missing list as empty rather than throwing', () => {
    expect(parameterDefaults(undefined)).toEqual({});
  });

  it('recurses safely into a group with no children', () => {
    // A `group` is the shape that made this more than a top-level guard: the recursion
    // re-enters with `p.children`, which the wire does not guarantee either.
    const group = { name: 'g', type: 'group', label: 'g' } as NodeFieldDescriptor;
    expect(formParameters([group])).toEqual([{ ...group, children: [] }]);
  });

  it('recurses safely into a conditional with no branches', () => {
    const cond = { name: 'c', type: 'conditional', label: 'c' } as NodeFieldDescriptor;
    expect(formParameters([cond])).toEqual([{ ...cond, thenFields: [], elseFields: [] }]);
  });

  it('keeps sibling parameters when one branch is absent', () => {
    // The failure mode worth pinning: one malformed descriptor must not cost the reader
    // every other field on the node.
    const params = [
      text('keep_me'),
      { name: 'g', type: 'group', label: 'g' } as NodeFieldDescriptor,
    ];
    expect(formParameters(params).map((p) => p.name)).toEqual(['keep_me', 'g']);
  });
});

/**
 * Reading a legacy record as parameters, so such a deployment gets a WORKING form.
 *
 * Refusing to render left every node on that deployment unconfigurable, which is the same
 * outcome as the crash, only quieter. Every shape asserted here was taken from a live survey
 * of all 50 node versions (230 fields) rather than invented — including that `min` / `max` /
 * `step` arrive as strings and that most defaults live in the separate `defaultValues` map.
 */
describe('parametersFromLegacyFields', () => {
  it('reads a real frame-extract-plan field, defaults included', () => {
    // Verbatim from GET nodes/frame-extract-plan/versions/1.0.0.
    const params = parametersFromLegacyFields(
      [
        {
          name: 'assetId',
          type: 'text',
          label: 'Asset ID',
          required: true,
          supportsVariables: true,
          face: true,
          placeholder: '{{trigger.output.asset_id}}',
          description: 'Scopes the shared frames prefix.',
        },
      ],
      { assetId: '', fps: '4' }
    );
    expect(params).toEqual([
      {
        name: 'assetId',
        type: 'text',
        label: 'Asset ID',
        required: true,
        description: 'Scopes the shared frames prefix.',
        placeholder: '{{trigger.output.asset_id}}',
        default: '',
        face: true,
      },
    ]);
    // Dropped by the new shape and read by nothing: it must not ride along into the descriptor.
    expect('supportsVariables' in params[0]).toBe(false);
  });

  it('maps the three legacy types that have no name in the new shape', () => {
    // Counted across the deployment: checkbox (7), string (8), object (4).
    const params = parametersFromLegacyFields([
      { name: 'async', type: 'checkbox', label: 'Asynchronous', defaultValue: false },
      { name: 'reviewId', type: 'string', label: 'Review' },
      { name: 'identityDecision', type: 'object', label: 'Decision Override' },
    ]);
    expect(params.map((p) => p.type)).toEqual(['boolean', 'text', 'json']);
  });

  it('coerces control CONSTRAINTS, which the records carry as strings', () => {
    // model-proxy@1.0.0's slider, verbatim. Strings here leave the control unusable.
    const [slider] = parametersFromLegacyFields([
      {
        name: 'output_quality',
        type: 'slider',
        label: 'Thumbnail Quality',
        min: '1',
        max: '100',
        step: '1',
        defaultValue: '82',
      },
    ]);
    expect(slider).toMatchObject({ type: 'slider', min: 1, max: 100, step: 1 });
  });

  it('does NOT coerce the default VALUE', () => {
    // `"4"` stays a string. Coercing it would make this form save a different payload than
    // the form it replaces, and handlers already parse what the old form wrote.
    const [fps] = parametersFromLegacyFields([{ name: 'fps', type: 'number', label: 'FPS' }], {
      fps: '4',
    });
    expect(fps.default).toBe('4');
  });

  it('prefers a declared default over the defaultValues map', () => {
    const [f] = parametersFromLegacyFields(
      [{ name: 'q', type: 'number', label: 'Q', defaultValue: 9 }],
      { q: 1 }
    );
    expect(f.default).toBe(9);
  });

  it('keeps a falsy default rather than falling through to the map', () => {
    const [f] = parametersFromLegacyFields(
      [{ name: 'async', type: 'checkbox', label: 'Async', defaultValue: false }],
      { async: true }
    );
    expect(f.default).toBe(false);
  });

  it('carries select options and the api-backed options source', () => {
    const params = parametersFromLegacyFields([
      {
        name: 'task_prompt_source',
        type: 'select',
        label: 'Source',
        required: true,
        options: [
          { label: 'Write inline', value: 'inline' },
          { label: 'From Prompts Service', value: 'prompt_service' },
        ],
      },
      {
        name: 'tools_allowed',
        type: 'multiselect',
        label: 'Allowed Tools',
        optionsSource: 'api:/agents/tools?fields=tool_id,name',
      },
    ]);
    expect(params[0]).toMatchObject({
      options: [{ value: 'inline' }, { value: 'prompt_service' }],
    });
    expect(params[1]).toMatchObject({ optionsSource: 'api:/agents/tools?fields=tool_id,name' });
  });

  it('carries visibleWhen, so dependent fields still hide', () => {
    const [f] = parametersFromLegacyFields([
      {
        name: 'task_prompt',
        type: 'textarea',
        label: 'Task Instructions',
        visibleWhen: { field: 'task_prompt_source', equals: 'inline' },
      },
    ]);
    expect(f.visibleWhen).toEqual({ field: 'task_prompt_source', equals: 'inline' });
  });

  it('renders an unknown type as text rather than dropping the field', () => {
    // Dropping it would silently discard that configuration on the next save.
    const [f] = parametersFromLegacyFields([{ name: 'odd', type: 'wat', label: 'Odd' }]);
    expect(f).toMatchObject({ name: 'odd', type: 'text' });
  });

  it('skips a nameless field and keeps the rest', () => {
    const params = parametersFromLegacyFields([
      { name: '', type: 'text', label: 'nope' },
      { name: 'ok', type: 'text', label: 'ok' },
    ]);
    expect(params.map((p) => p.name)).toEqual(['ok']);
  });

  it('falls back to the name when no label is declared', () => {
    const [f] = parametersFromLegacyFields([{ name: 'bare', type: 'text' }]);
    expect(f.label).toBe('bare');
  });
});

describe('nodeVersionParameters — one read path for both shapes', () => {
  const legacy = {
    fields: [{ name: 'fps', type: 'number', label: 'FPS' }],
    defaultValues: { fps: '4' },
  };

  it('prefers `parameters` when the record has them', () => {
    const v = { parameters: [text('modern')], ...legacy } as never;
    expect(nodeVersionParameters(v).map((p) => p.name)).toEqual(['modern']);
  });

  it('adapts legacy fields when parameters are absent', () => {
    expect(nodeVersionParameters(legacy as never).map((p) => p.name)).toEqual(['fps']);
  });

  it('adapts legacy fields when parameters are present but empty', () => {
    // An empty array is what a legacy record looks like once a defaulting serializer has
    // been through it, and it must not shadow the fields that are actually there.
    const v = { parameters: [], ...legacy } as never;
    expect(nodeVersionParameters(v).map((p) => p.name)).toEqual(['fps']);
  });

  it('returns nothing for a version that genuinely declares nothing', () => {
    expect(nodeVersionParameters({ parameters: [] } as never)).toEqual([]);
    expect(nodeVersionParameters(undefined)).toEqual([]);
    expect(nodeVersionParameters(null)).toEqual([]);
  });
});
