/**
 * localizedManifestText — authored node text in the reader's language.
 *
 * A node version serves its text in every locale as `translations`, a map from a text
 * path (`parameters.model.help`, `connections.outputs.embeddings.label`) to a string.
 * Each version's maps are merged into the app's i18next instance as one resource bundle
 * per locale, namespaced by extension version (`ext.node.generate-embeddings@2.0.0`), with
 * the English bundle built from the served English text. So authored text uses the same
 * language detection and the same per-key fallback to English as app text, and switching
 * language re-renders without a refetch.
 *
 * Localization is display only. Values, names, conditions and the English title the
 * canvas derives step names and aliases from are never touched: `localizeVersion` returns
 * a copy whose text fields alone are replaced.
 *
 * The paths mirror `scripts/extlint/locale_paths.py`, the registry the gate and the
 * seeders share; a test reads a shipped `locales/fr.json` to keep the two in step.
 */

import i18n from '@/i18n/i18n';
import { useI18n } from '@/hooks/useI18n';
import type {
  NodeConnection,
  NodeFieldDescriptor,
  NodeSummary,
  NodeTranslations,
  NodeVersion,
  OutputFieldSchema,
  SelectOption,
} from '../api/nodeTypes';
import type { Block } from '../api/blockHooks';
import { looksLikeI18nKey, type TranslateFn } from './manifestText';

/** The i18next namespace of one node version's authored text. */
export function manifestNamespace(nodeId: string, version: string): string {
  return `ext.node.${nodeId}@${version}`;
}

type Texts = Record<string, string>;

function put(out: Texts, path: string, value: unknown): void {
  if (typeof value === 'string' && value.trim() !== '') out[path] = value;
}

interface DerivedText {
  rules?: { reason?: unknown }[];
  otherwise?: { reason?: unknown };
}

function parameterPaths(prefix: string, p: NodeFieldDescriptor, out: Texts): void {
  put(out, `${prefix}.label`, p.label);
  put(out, `${prefix}.help`, p.help);
  put(out, `${prefix}.description`, p.description);
  put(out, `${prefix}.placeholder`, p.placeholder);
  put(out, `${prefix}.not_applicable_reason`, p.notApplicableReason);
  for (const o of (p as { options?: SelectOption[] }).options ?? []) {
    put(out, `${prefix}.options.${String(o.value)}`, o.label);
  }
  const derived = p.derived as DerivedText | null | undefined;
  derived?.rules?.forEach((r, i) => put(out, `${prefix}.derived.rules.${i}.reason`, r?.reason));
  put(out, `${prefix}.derived.otherwise.reason`, derived?.otherwise?.reason);
  put(out, `${prefix}.decides_failure.when_true`, p.decidesFailure?.whenTrue);
  put(out, `${prefix}.decides_failure.when_false`, p.decidesFailure?.whenFalse);
  for (const child of (p as { children?: NodeFieldDescriptor[] }).children ?? []) {
    if (child?.name) parameterPaths(`${prefix}.children.${child.name}`, child, out);
  }
}

function outputFields(port: NodeConnection): OutputFieldSchema[] {
  return port.outputSchema ?? port.output_schema ?? [];
}

/** Every translatable path of a version, with its English text. */
export function manifestTextPaths(
  v: Pick<
    NodeVersion,
    'title' | 'summary' | 'description' | 'sections' | 'parameters' | 'connections'
  >
): Texts {
  const out: Texts = {};
  put(out, 'title', v.title);
  put(out, 'summary', v.summary);
  put(out, 'description', v.description);
  for (const s of v.sections ?? []) put(out, `sections.${s.id}.title`, s.title);
  for (const p of v.parameters ?? []) if (p?.name) parameterPaths(`parameters.${p.name}`, p, out);
  for (const side of ['inputs', 'outputs'] as const) {
    for (const port of v.connections?.[side] ?? []) {
      if (!port?.name) continue;
      const prefix = `connections.${side}.${port.name}`;
      put(out, `${prefix}.label`, port.label);
      put(out, `${prefix}.description`, port.description);
      for (const f of outputFields(port)) {
        put(out, `${prefix}.output_schema.${f.path}.description`, f.description);
      }
    }
  }
  return out;
}

/**
 * Bundles already merged, by namespace: the translation maps they were built from. A
 * namespace may be merged from two maps (the list row's cut and the full version), and
 * each is merged once.
 */
