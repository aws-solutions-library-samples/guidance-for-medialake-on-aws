/**
 * MappingEditor — which parts of a request body reach the run.
 *
 * Named fields become `params.<name>` (and the keys a node's Field Filter matches);
 * the subject expression yields asset ids; the location expression yields
 * `params.source_location`. Expressions are JMESPath over the JSON body.
 */

import { useState } from 'react';
import { Plus, Trash2 } from 'lucide-react';
import { useI18n } from '@/i18n';
import { Button, Input } from '@/shared/components/ui/primitives';
import type { WebhookMapping } from '../types';

interface Row {
  name: string;
  expression: string;
}

interface MappingEditorProps {
  value: WebhookMapping;
  onSave: (mapping: WebhookMapping) => void;
  isSaving?: boolean;
}

const NAME = /^[A-Za-z_][A-Za-z0-9_]{0,63}$/;

export function MappingEditor({ value, onSave, isSaving }: MappingEditorProps) {
  const { t } = useI18n('settings');
  const [rows, setRows] = useState<Row[]>(
    Object.entries(value.params ?? {}).map(([name, expression]) => ({ name, expression }))
  );
  const [subject, setSubject] = useState(value.subject ?? '');
  const [location, setLocation] = useState(value.location ?? '');

  const invalid = rows.some((r) => !NAME.test(r.name) || !r.expression.trim());
  const duplicate = new Set(rows.map((r) => r.name)).size !== rows.length;

  const save = () =>
    onSave({
      params: Object.fromEntries(rows.map((r) => [r.name, r.expression.trim()])),
      subject: subject.trim() || null,
      location: location.trim() || null,
    });

  return (
    <div className="flex flex-col gap-3">
      <p className="text-xs text-[var(--color-text-secondary)]">{t('WEBHOOKS.MAPPING.HELP')}</p>
      {rows.map((row, index) => (
        <div key={index} className="flex items-end gap-2">
          <Input
            label={index === 0 ? t('WEBHOOKS.MAPPING.FIELD') : undefined}
            // The visible label names row 1; later rows have no visible label, so they
            // get a numbered accessible name instead (never both: a label AND an
            // aria-label read as "Field name Field name").
            aria-label={index === 0 ? undefined : t('WEBHOOKS.MAPPING.FIELD_N', { n: index + 1 })}
            value={row.name}
            onChange={(name) => setRows(rows.map((r, i) => (i === index ? { ...r, name } : r)))}
            className="w-40"
          />
          <Input
            label={index === 0 ? t('WEBHOOKS.MAPPING.EXPRESSION') : undefined}
            aria-label={
              index === 0 ? undefined : t('WEBHOOKS.MAPPING.EXPRESSION_N', { n: index + 1 })
            }
            value={row.expression}
            onChange={(expression) =>
              setRows(rows.map((r, i) => (i === index ? { ...r, expression } : r)))
            }
            placeholder="issue.key"
            className="flex-1"
          />
          <Button
            variant="ghost"
            size="sm"
            isIconOnly
            aria-label={t('WEBHOOKS.MAPPING.REMOVE')}
            onPress={() => setRows(rows.filter((_, i) => i !== index))}
          >
            <Trash2 className="h-4 w-4" aria-hidden="true" />
          </Button>
        </div>
      ))}
      <Button
        variant="outline"
        size="sm"
        onPress={() => setRows([...rows, { name: '', expression: '' }])}
        className="self-start"
      >
        <Plus className="mr-1 h-4 w-4" aria-hidden="true" />
        {t('WEBHOOKS.MAPPING.ADD')}
      </Button>
      <Input
        label={t('WEBHOOKS.MAPPING.SUBJECT')}
        value={subject}
        onChange={setSubject}
        placeholder="assets[].id"
      />
      <Input
        label={t('WEBHOOKS.MAPPING.LOCATION')}
        value={location}
        onChange={setLocation}
        placeholder="media.url"
      />
      {(invalid || duplicate) && rows.length > 0 && (
        <p role="alert" className="text-xs text-danger">
          {duplicate ? t('WEBHOOKS.MAPPING.DUPLICATE') : t('WEBHOOKS.MAPPING.INVALID')}
        </p>
      )}
      <Button
        variant="primary"
        size="sm"
        className="self-start"
        isDisabled={invalid || duplicate || isSaving}
        onPress={save}
      >
        {t('WEBHOOKS.MAPPING.SAVE')}
      </Button>
    </div>
  );
}
