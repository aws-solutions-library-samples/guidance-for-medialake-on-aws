/**
 * SchemaForm: renders an editable form from a compiled JSON Schema.
 *
 * Supported: string, number, integer, boolean, enum, arrays of primitives (and enums), nested
 * objects, `required`, `description`, `default` (applied by `withDefaults`), `minimum` /
 * `maximum`, `minLength` / `maxLength`, `pattern`. A node it cannot render (a union, an array
 * of objects, a `$ref`) is listed as unsupported rather than dropped silently, and its value
 * is kept untouched.
 *
 * The form is controlled: it reports a new value on every change and shows `errors` keyed by
 * field path (`address.street`, `tags[1]`). `validateSchemaValue` produces those errors from
 * the same schema; the caller adds the server's. Every control has a visible label, and a
 * description and error are tied to it with `aria-describedby` where the control forwards it.
 */

import { useId } from 'react';
import { Plus, Trash2 } from 'lucide-react';
import { useI18n } from '@/i18n';
import { Button, Checkbox, Input, NumberField, Select, SelectItem } from '../ui/primitives';
import { childPath, fieldKind, isPrimitiveItems, itemPath, type JsonSchema } from './model';

export interface SchemaFormProps {
  schema: JsonSchema;
  value: Record<string, unknown>;
  onChange: (value: Record<string, unknown>) => void;
  /** Messages by field path. */
  errors?: Record<string, string>;
  isDisabled?: boolean;
  /** Prefix for generated element ids; defaults to a unique one. */
  idPrefix?: string;
  'data-testid'?: string;
}

interface NodeContext {
  errors: Record<string, string>;
  isDisabled: boolean;
  idPrefix: string;
}

const fieldId = (ctx: NodeContext, path: string) =>
  `${ctx.idPrefix}-${path.replace(/[^\w-]/g, '_')}`;

export function SchemaForm({
  schema,
  value,
  onChange,
  errors = {},
  isDisabled = false,
  idPrefix,
  'data-testid': testId = 'schema-form',
}: SchemaFormProps) {
  const generated = useId();
  const ctx: NodeContext = { errors, isDisabled, idPrefix: idPrefix ?? generated };
  return (
    <div className="space-y-4" data-testid={testId}>
      <ObjectFields schema={schema} value={value} onChange={onChange} path="" ctx={ctx} />
    </div>
  );
}

function ObjectFields({
  schema,
  value,
  onChange,
  path,
  ctx,
}: {
  schema: JsonSchema;
  value: Record<string, unknown>;
  onChange: (value: Record<string, unknown>) => void;
  path: string;
  ctx: NodeContext;
}) {
  const required = new Set(schema.required ?? []);
  return (
    <>
      {/* A `const` property (the Schema block's `_block` stamp) has one allowed value and
          the server sets it, so there is nothing for a person to edit: no row. */}
      {Object.entries(schema.properties ?? {})
        .filter(([, child]) => child.const === undefined)
        .map(([key, child]) => (
          <FieldNode
            key={key}
            name={key}
            schema={child}
            isRequired={required.has(key)}
            path={childPath(path, key)}
            value={value[key]}
            ctx={ctx}
            onChange={(next) => {
              const copy = { ...value };
              if (next === undefined) delete copy[key];
              else copy[key] = next;
              onChange(copy);
            }}
          />
        ))}
    </>
  );
}

interface FieldNodeProps {
  name: string;
  schema: JsonSchema;
  isRequired: boolean;
  path: string;
  value: unknown;
  onChange: (value: unknown) => void;
  ctx: NodeContext;
}

