/**
 * Handle kinds — the client's mirror of `backend/src/nodes/domain/handles.py`.
 *
 * One module owns what a port carries and whether two ports may connect, so the
 * canvas, the palette, the hover cards and the drag feedback cannot drift from
 * each other or from the server. The rules here are the same four sentences the
 * backend states, in the same order, and the wording shown to a user comes from
 * `KIND_BLURBS` rather than being re-phrased per component.
 *
 * Why glyphs and not more colour: there were 45 legacy type strings against 9
 * colours, so colour could only ever name a family, never answer "will this
 * connect". Ten kinds, each with a shape as well as a colour, is legible at 12px,
 * survives colour-blindness, and reads the same in both themes.
 */

import type { LucideIcon } from 'lucide-react';
import {
  AlertTriangle,
  Braces,
  FileAudio,
  FileText,
  FileVideo,
  Hourglass,
  Image as ImageIcon,
  Link2,
  Play,
  Shapes,
} from 'lucide-react';

/** The closed vocabulary. Anything more specific is a `shape`, not a kind. */
export const HANDLE_KINDS = [
  'trigger',
  'media',
  'image',
  'video',
  'audio',
  'text',
  'data',
  'reference',
  'job',
  'error',
  'any',
] as const;

export type HandleKind = (typeof HANDLE_KINDS)[number];

export function isHandleKind(value: string): value is HandleKind {
  return (HANDLE_KINDS as readonly string[]).includes(value);
}

/** `media` is the supertype of the three essence kinds, in both directions. */
const MEDIA_SUBKINDS: ReadonlySet<HandleKind> = new Set(['image', 'video', 'audio']);

/** Connect only to themselves — not even to `any`. */
const EXCLUSIVE_KINDS: ReadonlySet<HandleKind> = new Set(['trigger', 'error']);

/** One line per kind, shown in the legend and the port hover card. */
export const KIND_BLURBS: Record<HandleKind, string> = {
  trigger: 'Starts the pipeline. Carries no data.',
  media: 'Media essence — an image, video or audio file.',
  image: 'An image file.',
  video: 'A video file.',
  audio: 'An audio file.',
  text: 'Text — a transcript, caption, document or prompt.',
  data: 'A structured record. Its fields are listed below.',
  reference: 'A pointer to something stored elsewhere.',
  job: 'Async job control — a handle to wait on, or its completion.',
  error: 'A failure path. Connects only to an error input.',
  any: 'Anything. This port does not constrain what it accepts.',
};

/** Glyph per kind. Shape carries the meaning; colour reinforces it. */
export const KIND_ICONS: Record<HandleKind, LucideIcon> = {
  trigger: Play,
  media: FileVideo,
  image: ImageIcon,
  video: FileVideo,
  audio: FileAudio,
  text: FileText,
  data: Braces,
  reference: Link2,
  job: Hourglass,
  error: AlertTriangle,
  any: Shapes,
};

/**
 * Colour per kind, from the theme's own tokens where one fits. Ten values, so a
 * legend fits on one line and two adjacent kinds are actually distinguishable —
 * unlike the 45-string palette this replaces.
 */
export const KIND_COLORS: Record<HandleKind, string> = {
  trigger: '#f97316', // orange — the one thing that starts a run
  media: '#a855f7', // purple — essence, unspecified
  image: '#ec4899', // pink
  video: '#ef4444', // red
  audio: '#8b5cf6', // violet
  text: '#06b6d4', // cyan
  data: '#eab308', // yellow — structured records, the most common payload
  reference: '#14b8a6', // teal — points elsewhere
  job: '#f59e0b', // amber — control, not payload
  error: '#dc2626', // red-600, matching the status palette
  any: '#94a3b8', // slate — honestly unconstrained
};

/** A port, as the client sees it after the contract change. */
export interface PortDescriptor {
  name: string;
  kinds: HandleKind[];
  shape?: string | null;
  label: string;
  description?: string | null;
  required?: boolean;
  maxConnections?: number;
  outputSchema?: OutputFieldDescriptor[];
}

export interface OutputFieldDescriptor {
  path: string;
  type: string;
  description: string;
  example?: string | null;
}

/** The kind whose glyph and colour the UI draws. */
export function primaryKind(port: { kinds?: string[] }): HandleKind {
  const first = port.kinds?.[0];
  return first && isHandleKind(first) ? first : 'any';
}

/**
 * Read a port from whatever the catalog returned.
 *
 * Tolerates the pre-contract shape (`types: string[]`) so a canvas open against
 * a catalog seeded before the migration still renders: the first canonical
 * entry becomes the kind and a trailing non-canonical entry becomes the shape,
 * which is exactly how `derived_types` composes the mirror.
 */