const registered = new Map<string, Set<NodeTranslations | undefined>>();
/** Bumped whenever a bundle is merged, so a cached localized copy is never stale. */
let revision = 0;

/**
 * Localized copies by source object, then by namespace, language and revision. The
 * panel's parameter boxes are memoized on their descriptor, so a copy must keep its
 * identity across renders while nothing it was made from has changed (N5).
 */
const copies = new WeakMap<object, Map<string, unknown>>();

function cached<T extends object>(source: T, key: string, make: () => T): T {
  let byKey = copies.get(source);
  if (!byKey) {
    byKey = new Map();
    copies.set(source, byKey);
  }
  const full = `${key}|${revision}`;
  const hit = byKey.get(full) as T | undefined;
  if (hit) return hit;
  const made = make();
  byKey.clear();
  byKey.set(full, made);
  return made;
}

/**
 * Merge one version's text into i18next: English from the served values, then each
 * served locale. Cheap to call on every render: a namespace is merged once per
 * translations object, and `english` is only built then.
 */
export function registerManifestText(
  ns: string,
  english: Texts | (() => Texts),
  translations: NodeTranslations | undefined
): void {
  const seen = registered.get(ns) ?? new Set<NodeTranslations | undefined>();
  if (seen.has(translations)) return;
  i18n.addResourceBundle('en', ns, typeof english === 'function' ? english() : english, true, true);
  for (const [locale, entries] of Object.entries(translations ?? {})) {
    if (entries && typeof entries === 'object') {
      i18n.addResourceBundle(locale, ns, entries, true, true);
    }
  }
  seen.add(translations);
  registered.set(ns, seen);
  revision += 1;
}

/** Remove every merged bundle (tests). */
export function resetManifestText(): void {
  for (const ns of registered.keys()) {
    for (const lng of Object.keys(i18n.store?.data ?? {})) i18n.removeResourceBundle(lng, ns);
  }
  registered.clear();
  revision += 1;
}

function resource(lng: string, ns: string, path: string): string | undefined {
  // Paths are dotted and option values may hold ':' or '/': never split them.
  const value = i18n.getResource(lng, ns, path, { keySeparator: false });
  return typeof value === 'string' && value !== '' ? value : undefined;
}

/**
 * One authored string: the served translation in the reader's language, else English.
 * An untranslated string shaped like an app i18n key is translated as one (the rule of
 * `manifestText.ts`); every other string is data and never goes through `t()`'s
 * interpolation, so a `{{nodes.…}}` placeholder survives.
 */
export function manifestText(
  ns: string,
  path: string,
  english: string,
  lang: string,
  appT?: TranslateFn
): string {
  // A served translation wins, even over a key-shaped English string ("URL").
  const translated = lang === 'en' ? undefined : resource(lang, ns, path);
  if (translated) return translated;
  if (looksLikeI18nKey(english)) return appT ? appT(english) : english;
  return resource('en', ns, path) ?? english;
}

type Lookup = (path: string, english: string | null | undefined) => string;

function lookup(ns: string, lang: string, appT?: TranslateFn): Lookup {
  return (path, english) =>
    typeof english === 'string' && english !== ''
      ? manifestText(ns, path, english, lang, appT)
      : (english ?? '');
}

function localizeParameter(prefix: string, p: NodeFieldDescriptor, l: Lookup): NodeFieldDescriptor {
  const out: Record<string, unknown> = { ...p, label: l(`${prefix}.label`, p.label) };
  if (p.help) out.help = l(`${prefix}.help`, p.help);
  if (p.description) out.description = l(`${prefix}.description`, p.description);
  if (p.placeholder) out.placeholder = l(`${prefix}.placeholder`, p.placeholder);
  if (p.notApplicableReason) {
    out.notApplicableReason = l(`${prefix}.not_applicable_reason`, p.notApplicableReason);
  }
  const options = (p as { options?: SelectOption[] }).options;
  if (options) {
    out.options = options.map((o) => ({
      ...o,
      label: l(`${prefix}.options.${String(o.value)}`, o.label),
    }));
  }
  const derived = p.derived as (DerivedText & Record<string, unknown>) | null | undefined;
  if (derived && typeof derived === 'object') {
    out.derived = {
      ...derived,
      rules: derived.rules?.map((r, i) => ({
        ...r,
        reason: l(`${prefix}.derived.rules.${i}.reason`, r?.reason as string),
      })),
      otherwise: derived.otherwise && {
        ...derived.otherwise,
        reason: l(`${prefix}.derived.otherwise.reason`, derived.otherwise.reason as string),
      },
    };
  }
  if (p.decidesFailure) {
    out.decidesFailure = {
      whenTrue: l(`${prefix}.decides_failure.when_true`, p.decidesFailure.whenTrue),
      whenFalse: l(`${prefix}.decides_failure.when_false`, p.decidesFailure.whenFalse),
    };
  }
  const children = (p as { children?: NodeFieldDescriptor[] }).children;
  if (children) {
    out.children = children.map((c) =>
      c?.name ? localizeParameter(`${prefix}.children.${c.name}`, c, l) : c
    );
  }
  return out as unknown as NodeFieldDescriptor;
}