function FieldNode({ name, schema, isRequired, path, value, onChange, ctx }: FieldNodeProps) {
  const { t } = useI18n('common');
  const kind = fieldKind(schema);
  const label = schema.title ?? name;
  const visibleLabel = isRequired ? `${label} *` : label;
  const error = ctx.errors[path];
  const describedBy = [
    schema.description ? `${fieldId(ctx, path)}-desc` : null,
    error ? `${fieldId(ctx, path)}-err` : null,
  ]
    .filter(Boolean)
    .join(' ');

  const notes = (
    <>
      {schema.description && (
        <p id={`${fieldId(ctx, path)}-desc`} className="mt-1 text-xs text-text-secondary">
          {schema.description}
        </p>
      )}
      {error && (
        <p
          id={`${fieldId(ctx, path)}-err`}
          role="alert"
          className="mt-1 text-xs text-[var(--tier-danger-ink)]"
        >
          {error}
        </p>
      )}
    </>
  );

  if (kind === 'object') {
    return (
      <fieldset
        className="space-y-3 rounded-lg border border-border p-3"
        data-testid={`schema-field-${path}`}
      >
        <legend className="px-1 text-sm font-medium text-text">{visibleLabel}</legend>
        {schema.description && <p className="text-xs text-text-secondary">{schema.description}</p>}
        <ObjectFields
          schema={schema}
          value={
            value && typeof value === 'object' && !Array.isArray(value)
              ? (value as Record<string, unknown>)
              : {}
          }
          path={path}
          ctx={ctx}
          onChange={(next) => onChange(Object.keys(next).length === 0 ? undefined : next)}
        />
      </fieldset>
    );
  }

  if (kind === 'array') {
    if (!isPrimitiveItems(schema.items)) return <Unsupported label={label} path={path} />;
    const list = Array.isArray(value) ? value : [];
    const items = schema.items;
    return (
      <fieldset className="space-y-2" data-testid={`schema-field-${path}`}>
        <legend className="text-sm font-medium text-text">{visibleLabel}</legend>
        <ul className="space-y-2">
          {list.map((entry, index) => (
            <li key={index} className="flex items-start gap-2">
              <div className="flex-1">
                <Leaf
                  schema={items}
                  label={t('SCHEMA_FORM.ITEM_LABEL', { label, index: index + 1 })}
                  hideLabel
                  path={itemPath(path, index)}
                  value={entry}
                  ctx={ctx}
                  onChange={(next) => onChange(list.map((old, i) => (i === index ? next : old)))}
                />
                {ctx.errors[itemPath(path, index)] && (
                  <p role="alert" className="mt-1 text-xs text-[var(--tier-danger-ink)]">
                    {ctx.errors[itemPath(path, index)]}
                  </p>
                )}
              </div>
              <Button
                variant="ghost"
                size="sm"
                isDisabled={ctx.isDisabled}
                aria-label={t('SCHEMA_FORM.REMOVE_ITEM', { label, index: index + 1 })}
                onPress={() => onChange(list.filter((_, i) => i !== index))}
              >
                <Trash2 className="h-4 w-4" aria-hidden="true" />
              </Button>
            </li>
          ))}
        </ul>
        <Button
          variant="secondary"
          size="sm"
          isDisabled={
            ctx.isDisabled || (schema.maxItems !== undefined && list.length >= schema.maxItems)
          }
          onPress={() => onChange([...list, emptyItem(items)])}
        >
          <Plus className="mr-1 h-4 w-4" aria-hidden="true" />
          {t('SCHEMA_FORM.ADD_ITEM', { label })}
        </Button>
        {notes}
      </fieldset>
    );
  }

  if (!kind) return <Unsupported label={label} path={path} />;

  if (kind === 'boolean') {
    return (
      <div data-testid={`schema-field-${path}`}>
        <Checkbox
          isSelected={value === true}
          isDisabled={ctx.isDisabled}
          onChange={(next) => onChange(next)}
          aria-describedby={describedBy || undefined}
        >
          {label}
        </Checkbox>
        {notes}
      </div>
    );
  }

  return (
    <div data-testid={`schema-field-${path}`}>
      <Leaf
        schema={schema}
        label={visibleLabel}
        path={path}
        value={value}
        ctx={ctx}
        describedBy={describedBy}
        onChange={onChange}
      />
      {notes}
    </div>
  );
}

function emptyItem(items: JsonSchema): unknown {
  const kind = fieldKind(items);
  if (kind === 'enum') return items.enum?.[0];
  if (kind === 'string') return '';
  return 0;
}

function Unsupported({ label, path }: { label: string; path: string }) {
  const { t } = useI18n('common');
  return (
    <p className="text-xs text-text-secondary" data-testid={`schema-field-${path}-unsupported`}>
      {t('SCHEMA_FORM.UNSUPPORTED', { label })}
    </p>
  );
}

interface LeafProps {
  schema: JsonSchema;
  label: string;
  hideLabel?: boolean;
  path: string;
  value: unknown;
  describedBy?: string;
  ctx: NodeContext;
  onChange: (value: unknown) => void;
}

/** One primitive control: text, number or enum select. */
function Leaf({ schema, label, hideLabel, path, value, describedBy, ctx, onChange }: LeafProps) {
  const kind = fieldKind(schema);
  const invalid = Boolean(ctx.errors[path]);
  const aria = hideLabel ? { 'aria-label': label } : { label };

  if (kind === 'enum') {
    const options = schema.enum ?? [];
    const selected = options.findIndex((option) => option === value);
    return (
      <Select
        {...aria}
        items={options.map((option, index) => ({ id: String(index), label: String(option) }))}
        selectedKey={selected >= 0 ? String(selected) : null}
        onSelectionChange={(key) => onChange(key === null ? undefined : options[Number(key)])}
        isDisabled={ctx.isDisabled}
        data-testid={`schema-input-${path}`}
      >
        {(item) => <SelectItem id={item.id}>{item.label}</SelectItem>}
      </Select>
    );
  }

  if (kind === 'number' || kind === 'integer') {
    return (
      <NumberField
        {...aria}
        value={typeof value === 'number' ? value : Number.NaN}
        onChange={(next) => onChange(Number.isNaN(next) ? undefined : next)}
        isDisabled={ctx.isDisabled}
        isInvalid={invalid}
        aria-describedby={describedBy || undefined}
        formatOptions={kind === 'integer' ? { maximumFractionDigits: 0 } : undefined}
        data-testid={`schema-input-${path}`}
      />
    );
  }

  return (
    <Input
      {...aria}
      value={typeof value === 'string' ? value : ''}
      onChange={(next) => onChange(next === '' ? undefined : next)}
      isDisabled={ctx.isDisabled}
      isInvalid={invalid}
      aria-describedby={describedBy || undefined}
      maxLength={schema.maxLength}
      data-testid={`schema-input-${path}`}
    />
  );
}
