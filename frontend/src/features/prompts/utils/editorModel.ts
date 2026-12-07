/**
 * Draft-editor state model.
 *
 * The wire shapes in `../types` are arrays of plain objects. The editor needs a
 * stable React identity per row that survives reorder and removal — a segment's
 * `segmentId` is author-editable and a slot's `name` starts empty, so neither can
 * serve as a key, and an index key mis-associates a row's uncommitted textarea
 * text with its neighbour the moment a row above it is deleted.
 *
 * So every editable list is held as `Keyed<T>` and unwrapped on save. `order` is
 * likewise not hand-edited: it is re-stamped from list position, which is what
 * the move-up/down buttons actually mean.
 */

import type {
  DraftContentInput,
  InvocationContext,
  ModalityIo,
  OutputContract,
  PromptCategory,
  PromptContent,
  PromptSegment,
  PromptSlot,
  SegmentDefinition,
  TemplateVariable,
  ToolBinding,
  SegmentTimeSource,
} from '../types';

/** A list row with an identity independent of its (editable) contents. */
export interface Keyed<T> {
  key: string;
  value: T;
}

/** `outputContract` with its nested list keyed for the editor. */
export interface EditorOutputContract extends Omit<OutputContract, 'segmentDefinitions'> {
  segmentDefinitions: Keyed<SegmentDefinition>[];
}

/** `invocationContext` with its nested list keyed for the editor. */
export interface EditorInvocationContext extends Omit<InvocationContext, 'toolBindings'> {
  toolBindings: Keyed<ToolBinding>[];
}

export interface EditorState {
  /**
   * Author-declared, unlike `capabilityRequirements`.
   *
   * `PUT .../draft` is a full replace and `category` defaults to `"chat"`, so the
   * editor has to round-trip it or every save silently re-categorises the prompt.
   */
  category: PromptCategory;
  modalityIo: ModalityIo;
  segments: Keyed<PromptSegment>[];
  templateVariables: Keyed<TemplateVariable>[];
  slots: Keyed<PromptSlot>[];
  /** `null` means "no output contract" — a valid, common state. */
  outputContract: EditorOutputContract | null;
  invocationContext: EditorInvocationContext;
}

let counter = 0;

/**
 * A fresh row key.
 *
 * Uses `crypto.randomUUID()` where available (every browser this app supports)
 * with a monotonic counter fallback so tests running in a bare environment still
 * get unique keys rather than colliding on `''`.
 */
export function newKey(prefix = 'row'): string {
  counter += 1;
  const random =
    typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function'
      ? crypto.randomUUID()
      : String(counter);
  return `${prefix}-${random}`;
}

function keyAll<T>(items: readonly T[] | undefined, prefix: string): Keyed<T>[] {
  return (items ?? []).map((value) => ({ key: newKey(prefix), value }));
}

function unkeyAll<T>(items: readonly Keyed<T>[]): T[] {
  return items.map((item) => item.value);
}

// Defaults for newly added rows

/**
 * A new text segment.
 *
 * Defaults to `role: 'user'`: a `system` segment on its own sets
 * `needsRoles`, which narrows the eligible destinations, so the author should opt
 * into that rather than inherit it.
 */
export function blankSegment(index: number): PromptSegment {
  return {
    segmentId: `segment_${index + 1}`,
    role: 'user',
    contentType: 'text',
    templateBody: '',
    order: index,
    conditional: null,
    cacheable: false,
    entityRefs: [],
  };
}

export function blankSlot(): PromptSlot {
  return {
    name: '',
    type: 'string',
    sourceBinding: 'user_input',
    piiPolicy: 'allow',
    required: false,
  };
}

/**
 * A new template variable.
 *
 * `frozen: true` and `required: true` match the backend defaults — a template
 * variable is sealed into the published version, and publish refuses to seal an
 * unbound required one, which is exactly the signal an importer needs.
 */
export function blankTemplateVariable(): TemplateVariable {
  return {
    name: '',
    substituteInto: '',
    value: null,
    description: '',
    required: true,
    frozen: true,
  };
}

export function blankSegmentDefinition(): SegmentDefinition {
  return { name: '', prompt: '', fields: {}, timeRanges: [], maxTokens: null, coverage: 'sparse' };
}

export function blankToolBinding(): ToolBinding {
  return { name: '', description: '', inputSchema: null, schemaRef: null };
}

