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
import { fieldGroupNamespace, namespaceBinding, sectionFieldEntries } from './metadataSectionModel';

export function FieldGroupSection({ section, entityId, entity, summary }: ViewComponentProps) {
  // A namespace-less group whose fields live only in the type's own namespace renders
  // that namespace (see fieldGroupNamespace), with its version chrome. No schema block
  // claims a type's own namespace, so its config is not read for that fallback.
  const namespace = fieldGroupNamespace(section, entity);
  const fallback = namespace !== null && namespaceBinding(section) === null;
  const bound =
    namespace === null ? section : { ...section, bindings: { ...section.bindings, namespace } };
  return (
    <MetadataCard
      section={section}
      entityId={entityId}
      entity={entity}
      summary={summary}
      namespace={namespace}
      entries={sectionFieldEntries(bound, entity)}
      // No cap: a curated group renders what the author curated. The `morepill`
      // exists to hide a namespace's long tail, and a field group has no tail.
      fieldLimit={null}
      namespaceHasBlock={!fallback}
    />
  );
}
