/**
 * RepresentationTypeField
 *
 * Custom field for the Representation Register node. Renders a multiselect of the
 * canonical representation types (with a free-text escape hatch for custom
 * purposes) and, in promote mode, an inline warning + "Switch to Derive" guide
 * when a derive-only type (master/mezzanine) is selected.
 */

import { useState } from 'react';
import { AlertTriangle } from 'lucide-react';
import { Button, Chip, Input, Label, Select, SelectItem } from '@/shared/components/ui/primitives';
import {
  REPRESENTATION_TYPE_OPTIONS,
  selectionRequiresDerive,
} from '../../constants/representationTypes';

export interface RepresentationTypeFieldProps {
  label: string;
  value: unknown;
  onChange: (value: string[]) => void;
  /** Set a sibling field (used by "Switch to Derive" to set mode). */
  onSetField: (name: string, value: unknown) => void;
  allValues: Record<string, unknown>;
  error?: string;
  showError?: boolean;
  t: (key: string, opts?: Record<string, unknown>) => string;
}

export function RepresentationTypeField({
  label,
  value,
  onChange,
  onSetField,
  allValues,
  error,
  showError,
  t,
}: RepresentationTypeFieldProps) {
  const selected = Array.isArray(value) ? (value as string[]) : [];
  const mode = allValues['mode'];
  const showDeriveHint = mode === 'promote' && selectionRequiresDerive(selected);
  const [custom, setCustom] = useState('');

  const toggle = (key: string) => {
    const next = new Set(selected);
    if (next.has(key)) next.delete(key);
    else next.add(key);
    onChange(Array.from(next));
  };

  const addCustom = () => {
    const v = custom.trim();
    if (v && !selected.includes(v)) onChange([...selected, v]);
    setCustom('');
  };

  return (
    <div className="flex flex-col gap-1">
      <Label className="text-sm font-medium text-[var(--color-text)]">{label}</Label>
      <Select
        items={REPRESENTATION_TYPE_OPTIONS.map((o) => ({ id: o.value, name: o.label }))}
        selectedKey={null}
        aria-label={label}
        onSelectionChange={(key) => {
          if (key) toggle(String(key));
        }}
      >
        {(item) => <SelectItem id={item.id}>{item.name}</SelectItem>}
      </Select>

      {selected.length > 0 && (
        <div className="flex flex-wrap gap-1 mt-1">
          {selected.map((v) => {
            const opt = REPRESENTATION_TYPE_OPTIONS.find((o) => o.value === v);
            return (
              <Chip
                key={v}
                variant="default"
                onClose={() => onChange(selected.filter((sv) => sv !== v))}
              >
                {opt?.label ?? v}
              </Chip>
            );
          })}
        </div>
      )}

      <Input
        aria-label={t('NODES.REPRESENTATION_REGISTER.ADD_CUSTOM')}
        placeholder={t('NODES.REPRESENTATION_REGISTER.ADD_CUSTOM')}
        value={custom}
        onChange={(v: string) => setCustom(v)}
        onKeyDown={(e) => {
          if (e.key === 'Enter') {
            e.preventDefault();
            addCustom();
          }
        }}
        className="mt-1"
      />

      {showDeriveHint && (
        <div className="flex items-start gap-2 p-2 mt-1 bg-warning/10 border border-warning/30 rounded text-sm">
          <AlertTriangle className="w-4 h-4 mt-0.5 text-warning shrink-0" />
          <div className="flex flex-col gap-1 flex-1 items-start">
            <p className="text-warning">
              {t('NODES.REPRESENTATION_REGISTER.MASTER_MEZZANINE_WARNING')}
            </p>
            <Button size="sm" variant="secondary" onPress={() => onSetField('mode', 'derive')}>
              {t('NODES.REPRESENTATION_REGISTER.SWITCH_TO_DERIVE')}
            </Button>
          </div>
        </div>
      )}

      {showError && error && <p className="text-xs text-danger">{error}</p>}
    </div>
  );
}
