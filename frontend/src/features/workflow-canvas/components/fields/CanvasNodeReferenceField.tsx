/**
 * CanvasNodeReferenceField — pick another node ON THIS CANVAS by its instance id.
 *
 * Exists for `map-items.processor.node_instance_id`, which used to be a free-text
 * field: the author had to know an opaque id like `n_proc1`, and a typo only
 * surfaced as a deploy rejection. The picker lists the canvas' own nodes by their
 * friendly alias (with the id as secondary text), excludes the referencing node
 * itself, and marks nodes the compiler will refuse so an ineligible choice is
 * visible BEFORE deploy rather than after.
 *
 * Eligibility mirrors the backend's fail-closed rule: Lambda-backed,
 * `map_compatible !== false`, and an explicitly safe `write_scope`. The manifest
 * data needed to judge that is not on the canvas node, so this component only
 * applies the checks it can see locally (self-reference, triggers, other map
 * nodes) and leaves the authoritative decision to the deploy validation.
 *
 * Locally-ineligible nodes are ENFORCED, not merely labelled: they render
 * `aria-disabled` and cannot be selected by pointer or keyboard, with a hint
 * explaining why. They stay visible on purpose — a missing option tells an author
 * nothing, while a refused one tells them the node exists and is not usable here.
 */

import { useMemo } from 'react';
import { Label, Select, SelectItem } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import { useWorkflowStore } from '../../store';

export interface CanvasNodeReferenceFieldProps {
  /** Instance id of the node whose form this is — never offered as a choice. */
  ownInstanceId?: string;
  label: string;
  description?: string;
  required?: boolean;
  value: unknown;
  onChange: (value: unknown) => void;
  error?: string;
  showError?: boolean;
  labelId?: string;
  descriptionId?: string;
  errorId?: string;
  disabled?: boolean;
}

/** Node types that can never be a per-chunk processor. */
const INELIGIBLE_TYPES = new Set(['map-items', 'manual-trigger']);

export function CanvasNodeReferenceField({
  ownInstanceId,
  label,
  description,
  required,
  value,
  onChange,
  error,
  showError,
  labelId,
  descriptionId,
  errorId,
  disabled,
}: CanvasNodeReferenceFieldProps) {
  const { t } = useI18n('workflows');
  const nodes = useWorkflowStore((s) => s.nodes);

  const options = useMemo(() => {
    return nodes
      .filter((n) => n.id !== ownInstanceId)
      .map((n) => {
        const data = n.data as {
          alias?: string;
          label?: string;
          nodeType?: string;
          category?: string;
        };
        const nodeType = data?.nodeType ?? '';
        const ineligible = INELIGIBLE_TYPES.has(nodeType) || data?.category === 'trigger';
        const friendly = data?.alias || data?.label || n.id;
        return {
          id: n.id,
          // Friendly name first, opaque id second — the id is only useful for
          // disambiguating two nodes that share an alias.
          name: ineligible
            ? t('FORM.CANVAS_NODE_INELIGIBLE', { name: friendly, id: n.id })
            : t('FORM.CANVAS_NODE_OPTION', { name: friendly, id: n.id }),
          ineligible,
        };
      })
      .sort((a, b) => Number(a.ineligible) - Number(b.ineligible));
  }, [nodes, ownInstanceId, t]);

  const selected = value ? String(value) : null;
  // Ineligible options stay in the list — an author needs to see that the node
  // exists and that it is refused — but must not be SELECTABLE. Before this, the
  // "— not eligible" suffix was advisory text with nothing behind it: the choice
  // went through and only the deploy refused it.
  const ineligibleKeys = useMemo(
    () => options.filter((o) => o.ineligible).map((o) => o.id),
    [options]
  );
  const hasIneligible = ineligibleKeys.length > 0;
  // A reference to a node that no longer exists must not look like "nothing
  // selected" — say so, because the deploy will fail on it.
  const isDangling = Boolean(selected && !nodes.some((n) => n.id === selected));

  return (
    <div className="flex flex-col gap-1">
      <Label id={labelId} className="text-sm font-medium text-[var(--color-text)]">
        {label}
        {required && <span className="text-danger ml-1">*</span>}
      </Label>
      <Select
        aria-label={label}
        items={options}
        selectedKey={isDangling ? null : selected}
        isDisabled={disabled}
        disabledKeys={ineligibleKeys}
        placeholder={t('FORM.CANVAS_NODE_PLACEHOLDER')}
        onSelectionChange={(key) => onChange(key ? String(key) : undefined)}
      >
        {(item) => (
          <SelectItem id={item.id} isDisabled={item.ineligible}>
            {item.name}
          </SelectItem>
        )}
      </Select>
      {hasIneligible && (
        <p className="text-xs text-[var(--color-text-secondary)]">
          {t('FORM.CANVAS_NODE_INELIGIBLE_HINT')}
        </p>
      )}
      {isDangling && (
        <p className="text-xs text-danger">
          {t('FORM.CANVAS_NODE_MISSING', { id: String(selected) })}
        </p>
      )}
      {description && (
        <p id={descriptionId} className="text-xs text-[var(--color-text-secondary)]">
          {description}
        </p>
      )}
      {showError && (
        <p id={errorId} className="text-xs text-danger">
          {error}
        </p>
      )}
    </div>
  );
}
