/**
 * Where a copying connector writes: the target connector and the path in its bucket.
 *
 * A type that declares `copy_target` names two top-level text settings. The create
 * wizard offers the first as a pick from the tenant's connectors of the allowed types,
 * and suggests the second. The service checks every rule again (same account, path
 * inside what the target watches, a versioned bucket); this module only offers choices
 * that can pass and a path that starts inside the target's scope.
 */
import type { NodeFieldDescriptor } from '@/features/workflow-canvas/api/nodeTypes';
import type { Connector, ConnectorSettings, CopyTargetDeclaration } from '../types';

type Values = ConnectorSettings;

/** Create refusals that name a copy-target setting, with their message keys (`settings`). */
export const COPY_TARGET_REFUSAL_KEYS: Readonly<Record<string, string>> = {
  COPY_TARGET_REQUIRED: 'CONNECTORS.COPY_TARGET.REFUSAL.REQUIRED',
  COPY_TARGET_NOT_FOUND: 'CONNECTORS.COPY_TARGET.REFUSAL.NOT_FOUND',
  COPY_TARGET_TYPE: 'CONNECTORS.COPY_TARGET.REFUSAL.TYPE',
  COPY_TARGET_ACCOUNT: 'CONNECTORS.COPY_TARGET.REFUSAL.ACCOUNT',
  COPY_TARGET_PREFIX: 'CONNECTORS.COPY_TARGET.REFUSAL.PREFIX',
  COPY_TARGET_OUTSIDE_SCOPE: 'CONNECTORS.COPY_TARGET.REFUSAL.OUTSIDE_SCOPE',
  COPY_TARGET_OVERLAP: 'CONNECTORS.COPY_TARGET.REFUSAL.OVERLAP',
  TARGET_BUCKET_NOT_VERSIONED: 'CONNECTORS.COPY_TARGET.REFUSAL.NOT_VERSIONED',
  TARGET_BUCKET_UNREADABLE: 'CONNECTORS.COPY_TARGET.REFUSAL.UNREADABLE',
};

/** The translated message for a create refusal by its error code, when it has one. */
export function refusalMessageKey(code: string | undefined): string | undefined {
  return code ? COPY_TARGET_REFUSAL_KEYS[code] : undefined;
}

/**
 * The connectors a copying connector may write into: a live connector of an allowed
 * type, on a bucket of this account, reached without an assumed role.
 */
export function copyTargetCandidates(
  connectors: readonly Connector[] | undefined,
  declaration: Pick<CopyTargetDeclaration, 'targetTypes'> | null | undefined
): Connector[] {
  const types = new Set(declaration?.targetTypes ?? []);
  return (connectors ?? []).filter((connector) => {
    if (!types.has(connector.connectorType)) return false;
    if (connector.satelliteId || connector.satelliteMode) return false;
    return !(connector.config as { iamRoleArn?: unknown } | undefined)?.iamRoleArn;
  });
}

/** The target offered first: the managed intake connector, when the tenant has one. */
export function defaultCopyTarget(candidates: readonly Connector[]): Connector | undefined {
  return candidates.find((connector) => connector.ownership === 'managed');
}

/**
 * The folder a new copying connector starts from: its type's name, then 8 random hex
 * characters, so two connectors of one type on one target never get the same default
 * path (the service refuses overlapping paths). Made once per wizard.
 */
export function newCopyFolder(
  connectorType: string,
  randomBytes: (n: number) => Uint8Array = (n) => crypto.getRandomValues(new Uint8Array(n))
): string {
  const hex = Array.from(randomBytes(4), (b) => b.toString(16).padStart(2, '0')).join('');
  return connectorType ? `${connectorType}/${hex}` : hex;
}

/**
 * A path to start from: inside the tenant's shared area of a managed bucket, else inside
 * the prefix the target watches. `folder` (from `newCopyFolder`) keeps each connector's
 * copies under a path of their own, and the path always ends in `/`.
 */
export function suggestedCopyPrefix(
  target: Connector | undefined,
  tenantId: string | null | undefined,
  folder: string
): string {
  if (!target) return '';
  const parts = folder
    .split('/')
    .map((part) => part.replace(/[^A-Za-z0-9._-]/g, ''))
    .filter((part) => part && part !== '.' && part !== '..');
  const leaf = parts.length ? `${parts.join('/')}/` : '';
  if (target.ownership === 'managed') return tenantId ? `shared/${tenantId}/${leaf}` : '';
  const watched = (target.config as { prefix?: unknown } | undefined)?.prefix;
  return `${typeof watched === 'string' ? watched : ''}${leaf}`;
}

/**
 * The declaration's parameters with the target connector setting turned into a pick from
 * `candidates` (the setting stays the connector id the service stores). Everything else
 * is left as declared.
 */
export function withCopyTargetPicker(
  parameters: readonly NodeFieldDescriptor[],
  declaration: Pick<CopyTargetDeclaration, 'connector'> | null | undefined,
  candidates: readonly Connector[],
  labelOf: (connector: Connector) => string
): NodeFieldDescriptor[] {
  if (!declaration) return [...parameters];
  return parameters.map((field) =>
    field.name === declaration.connector
      ? ({
          ...field,
          type: 'select',
          options: candidates.map((connector) => ({
            value: connector.connectorId,
            label: labelOf(connector),
          })),
        } as NodeFieldDescriptor)
      : field
  );
}

/**
 * The values to start the form from: the declared defaults, plus the default target and
 * its suggested path while neither is set.
 */
export function withCopyTargetDefaults(
  defaults: Values,
  declaration: CopyTargetDeclaration | null | undefined,
  target: Connector | undefined,
  tenantId: string | null | undefined,
  folder: string
): Values {
  if (!declaration || !target) return defaults;
  const out: Values = { ...defaults };
  if (!out[declaration.connector]) out[declaration.connector] = target.connectorId;
  if (!out[declaration.prefix]) {
    out[declaration.prefix] = suggestedCopyPrefix(target, tenantId, folder);
  }
  return out;
}
