/**
 * Create a Block for any scope the schema service supports.
 *
 * Decisions that cannot be undone are said so in the dialog rather than discovered later:
 *
 * * **The namespace is the identity**: the mapping path, the grant vocabulary and the query
 *   key. It never changes; renaming means Copy. Its shape depends on the scope: an entity or
 *   relationship block that defines a type takes `{scope}.{kebab-name}`, an entity block that
 *   applies to existing types (an extension) takes a free two-part name.
 * * **The scope and plane are intrinsic.** Only an asset block has a plane choice; a segment
 *   block may be a "variant of" another segment block (the same kind of data by another
 *   method).
 * * **For an entity block, "applies to" decides whether it defines a type or extends one**,
 *   and that is fixed at create (`SCHEMA-044` on a later change).
 */

import { useMemo, useState } from 'react';

import { useI18n } from '@/i18n';
import {
  Button,
  Checkbox,
  CheckboxGroup,
  Dialog,
  Input,
  Select,
  SelectItem,
  ignoreCleared,
} from '@/shared/components/ui/primitives';

import { useSchemaBlocksInfinite } from '../api';
import {
  BLOCK_SCOPES,
  MAX_APPLIES_TO,
  MEDIA_TYPES,
  appliesToKind,
  invalidAppliesTo,
  isNamespaceValid,
  namespaceRule,
  parseList,
} from '../domain';
import type { BlockPlane, BlockScope, CreateBlockInput } from '../types';

interface CreateBlockDialogProps {
  isOpen: boolean;
  onClose: () => void;
  onSubmit: (input: CreateBlockInput) => void;
  isPending: boolean;
  /** The server's refusal of the last attempt, shown in the dialog. */
  error?: string | null;
}