export function toPort(raw: {
  /** Catalog handles use `name`; the canvas's own HandleConfig uses `id`. */
  name?: string;
  id?: string;
  kinds?: string[];
  shape?: string | null;
  types?: string[];
  label?: string | null;
  description?: string | null;
  required?: boolean;
  maxConnections?: number;
  max_connections?: number;
  outputSchema?: OutputFieldDescriptor[];
  output_schema?: OutputFieldDescriptor[];
  /** The canvas's HandleConfig carries the derived mirror under this name. */
  dataTypes?: string[];
}): PortDescriptor {
  let kinds: HandleKind[] = (raw.kinds ?? []).filter(isHandleKind);
  let shape = raw.shape ?? null;
  if (kinds.length === 0) {
    const legacy = raw.types ?? raw.dataTypes ?? [];
    kinds = legacy.filter(isHandleKind);
    if (!shape) shape = legacy.find((t) => !isHandleKind(t)) ?? null;
    if (kinds.length === 0) kinds = ['any'];
  }
  return {
    name: raw.name ?? raw.id ?? '',
    kinds,
    shape,
    label: raw.label || raw.name || raw.id || '',
    description: raw.description ?? null,
    required: raw.required,
    maxConnections: raw.maxConnections ?? raw.max_connections,
    outputSchema: raw.outputSchema ?? raw.output_schema ?? [],
  };
}

/** Whether one source kind may feed one target kind. The backend's four rules. */
export function kindsCompatible(source: HandleKind, target: HandleKind): boolean {
  if (source === target) return true;
  if (EXCLUSIVE_KINDS.has(source) || EXCLUSIVE_KINDS.has(target)) return false;
  if (source === 'any' || target === 'any') return true;
  if (source === 'media' && MEDIA_SUBKINDS.has(target)) return true;
  return target === 'media' && MEDIA_SUBKINDS.has(source);
}

/** Some kind on each side must connect, and declared shapes must match. */
export function portsCompatible(source: PortDescriptor, target: PortDescriptor): boolean {
  if (!source.kinds.some((s) => target.kinds.some((t) => kindsCompatible(s, t)))) return false;
  if (source.shape && target.shape) return source.shape === target.shape;
  return true;
}

export interface PortRejection {
  code: 'HANDLE_KIND_EXCLUSIVE' | 'HANDLE_KIND_MISMATCH' | 'HANDLE_SHAPE_MISMATCH';
  message: string;
}

function join(kinds: HandleKind[]): string {
  if (kinds.length === 1) return kinds[0];
  return `${kinds.slice(0, -1).join(', ')} or ${kinds[kinds.length - 1]}`;
}

/**
 * `null` when allowed; otherwise why not, naming both sides — the sentence the
 * drag feedback and the toast both show.
 */
export function explainPorts(source: PortDescriptor, target: PortDescriptor): PortRejection | null {
  const srcExclusive = source.kinds.find((k) => EXCLUSIVE_KINDS.has(k));
  const tgtExclusive = target.kinds.find((k) => EXCLUSIVE_KINDS.has(k));
  if (srcExclusive || tgtExclusive) {
    if (source.kinds.join() !== target.kinds.join()) {
      const kind = srcExclusive ?? tgtExclusive;
      return {
        code: 'HANDLE_KIND_EXCLUSIVE',
        message: `A ${kind} connects only to another ${kind} — ${source.label} carries ${join(
          source.kinds
        )}, ${target.label} accepts ${join(target.kinds)}.`,
      };
    }
    return null;
  }
  if (portsCompatible(source, target)) return null;
  if (!source.kinds.some((s) => target.kinds.some((t) => kindsCompatible(s, t)))) {
    return {
      code: 'HANDLE_KIND_MISMATCH',
      message: `${target.label} accepts ${join(target.kinds)}, and ${source.label} carries ${join(
        source.kinds
      )}.`,
    };
  }
  return {
    code: 'HANDLE_SHAPE_MISMATCH',
    message: `Both carry ${join(target.kinds)}, but ${target.label} expects ${
      target.shape
    } and ${source.label} carries ${source.shape}.`,
  };
}

/**
 * A node's contract in one line each, for the palette card and About-this-node:
 * what it needs, and what it gives.
 */
export function needsAndGives(
  inputs: PortDescriptor[],
  outputs: PortDescriptor[]
): { needs: string; gives: string } {
  const describe = (ports: PortDescriptor[]) =>
    ports
      .filter((p) => !p.kinds.includes('error'))
      .map((p) => `${p.label} (${join(p.kinds)}${p.shape ? `: ${p.shape}` : ''})`)
      .join(', ');
  return {
    needs: describe(inputs.filter((p) => !p.kinds.includes('trigger'))) || '—',
    gives: describe(outputs) || '—',
  };
}