/** Parameters with their text in the reader's language (the namespace must be registered). */
export function localizeParameters(
  parameters: readonly NodeFieldDescriptor[],
  ns: string,
  lang: string,
  appT?: TranslateFn
): NodeFieldDescriptor[] {
  const l = lookup(ns, lang, appT);
  // The list keeps its identity too: boxes receive the siblings for their conditions.
  return cached(parameters as NodeFieldDescriptor[], `${ns}|${lang}`, () =>
    parameters.map((p) =>
      p?.name
        ? cached(p, `${ns}|${lang}`, () => localizeParameter(`parameters.${p.name}`, p, l))
        : p
    )
  );
}

function localizePort(side: 'inputs' | 'outputs', port: NodeConnection, l: Lookup): NodeConnection {
  const prefix = `connections.${side}.${port.name}`;
  const fields = (list: OutputFieldSchema[] | undefined) =>
    list?.map((f) => ({
      ...f,
      description: l(`${prefix}.output_schema.${f.path}.description`, f.description),
    }));
  return {
    ...port,
    label: port.label ? l(`${prefix}.label`, port.label) : port.label,
    description: port.description ? l(`${prefix}.description`, port.description) : port.description,
    ...(port.outputSchema ? { outputSchema: fields(port.outputSchema) } : {}),
    ...(port.output_schema ? { output_schema: fields(port.output_schema) } : {}),
  };
}

/** The text a version shows, in the reader's language; `englishTitle` keeps the original. */
export interface LocalizedNodeVersion extends NodeVersion {
  englishTitle: string;
}

/**
 * A copy of `v` whose authored text is in `lang`. Registers the version's bundles first.
 * Nothing but text changes, so the copy is safe to hand to any display component.
 */
export function localizeVersion(
  v: NodeVersion,
  lang: string,
  appT?: TranslateFn
): LocalizedNodeVersion {
  const ns = manifestNamespace(v.nodeId, v.version);
  registerManifestText(ns, () => manifestTextPaths(v), v.translations);
  return cached(v as LocalizedNodeVersion, `${ns}|${lang}`, () =>
    buildLocalizedVersion(v, ns, lang, appT)
  );
}

function buildLocalizedVersion(
  v: NodeVersion,
  ns: string,
  lang: string,
  appT?: TranslateFn
): LocalizedNodeVersion {
  const l = lookup(ns, lang, appT);
  return {
    ...v,
    englishTitle: v.title,
    title: l('title', v.title),
    summary: v.summary ? l('summary', v.summary) : v.summary,
    description: l('description', v.description),
    sections: v.sections?.map((s) => ({ ...s, title: l(`sections.${s.id}.title`, s.title) })),
    parameters: v.parameters ? localizeParameters(v.parameters, ns, lang, appT) : v.parameters,
    connections: v.connections && {
      ...v.connections,
      inputs: (v.connections.inputs ?? []).map((p) => localizePort('inputs', p, l)),
      outputs: (v.connections.outputs ?? []).map((p) => localizePort('outputs', p, l)),
    },
    readmeMarkdown: localizedReadme(v.readmeMarkdown, v.readmeTranslations, lang),
  };
}

/** A README in the reader's language when the node has one, else the English. */
export function localizedReadme(
  english: string | undefined,
  translations: Record<string, string> | undefined,
  lang: string
): string | undefined {
  const translated = translations?.[lang];
  return typeof translated === 'string' && translated.trim() !== '' ? translated : english;
}

