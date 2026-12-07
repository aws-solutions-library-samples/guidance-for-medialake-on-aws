/**
 * SchemaRefPicker — pick a Schema Service BLOCK MAJOR as a `SchemaRef`.
 *
 * A `SchemaRef` is `{blockId, major}` — two fields, not three. V1 addressed a schema as
 * `(typedSchema, schemaId, major)` because its identity was its mount location, so the typed
 * sub-collection was part of the address and this picker had to derive it from the schema's
 * `(scope, grain)` pair. A V2 block id is globally unique and carries its own plane, so there
 * is nothing left to derive: the block **is** the address.
 *
 * That deletes a whole class of failure this component used to guard against. Under V1 a
 * mismatched `(scope, grain)` pair produced a 404 at compile time rather than an error the
 * author could see here, and the mapping had already been wrong twice — `representation` fell
 * through to `asset-schemas`, and `observation-schemas` never existed at all.
 *
 * Only ACTIVE blocks with a published major are offered. Pinning a draft would resolve today
 * and 422 the moment the draft is reshaped — and the artifact route refuses a draft outright,
 * because a draft is not a contract.
 *
 * The MAJOR is seeded from the block's latest major but stays editable, so an author can
 * deliberately pin an older major they know their prompt was written against.
 */

import { useI18n } from '@/i18n';
import {
  Button,
  Input,
  Select,
  SelectItem,
  ignoreCleared,
} from '@/shared/components/ui/primitives';
import { useSchemaBlocksInfinite, type SchemaBlock } from '@/features/schema';
import type { SchemaRef } from '../types';

/**
 * The first major. A V2 major is an integer starting at 1, derived server-side as
 * `latestMajor + 1`, and `draft` already carries "not yet a contract" — so there is no 0
 * line for the number to have to express.
 */
const FIRST_BLOCK_MAJOR = 1;

/** One row of the block select. */
interface BlockItem {
  id: string;
  label: string;
  major: number;
}

interface SchemaRefPickerProps {
  label: string;
  value: SchemaRef | null | undefined;
  onChange: (value: SchemaRef | null) => void;
  /** Shown under the control when there is no error to report. */
  description?: string;
  /** Read-only editors disable the picker like every sibling Input/Switch. */
  isDisabled?: boolean;
}

export function SchemaRefPicker({
  label,
  value,
  onChange,
  description,
  isDisabled,
}: SchemaRefPickerProps) {
  const { t } = useI18n('prompts');
  // `status: 'active'` filters the BLOCK's lifecycle. A block whose `latestMajor` is 0 has
  // published nothing, so it is dropped below rather than offered as a pin that cannot resolve.
  const query = useSchemaBlocksInfinite({ status: 'active', pageSize: 200 });
  const isLoading = query.isLoading;

  const blocks: SchemaBlock[] = (query.data?.pages ?? []).flatMap((page) => page.data.items);
  const items = blocks
    .filter((block: SchemaBlock) => block.latestMajor >= FIRST_BLOCK_MAJOR)
    .map((block: SchemaBlock) => ({
      id: block.blockId,
      // The namespace, not the display name: the namespace IS the block's identity and is
      // what an author recognises and what the compiled artifact's `_block` stamp carries.
      label: block.namespace,
      major: block.latestMajor,
    }));

  const handleSelect = (blockId: string) => {
    const match = items.find((item: BlockItem) => item.id === blockId);
    if (!match) return;
    onChange({ blockId: match.id, major: match.major });
  };

  const handleMajor = (text: string) => {
    if (!value) return;
    const parsed = Number.parseInt(text, 10);
    // The server enforces the same floor (`schemaRef.major` is `ge=1`), so clamp rather than
    // send a value that is refused.
    onChange({
      ...value,
      major: Number.isFinite(parsed) && parsed >= FIRST_BLOCK_MAJOR ? parsed : FIRST_BLOCK_MAJOR,
    });
  };

  // A ref whose block is no longer in the active list (deprecated, or archived after the
  // prompt was authored) must still render its id rather than showing an empty picker that
  // looks like nothing was ever chosen.
  const isDangling = !!value && !items.some((item: BlockItem) => item.id === value.blockId);

  return (
    <div className="space-y-2">
      <div className="flex flex-wrap items-end gap-2">
        <Select
          label={label}
          items={items}
          selectedKey={value?.blockId ?? null}
          onSelectionChange={ignoreCleared(handleSelect)}
          isDisabled={isDisabled}
          placeholder={isLoading ? t('EDITOR.LOADING_SCHEMAS') : t('EDITOR.SELECT_SCHEMA')}
          className="min-w-[16rem] flex-1"
        >
          {(item: BlockItem) => <SelectItem id={item.id}>{item.label}</SelectItem>}
        </Select>

        <Input
          label={t('EDITOR.SCHEMA_MAJOR')}
          size="sm"
          type="number"
          inputMode="numeric"
          value={value ? String(value.major) : ''}
          onChange={handleMajor}
          isDisabled={isDisabled || !value}
          className="w-24"
        />

        {value && !isDisabled ? (
          <Button variant="ghost" size="sm" onPress={() => onChange(null)}>
            {t('EDITOR.CLEAR')}
          </Button>
        ) : null}
      </div>

      {isDangling ? (
        <p className="text-xs text-status-warning-text">
          {t('EDITOR.SCHEMA_NOT_LISTED', { schemaId: value.blockId })}
        </p>
      ) : value ? (
        <p className="text-xs text-text-secondary">
          {t('EDITOR.SCHEMA_PINNED_BLOCK', { major: value.major })}
        </p>
      ) : description ? (
        <p className="text-xs text-text-secondary">{description}</p>
      ) : null}
    </div>
  );
}
