/**
 * DocsOutputs — the pinned version's output ports, live from the draft: name and
 * kind, Fires or Does not fire with the field that decides it, what the port is linked to,
 * and its declared fields with a Copy button per field, using the draft's Reference name.
 */

import { Button } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import type { NodeConnection, NodeFieldDescriptor } from '../../api/nodeTypes';
import { manifestAwareT } from '../../utils/manifestText';
import { fires } from '../../utils/nodeConditions';
import { nodeReference } from '../../utils/nodeReference';
import { CopyReferenceButton } from '../CopyReferenceButton';
import { conditionFields, tryCondition } from './panelText';

export interface DocsOutputsProps {
  outputs: readonly NodeConnection[];
  parameters: readonly NodeFieldDescriptor[];
  /** The draft's parameter values. */
  values: Record<string, unknown>;
  defaults: Record<string, unknown>;
  /** The draft's Reference name. */
  alias: string;
  /** The steps each port's edges lead to, by port name. */
  linkedTo: (port: string) => string[];
  /** Jump to the field a port's rule reads. */
  onChangeField: (name: string) => void;
}

const isErrorPort = (port: NodeConnection) =>
  (port.kinds ?? port.types ?? []).includes('error') || port.name === 'failure';

export function DocsOutputs({
  outputs,
  parameters,
  values,
  defaults,
  alias,
  linkedTo,
  onChangeField,
}: DocsOutputsProps) {
  const { t: rawT } = useI18n('workflows');
  const t = manifestAwareT(rawT);
  if (outputs.length === 0) {
    return (
      <p className="text-sm text-[var(--color-text-secondary)]">
        {rawT('NODE_PANEL.OUTPUTS.NONE')}
      </p>
    );
  }
  return (
    <ul className="flex flex-col gap-3">
      {outputs.map((port) => {
        const ruled = port.firesWhen !== undefined && port.firesWhen !== null;
        const firing = fires(port, values, defaults);
        const decider = ruled
          ? parameters.find(
              (p) => p.name === conditionFields(tryCondition(port.firesWhen) ?? { all: [] })[0]
            )
          : undefined;
        const fields = port.outputSchema ?? port.output_schema ?? [];
        const links = linkedTo(port.name);
        const kinds = (port.kinds ?? port.types ?? []).join(', ');
        return (
          <li
            key={port.name}
            data-port={port.name}
            className="rounded-lg border border-[var(--field-box-edge)] bg-[var(--field-box-bg)] p-3"
          >
            <div className="flex flex-wrap items-center gap-2">
              <span className="font-mono text-sm font-semibold">
                {port.label ? t(port.label) : port.name}
              </span>
              {kinds && (
                <span className="text-xs text-[var(--color-text-secondary)]">
                  {rawT('NODE_PANEL.OUTPUTS.KINDS', { kinds })}
                </span>
              )}
              {ruled && (
                <span
                  className={
                    firing
                      ? 'text-xs font-medium text-[var(--color-text)]'
                      : 'text-xs font-medium text-[var(--color-text-secondary)]'
                  }
                >
                  {rawT(firing ? 'NODE_PANEL.OUTPUTS.FIRES' : 'NODE_PANEL.OUTPUTS.DOES_NOT_FIRE')}
                </span>
              )}
              {ruled && decider && (
                <Button
                  variant="ghost"
                  size="sm"
                  className="h-auto px-1 py-0 text-xs"
                  onPress={() => onChangeField(decider.name)}
                >
                  {rawT('NODE_PANEL.FIELD.CHANGE_FIELD', { field: t(decider.label) })}
                </Button>
              )}
            </div>
            {port.description && (
              <p className="mt-1 text-xs text-[var(--color-text-secondary)]">
                {t(port.description)}
              </p>
            )}
            <p className="mt-1 text-xs text-[var(--color-text-secondary)]">
              {links.length
                ? rawT('NODE_PANEL.OUTPUTS.LINKED_TO', { steps: links.join(', ') })
                : rawT('NODE_PANEL.OUTPUTS.NOT_LINKED')}
            </p>
            {isErrorPort(port) ? (
              <p className="mt-2 text-xs text-[var(--color-text)]">
                {rawT('NODE_PANEL.OUTPUTS.FAILURE_FIELDS')}
              </p>
            ) : fields.length === 0 ? (
              <p className="mt-2 text-xs text-[var(--color-text-secondary)]">
                {rawT('NODE_PANEL.OUTPUTS.NO_FIELDS')}
              </p>
            ) : (
              // Every row uses the same three columns (field and type | description |
              // copy), so the descriptions line up down the port however long a path is.
              <ul className="mt-2 flex flex-col divide-y divide-[var(--field-box-edge)] border-t border-[var(--field-box-edge)]">
                {fields.map((field) => (
                  <li
                    key={field.path}
                    className="grid grid-cols-[minmax(0,11.5rem)_minmax(0,1fr)_auto] items-start gap-x-3 py-1.5 text-xs"
                  >
                    <span className="flex min-w-0 flex-col">
                      <code className="break-all font-mono text-[var(--color-text)]">
                        {field.path}
                      </code>
                      <span className="font-mono text-[11px] text-[var(--color-text-secondary)]">
                        {field.type}
                      </span>
                    </span>
                    <span className="min-w-0 text-[var(--color-text-secondary)]">
                      {field.description ? t(field.description) : null}
                      {field.type === 'array' && ` ${rawT('NODE_PANEL.OUTPUTS.LIST_WHOLE')}`}
                    </span>
                    <CopyReferenceButton reference={nodeReference(alias, field.path)} />
                  </li>
                ))}
              </ul>
            )}
          </li>
        );
      })}
    </ul>
  );
}