/** A version's release notes in the reader's language (Change Log, version history). */
export function localizedReleaseNotes(
  v: { releaseNotes?: string; translations?: NodeTranslations },
  lang: string
): string | undefined {
  const translated = v.translations?.[lang]?.['release.notes'];
  return typeof translated === 'string' && translated.trim() !== '' ? translated : v.releaseNotes;
}

/**
 * A node list row with its text in the reader's language. The row's `title` stays
 * English, because the palette derives the step name and alias from it; the localized
 * title is `displayTitle`.
 */
export interface LocalizedNodeSummary extends NodeSummary {
  displayTitle: string;
}

export function localizeSummary(
  node: NodeSummary,
  lang: string,
  appT?: TranslateFn
): LocalizedNodeSummary {
  const ns = manifestNamespace(node.nodeId, node.latestVersion);
  registerManifestText(
    ns,
    () =>
      manifestTextPaths({
        title: node.title,
        summary: node.summary,
        description: node.description,
        connections: node.connections,
      } as NodeVersion),
    node.summaryTranslations
  );
  return cached(node as LocalizedNodeSummary, `${ns}|${lang}`, () =>
    buildLocalizedSummary(node, ns, lang, appT)
  );
}

function buildLocalizedSummary(
  node: NodeSummary,
  ns: string,
  lang: string,
  appT?: TranslateFn
): LocalizedNodeSummary {
  const l = lookup(ns, lang, appT);
  return {
    ...node,
    displayTitle: l('title', node.title),
    summary: node.summary ? l('summary', node.summary) : node.summary,
    description: l('description', node.description),
    connections: node.connections && {
      ...node.connections,
      inputs: (node.connections.inputs ?? []).map((p) => localizePort('inputs', p, l)),
      outputs: (node.connections.outputs ?? []).map((p) => localizePort('outputs', p, l)),
    },
  };
}

/** A preset's name and description in the reader's language (served on the preset row). */
export function localizedPresetText<P extends { name: string; description?: string | null }>(
  preset: P & { translations?: Record<string, { name?: string; description?: string }> },
  lang: string
): { name: string; description: string } {
  const t = preset.translations?.[lang];
  return {
    name: t?.name?.trim() ? t.name : preset.name,
    description: t?.description?.trim() ? t.description : (preset.description ?? ''),
  };
}

/** A copy of a preset whose name and description are in the reader's language. */
export function localizePreset<
  P extends {
    name: string;
    description?: string | null;
    translations?: Record<string, { name?: string; description?: string }>;
  },
>(preset: P, lang: string): P {
  const { name, description } = localizedPresetText(preset, lang);
  return { ...preset, name, description };
}

/** The i18next namespace of one block version's authored text. */
export function blockNamespace(blockId: string, version: string): string {
  return `ext.block.${blockId}@${version}`;
}

/**
 * A copy of a block whose name, description, member labels and preset text are in the
 * reader's language. Display only: placing the block hands over the source, so the
 * steps it adds keep their English names and aliases.
 */
export function localizeBlock<B extends Block>(block: B, lang: string): B {
  const ns = blockNamespace(block.blockId, block.version);
  registerManifestText(
    ns,
    () => {
      const out: Texts = {};
      put(out, 'name', block.name);
      put(out, 'description', block.description);
      for (const m of block.members) put(out, `members.${m.memberId}.label`, m.label);
      for (const p of block.presets) {
        put(out, `presets.${p.presetId}.name`, p.name);
        put(out, `presets.${p.presetId}.description`, p.description);
      }
      return out;
    },
    block.translations
  );
  return cached(block, `${ns}|${lang}`, () => {
    const l = lookup(ns, lang);
    return {
      ...block,
      name: l('name', block.name),
      description: l('description', block.description),
      members: block.members.map((m) => ({
        ...m,
        label: l(`members.${m.memberId}.label`, m.label),
      })),
      presets: block.presets.map((p) => ({
        ...p,
        name: l(`presets.${p.presetId}.name`, p.name),
        description: l(`presets.${p.presetId}.description`, p.description),
      })),
    };
  });
}

/** The reader's language and the app `t` for key-shaped manifest strings. */
export function useManifestLanguage(): { lang: string; appT: TranslateFn } {
  const { currentLanguage, t } = useI18n(['workflows', 'common']);
  return { lang: currentLanguage, appT: t as TranslateFn };
}