export function CreateBlockDialog({
  isOpen,
  onClose,
  onSubmit,
  isPending,
  error,
}: CreateBlockDialogProps) {
  const { t } = useI18n(['schema', 'common']);

  const [scope, setScope] = useState<BlockScope>('asset');
  const [plane, setPlane] = useState<BlockPlane>('asset');
  const [namespace, setNamespace] = useState('');
  const [displayName, setDisplayName] = useState('');
  const [description, setDescription] = useState('');
  const [mediaTypes, setMediaTypes] = useState<string[]>([]);
  const [purposes, setPurposes] = useState('');
  const [entityTypes, setEntityTypes] = useState('');
  const [variantOf, setVariantOf] = useState<string | null>(null);
  const [variantMethod, setVariantMethod] = useState('');

  const kind = appliesToKind(scope);
  const isSegment = scope === 'asset' && plane === 'segment';

  // Canonical segment lanes a variant may name. Only a segment block on the asset scope that
  // is not itself a variant qualifies (`_resolve_variant_of`).
  const segmentBlocks = useSchemaBlocksInfinite({
    plane: ['segment'],
    scope: ['asset'],
    pageSize: 200,
  });
  const canonicalItems = useMemo(
    () =>
      (segmentBlocks.data?.pages.flatMap((page) => page.data.items) ?? [])
        .filter((block) => !block.variantOf)
        .map((block) => ({
          id: block.blockId,
          label: `${block.displayName} (${block.namespace})`,
        })),
    [segmentBlocks.data]
  );

  const appliesTo = useMemo(() => {
    if (kind === 'media') return mediaTypes;
    if (kind === 'media-and-purpose') return [...mediaTypes, ...parseList(purposes)];
    if (kind === 'entity-types') return parseList(entityTypes);
    return [];
  }, [kind, mediaTypes, purposes, entityTypes]);

  const rule = namespaceRule(scope, appliesTo);
  const namespaceValid = isNamespaceValid(namespace, scope, rule);
  const badAppliesTo = invalidAppliesTo(scope, appliesTo);
  const tooMany = appliesTo.length > MAX_APPLIES_TO;
  const variantValid = !variantOf || variantMethod.trim().length > 0;
  const isValid =
    namespaceValid &&
    displayName.trim().length > 0 &&
    badAppliesTo.length === 0 &&
    !tooMany &&
    variantValid;
  const showNamespaceError = namespace.trim().length > 0 && !namespaceValid;

  const reset = () => {
    setScope('asset');
    setPlane('asset');
    setNamespace('');
    setDisplayName('');
    setDescription('');
    setMediaTypes([]);
    setPurposes('');
    setEntityTypes('');
    setVariantOf(null);
    setVariantMethod('');
  };

  const handleClose = () => {
    reset();
    onClose();
  };

  const changeScope = (next: BlockScope) => {
    setScope(next);
    if (next !== 'asset') setPlane('asset');
    setVariantOf(null);
    setMediaTypes([]);
    setPurposes('');
    setEntityTypes('');
  };

  const handleSubmit = () => {
    if (!isValid) return;
    const input: CreateBlockInput = {
      namespace: namespace.trim(),
      plane: scope === 'asset' ? plane : 'asset',
      scope,
      displayName: displayName.trim(),
    };
    if (description.trim()) input.description = description.trim();
    if (appliesTo.length > 0) input.appliesTo = appliesTo;
    if (isSegment && variantOf) {
      input.variantOf = { blockId: variantOf, method: variantMethod.trim() };
    }
    onSubmit(input);
  };

  const scopeItems = BLOCK_SCOPES.map((id) => ({
    id,
    label: t(`BLOCKS.SCOPE_${id.toUpperCase()}`),
  }));
  const planeItems = [
    { id: 'asset', label: t('BLOCKS.PLANE_ASSET') },
    { id: 'segment', label: t('BLOCKS.PLANE_SEGMENT') },
  ];

  const namespaceHint =
    rule === 'ontology'
      ? t('BLOCKS.NAMESPACE_HINT_ONTOLOGY', { scope })
      : rule === 'extension'
        ? t('BLOCKS.NAMESPACE_HINT_EXTENSION')
        : t('BLOCKS.FIELD_NAMESPACE_HINT');

  return (
    <Dialog isOpen={isOpen} onClose={handleClose} size="lg" aria-label={t('BLOCKS.CREATE_TITLE')}>
      <h2 className="text-lg font-semibold text-text">{t('BLOCKS.CREATE_TITLE')}</h2>
      <p className="mt-1 text-sm text-text-secondary">{t('BLOCKS.CREATE_DESC')}</p>

      <div className="mt-4 space-y-4">
        <div>
          <Select
            label={t('BLOCKS.FIELD_SCOPE')}
            items={scopeItems}
            selectedKey={scope}
            onSelectionChange={ignoreCleared((key) => changeScope(String(key) as BlockScope))}
          >
            {(item) => <SelectItem id={item.id}>{item.label}</SelectItem>}
          </Select>
          <p className="mt-1 text-xs text-text-secondary">
            {t(`BLOCKS.SCOPE_${scope.toUpperCase()}_HINT`)}
          </p>
        </div>

        {scope === 'asset' && (
          <div>
            <Select
              label={t('BLOCKS.FIELD_PLANE')}
              items={planeItems}
              selectedKey={plane}
              onSelectionChange={ignoreCleared((key) => {
                setPlane(String(key) as BlockPlane);
                setVariantOf(null);
              })}
            >
              {(item) => <SelectItem id={item.id}>{item.label}</SelectItem>}
            </Select>
            <p className="mt-1 text-xs text-text-secondary">
              {plane === 'segment'
                ? t('BLOCKS.FIELD_PLANE_SEGMENT_HINT')
                : t('BLOCKS.FIELD_PLANE_ASSET_HINT')}
            </p>
          </div>
        )}

        {isSegment && (
          <div className="grid grid-cols-2 gap-3">
            <Select
              label={t('BLOCKS.FIELD_VARIANT_OF')}
              items={canonicalItems}
              selectedKey={variantOf}
              onSelectionChange={(key) => setVariantOf(key === null ? null : String(key))}
              placeholder={t('BLOCKS.FIELD_VARIANT_OF_NONE')}
              clearAction={{ label: t('BLOCKS.FIELD_VARIANT_OF_CLEAR') }}
            >
              {(item) => <SelectItem id={item.id}>{item.label}</SelectItem>}
            </Select>
            {variantOf && (
              <Input
                label={t('BLOCKS.FIELD_VARIANT_METHOD')}
                placeholder={t('BLOCKS.FIELD_VARIANT_METHOD_PLACEHOLDER')}
                value={variantMethod}
                onChange={setVariantMethod}
              />
            )}
            <p className="col-span-2 text-xs text-text-secondary">
              {t('BLOCKS.FIELD_VARIANT_OF_HINT')}
            </p>
          </div>
        )}

        {(kind === 'media' || kind === 'media-and-purpose') && (
          <CheckboxGroup
            label={t('BLOCKS.FIELD_APPLIES_TO_MEDIA')}
            value={mediaTypes}
            onChange={setMediaTypes}
          >
            <div className="grid grid-cols-3 gap-1">
              {MEDIA_TYPES.map((media) => (
                <Checkbox key={media} value={media}>
                  {t(`BLOCKS.MEDIA_${media.toUpperCase()}`)}
                </Checkbox>
              ))}
            </div>
            <p className="text-xs text-text-secondary">{t('BLOCKS.APPLIES_TO_EMPTY_ALL')}</p>
          </CheckboxGroup>
        )}

        {kind === 'media-and-purpose' && (
          <div>
            <Input
              label={t('BLOCKS.FIELD_APPLIES_TO_PURPOSES')}
              placeholder={t('BLOCKS.FIELD_APPLIES_TO_PURPOSES_PLACEHOLDER')}
              value={purposes}
              onChange={setPurposes}
            />
            <p className="mt-1 text-xs text-text-secondary">
              {t('BLOCKS.FIELD_APPLIES_TO_PURPOSES_HINT')}
            </p>
          </div>
        )}

        {kind === 'entity-types' && (
          <div>
            <Input
              label={t('BLOCKS.FIELD_APPLIES_TO_ENTITY_TYPES')}
              placeholder={t('BLOCKS.FIELD_APPLIES_TO_ENTITY_TYPES_PLACEHOLDER')}
              value={entityTypes}
              onChange={setEntityTypes}
            />
            <p className="mt-1 text-xs text-text-secondary">
              {appliesTo.length > 0
                ? t('BLOCKS.APPLIES_TO_EXTENSION_HINT')
                : t('BLOCKS.APPLIES_TO_DEFINES_TYPE_HINT')}
            </p>
          </div>
        )}

        {kind === 'none' && (
          <p className="text-xs text-text-secondary">{t('BLOCKS.APPLIES_TO_NONE_HINT')}</p>
        )}

        {badAppliesTo.length > 0 && (
          <p className="text-xs text-danger" role="alert">
            {t('BLOCKS.APPLIES_TO_INVALID', { values: badAppliesTo.join(', ') })}
          </p>
        )}
        {tooMany && (
          <p className="text-xs text-danger" role="alert">
            {t('BLOCKS.APPLIES_TO_TOO_MANY', { max: MAX_APPLIES_TO })}
          </p>
        )}

        <div>
          <Input
            label={t('BLOCKS.FIELD_NAMESPACE')}
            placeholder={
              rule === 'ontology'
                ? `${scope}.my-type`
                : rule === 'extension'
                  ? t('BLOCKS.NAMESPACE_PLACEHOLDER_EXTENSION')
                  : t('BLOCKS.FIELD_NAMESPACE_PLACEHOLDER')
            }
            value={namespace}
            onChange={setNamespace}
            autoFocus
          />
          <p className="mt-1 text-xs text-text-secondary">{namespaceHint}</p>
          {showNamespaceError && (
            <p className="mt-1 text-xs text-danger" role="alert">
              {rule === 'ontology'
                ? t('BLOCKS.NAMESPACE_INVALID_ONTOLOGY', { scope })
                : rule === 'extension'
                  ? t('BLOCKS.NAMESPACE_INVALID_EXTENSION')
                  : t('BLOCKS.FIELD_NAMESPACE_INVALID')}
            </p>
          )}
        </div>

        <Input
          label={t('BLOCKS.FIELD_DISPLAY_NAME')}
          placeholder={t('BLOCKS.FIELD_DISPLAY_NAME_PLACEHOLDER')}
          value={displayName}
          onChange={setDisplayName}
        />

        <Input
          label={t('BLOCKS.FIELD_DESCRIPTION')}
          placeholder={t('BLOCKS.FIELD_DESCRIPTION_PLACEHOLDER')}
          value={description}
          onChange={setDescription}
        />

        {error && (
          <p className="rounded-md bg-danger/10 px-3 py-2 text-sm text-danger" role="alert">
            {error}
          </p>
        )}
      </div>

      <div className="flex justify-end gap-2 pt-6">
        <Button variant="ghost" onPress={handleClose}>
          {t('common:ACTIONS.CANCEL')}
        </Button>
        <Button variant="primary" onPress={handleSubmit} isDisabled={!isValid || isPending}>
          {isPending ? t('COMMON.SAVING') : t('BLOCKS.CREATE_SUBMIT')}
        </Button>
      </div>
    </Dialog>
  );
}