export function blankOutputContract(): EditorOutputContract {
  return {
    schemaRef: null,
    jsonSchema: null,
    enforcementMode: 'native_structured_output',
    onUnsupported: 'reject_destination',
    passCount: 1,
    segmentDefinitions: [],
  };
}

export function blankInvocationContext(): EditorInvocationContext {
  return {
    invocationMode: 'single_shot',
    historyPolicy: { kind: 'none', window: null },
    toolBindings: [],
    guardrailRef: null,
  };
}

// Seed / serialize

/** Build editor state from a draft (or a version being viewed read-only). */
export function toEditorState(content: PromptContent | undefined): EditorState {
  const contract = content?.outputContract ?? null;
  const invocation = content?.invocationContext;
  return {
    category: content?.category ?? 'chat',
    modalityIo: content?.modalityIo ?? { input: [], output: [] },
    segments: keyAll(content?.segments, 'seg'),
    templateVariables: keyAll(content?.templateVariables, 'tvar'),
    slots: keyAll(content?.slots, 'slot'),
    outputContract: contract
      ? {
          ...contract,
          segmentDefinitions: keyAll(contract.segmentDefinitions, 'segdef'),
        }
      : null,
    invocationContext: invocation
      ? { ...invocation, toolBindings: keyAll(invocation.toolBindings, 'tool') }
      : blankInvocationContext(),
  };
}

/**
 * Serialize editor state into the `PUT .../draft` body.
 *
 * `order` is re-stamped from list position. `capabilityRequirements` is the one
 * omission: it is derived from the content at save and publish, and the request
 * model forbids unknown keys, so echoing it back would be a 422.
 */
export function toDraftContent(state: EditorState): DraftContentInput {
  const contract = state.outputContract;
  return {
    category: state.category,
    modalityIo: state.modalityIo,
    segments: state.segments.map((item, index) => ({ ...item.value, order: index })),
    templateVariables: unkeyAll(state.templateVariables),
    slots: unkeyAll(state.slots),
    outputContract: contract
      ? { ...contract, segmentDefinitions: unkeyAll(contract.segmentDefinitions) }
      : null,
    invocationContext: {
      ...state.invocationContext,
      toolBindings: unkeyAll(state.invocationContext.toolBindings),
    },
  };
}

// List helpers

export function patchAt<T>(items: Keyed<T>[], key: string, patch: Partial<T>): Keyed<T>[] {
  return items.map((item) =>
    item.key === key ? { ...item, value: { ...item.value, ...patch } } : item
  );
}

export function removeAt<T>(items: Keyed<T>[], key: string): Keyed<T>[] {
  return items.filter((item) => item.key !== key);
}

export function appendRow<T>(items: Keyed<T>[], value: T, prefix: string): Keyed<T>[] {
  return [...items, { key: newKey(prefix), value }];
}

/** Move a row by `delta` positions, clamped to the list bounds. */
export function moveRow<T>(items: Keyed<T>[], key: string, delta: number): Keyed<T>[] {
  const from = items.findIndex((item) => item.key === key);
  if (from === -1) return items;
  const to = from + delta;
  if (to < 0 || to >= items.length) return items;
  const next = [...items];
  const [moved] = next.splice(from, 1);
  next.splice(to, 0, moved);
  return next;
}

/** A contract enabled from scratch defaults to native structured output + inline schema. */
export function newContract(): EditorOutputContract {
  return {
    schemaRef: null,
    jsonSchema: null,
    enforcementMode: 'native_structured_output',
    onUnsupported: 'reject_destination',
    passCount: 1,
    segmentDefinitions: [],
  };
}

/**
 * The contract for a time source. Video: the definitions ARE the Pegasus request, one
 * billed pass each. Transcript: one text-model call; the timelines, the cue-time rule and
 * the answer schema are generated from the definitions, so no schema is authored.
 */
export function forTimeSource(
  contract: EditorOutputContract,
  timeSource: SegmentTimeSource
): EditorOutputContract {
  return timeSource === 'transcript_cues'
    ? {
        ...contract,
        timeSource,
        enforcementMode: 'native_structured_output',
        passCount: 1,
        jsonSchema: null,
        schemaRef: null,
      }
    : {
        ...contract,
        timeSource,
        enforcementMode: 'segment_definition_array',
        passCount: Math.max(1, contract.segmentDefinitions.length),
      };
}
