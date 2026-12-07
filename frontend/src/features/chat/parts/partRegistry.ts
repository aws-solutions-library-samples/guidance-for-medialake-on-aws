/**
 * MessagePartRegistry — part types to their renderers (FE "Component
 * inventory" #25).
 *
 * A part is looked up by `type` and the major version of its schema, so a
 * breaking schema change can ship a new renderer next to the old one. A part
 * with no renderer falls back to `UnsupportedPart`, never to nothing.
 */
import type { ComponentType } from 'react';

/** The part envelope (contracts/agent-message-parts/envelope.schema.json). */
export interface MessagePart {
  id: string;
  type: string;
  version: string;
  payload: Record<string, unknown>;
}

export interface PartProps {
  part: MessagePart;
}

export type PartComponent = ComponentType<PartProps>;

const registry = new Map<string, PartComponent>();

/** The major version of a semver string ("1.2.0" -> "1"); "0" when unparsable. */
export function majorOf(version: string | undefined): string {
  const major = String(version ?? '').split('.')[0];
  return /^\d+$/.test(major) ? major : '0';
}

export function partKey(type: string, version: string): string {
  return `${type}@${majorOf(version)}`;
}

/** Register a renderer for one part type and major version. */
export function registerPart(type: string, major: string | number, component: PartComponent): void {
  registry.set(`${type}@${major}`, component);
}

/** The renderer for a part, or undefined when none is registered. */
export function resolvePart(
  part: Pick<MessagePart, 'type' | 'version'>
): PartComponent | undefined {
  return registry.get(partKey(part.type, part.version));
}

/** True when a value has the shape of a part envelope. */
export function isMessagePart(value: unknown): value is MessagePart {
  if (!value || typeof value !== 'object') return false;
  const v = value as Record<string, unknown>;
  return (
    typeof v.type === 'string' &&
    typeof v.version === 'string' &&
    !!v.payload &&
    typeof v.payload === 'object'
  );
}

/** Tests only: drop every registration. */
export function clearPartRegistry(): void {
  registry.clear();
}
