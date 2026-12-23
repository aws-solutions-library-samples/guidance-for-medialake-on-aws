/**
 * `field-group` — a CURATED subset of fields, in AUTHORED order.
 *
 * The second registry key to stop being a `SectionStub`, and the counterpart to
 * `MetadataTableSection`. Both render through `MetadataCard`; the difference is
 * *which fields*, never *which affordances* — see
 * `metadataSectionModel.ts`, which owns the distinction because the contract gives
 * the two components identical bindings.
 *
 * Two shapes, and the difference between them is honest rather than configured:
 *
 * - **with `bindings.namespace`** — that namespace's listed fields, carrying the
 *   full version chrome. The reason: a governed namespace's versioning
 *   affordances are not removable by view configuration, and curating the field
 *   list does not curate them away.
 * - **without one** — loose (ungoverned) entity metadata and the entity's own
 *   fields. There is no version chain for values nobody versioned, so there is no
 *   version chrome. That is absence, not suppression.
 *
 * A group with neither a namespace nor a field list is not curated: it draws every one of
 * the entity's own values. That one follows the entity type's display settings (the
 * three-way pick and the order of the type's block), so a field the block puts under more
 * waits behind the `＋N more fields` pill and a hidden one is not drawn. A value the block
 * does not name stays shown: this card is the ungoverned surface. A curated group never folds.
 *
 * Authored order is load-bearing: the design system's "Description w/ provenance" group is
 * one field chosen to lead, and object-key order or an alphabetical sort would both
 * silently discard the author's reading order.
 *
 * ## A loose field group is read-only, and that is the contract talking
 *
 * Editability comes exclusively from the Capabilities Contract, whose
 * grants are keyed by NAMESPACE. Un-namespaced metadata has no namespace to hold a
 * grant on, so `canWriteNamespace` denies by default and no ✎ appears — the same
 * mechanism, reaching its honest answer. A write path for ungoverned entity fields
 * would be the core plane (`PATCH /entities/{id}`), which is not a metadata write
 * path and is out of this story's scope.
 */

import type { ViewComponentProps } from '../componentContract';
import { MetadataCard } from './MetadataCard';
import {
  fieldGroupNamespace,
  fieldsBinding,
  namespaceBinding,
  sectionFieldEntries,
  splitLooseEntries,
} from './metadataSectionModel';
import { useTypeFieldDisplay } from './useFieldDisplay';

export function FieldGroupSection({ section, entityId, entity, summary }: ViewComponentProps) {
  const typeDisplay = useTypeFieldDisplay(entity);
  // A namespace-less group whose fields live only in the type's own namespace renders
  // that namespace (see fieldGroupNamespace), with its version chrome. No schema block
  // claims a type's own namespace, so its config is not read for that fallback.
  const namespace = fieldGroupNamespace(section, entity);
  const fallback = namespace !== null && namespaceBinding(section) === null;
  const bound =
    namespace === null ? section : { ...section, bindings: { ...section.bindings, namespace } };
  const entries = sectionFieldEntries(bound, entity);
  // A curated group renders what its author curated, so it never folds. A group with no
  // namespace and no field list draws every one of the entity's own values: the entity
  // type's block decides which of those sit behind the pill and in what order.
  const uncurated = namespace === null && fieldsBinding(section) === null;
  const { shown, more } = uncurated
    ? splitLooseEntries(entries, typeDisplay.fieldDisplay)
    : { shown: entries, more: [] };
  return (
    <MetadataCard
      section={section}
      entityId={entityId}
      entity={entity}
      summary={summary}
      namespace={namespace}
      entries={shown}
      moreEntries={more}
      namespaceHasBlock={!fallback}
    />
  );
}
