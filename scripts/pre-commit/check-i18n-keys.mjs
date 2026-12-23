#!/usr/bin/env node
/**
 * Pre-commit hook: Check i18n key integrity.
 *
 * Verifies that:
 * 1. All keys in the English locale exist in the French locale (and vice
 *    versa) — locale parity.
 * 2. Every i18n key statically referenced in frontend source code
 *    (t('NS.KEY'), t('namespace:NS.KEY')) exists in the English locale —
 *    a missing key renders as a raw key string in the UI.
 * 3. Each Space under extensions/spaces/<id>/<version>/ (the highest version,
 *    which is the one that ships): its code uses only keys defined in its own
 *    locales/en.json (a first-party Space may also use `common`, and a key of
 *    another namespace written qualified, as the app resolves them), and a first-party Space's en.json and fr.json hold the same keys.
 *    The generated copy frontend/src/spaces/ is not scanned: its source of
 *    truth is the Space folder.
 *
 * Exit codes:
 * - 0: All checks passed
 * - 1: Locale parity violation or code-referenced key missing from EN
 */

import { readdirSync, readFileSync, existsSync, statSync } from "node:fs";
import { join, dirname } from "node:path";
import { fileURLToPath } from "node:url";
import {
  flattenKeys,
  localeProblems,
  readFirstParty,
  spaceSourceDirs,
} from "../../frontend/scripts/sync-spaces.mjs";

const __dirname = dirname(fileURLToPath(import.meta.url));
const LOCALES_DIR = join(__dirname, "../../frontend/src/i18n/locales");
const SRC_DIR = join(__dirname, "../../frontend/src");
const GENERATED_SPACES_DIR = join(SRC_DIR, "spaces");
const SPACES_ROOT = join(__dirname, "../../extensions/spaces");

/**
 * Load all JSON files from a locale directory
 * @param {string} locale
 * @returns {Record<string, unknown>}
 */
function loadLocale(locale) {
  const localePath = join(LOCALES_DIR, locale);
  const combined = {};

  if (!existsSync(localePath)) {
    console.error(`Locale directory not found: ${localePath}`);
    return combined;
  }

  const files = readdirSync(localePath).filter((f) => f.endsWith(".json"));

  for (const file of files) {
    const namespace = file.replace(".json", "");
    const content = JSON.parse(readFileSync(join(localePath, file), "utf-8"));
    combined[namespace] = content;
  }

  return combined;
}

/**
 * Recursively collect .ts/.tsx source files (skipping tests, generated code and
 * the generated Space copy)
 * @param {string} dir
 * @returns {string[]}
 */
function collectSourceFiles(dir) {
  const out = [];
  for (const entry of readdirSync(dir)) {
    if (entry === "__tests__" || entry === "node_modules") continue;
    const full = join(dir, entry);
    if (full === GENERATED_SPACES_DIR) continue;
    const stat = statSync(full);
    if (stat.isDirectory()) {
      out.push(...collectSourceFiles(full));
    } else if (
      /\.(ts|tsx)$/.test(entry) &&
      !/\.(test|spec|stories)\.(ts|tsx)$/.test(entry) &&
      entry !== "routeTree.gen.ts"
    ) {
      out.push(full);
    }
  }
  return out;
}

/**
 * Extract statically-analyzable i18n keys referenced in source code.
 *
 * Matches t('KEY.PATH'), t("KEY.PATH"), t('ns:KEY.PATH') where the key is a
 * dotted UPPER_SNAKE path (the project's i18n naming convention). Dynamic
 * keys (template literals) cannot be checked statically and are skipped.
 *
 * @param {string[]} files
 * @returns {Map<string, string>} key -> first referencing file
 */
function collectReferencedKeys(files) {
  const refs = new Map();
  // t('...') / i18n.t('...') with a dotted UPPER_SNAKE key, optional ns: prefix
  const CALL_RE =
    /\bt\(\s*['"]([a-z-]+:)?([A-Z][A-Z0-9_]*(?:\.[A-Z][A-Z0-9_]*)+)['"]/g;
  for (const file of files) {
    const text = readFileSync(file, "utf-8");
    let m;
    while ((m = CALL_RE.exec(text)) !== null) {
      const ns = m[1] ? m[1].slice(0, -1) : null;
      const key = ns ? `${ns}:${m[2]}` : m[2];
      if (!refs.has(key)) refs.set(key, file);
    }
  }
  return refs;
}

/**
 * Check whether a dotted key exists in the (namespace-combined) locale data.
 * Unqualified keys may live in any namespace; qualified keys ('ns:A.B') must
 * exist in that namespace.
 * @param {Record<string, unknown>} localeData
 * @param {string} key
 * @returns {boolean}
 */
function keyExists(localeData, key) {
  const [nsPart, dotted] = key.includes(":") ? key.split(":", 2) : [null, key];
  // i18next resolves plural/context forms by suffixing the final segment
  // (KEY_one, KEY_other, ...). A bare reference is satisfied by any form.
  const PLURAL_SUFFIXES = [
    "",
    "_zero",
    "_one",
    "_two",
    "_few",
    "_many",
    "_other",
  ];
  const lookup = (root, path) => {
    const segments = path.split(".");
    const leaf = segments.pop();
    const parent = segments.reduce(
      (o, k) => (o && typeof o === "object" ? o[k] : undefined),
      root,
    );
    if (!parent || typeof parent !== "object") return false;
    return PLURAL_SUFFIXES.some(
      (suffix) => parent[`${leaf}${suffix}`] !== undefined,
    );
  };

  if (nsPart) {
    return (
      localeData[nsPart] !== undefined && lookup(localeData[nsPart], dotted)
    );
  }
  return Object.values(localeData).some((ns) => lookup(ns, dotted));
}

/**
 * Check the Spaces under extensions/spaces/.
 * @param {Record<string, unknown>} enData the frontend English locale
 * @returns {string[]} problems, empty when all is well
 */
function checkSpaces(enData) {
  const problems = [];
  const firstParty = readFirstParty(join(SPACES_ROOT, "first-party.yaml")).ids;
  for (const { id, version, dir } of spaceSourceDirs(SPACES_ROOT)) {
    const label = `extensions/spaces/${id}/${version}`;
    const isFirstParty = firstParty.has(id);
    if (isFirstParty) {
      problems.push(...localeProblems(dir).map((p) => `${label}/${p}`));
    }
    let own = {};
    const enFile = join(dir, "locales", "en.json");
    if (existsSync(enFile)) {
      try {
        own = JSON.parse(readFileSync(enFile, "utf-8"));
      } catch {
        // localeProblems reports bad JSON for a first-party Space; for any other
        // Space the keys below fail as undefined.
        problems.push(`${label}/locales/en.json: not valid JSON`);
      }
    }
    // What the app resolves for a Space (useSpaceT): the Space's own namespace
    // "space-<id>", then `common`. An unqualified key must be in one of those two.
    // A key of any other shell namespace must be written qualified (`chat:KEY`);
    // only a first-party Space may do that, and it is checked in that namespace.
    // shortcut: a call such as useI18n(['chat'])'s t('SESSIONS.X') (unqualified, other
    // namespace) cannot be told from useSpaceT's t(), so it is refused: qualify it.
    const own_ns = `space-${id}`;
    const unqualified = isFirstParty
      ? { common: enData.common ?? {}, [own_ns]: own }
      : { [own_ns]: own };
    const qualified = isFirstParty ? { ...enData, [own_ns]: own } : { [own_ns]: own };
    const srcDir = join(dir, "src");
    if (!existsSync(srcDir)) continue;
    for (const [key, file] of collectReferencedKeys(collectSourceFiles(srcDir))) {
      if (!keyExists(key.includes(":") ? qualified : unqualified, key)) {
        problems.push(
          `${label}: key ${key} is not in its locales/en.json${isFirstParty ? ", in common, or (if qualified) in the namespace it names" : ""}  (${file.replace(dir, label)})`,
        );
      }
    }
  }
  return problems;
}

function main() {
  const enData = loadLocale("en");
  const frData = loadLocale("fr");

  const enKeys = new Set(flattenKeys(enData));
  const frKeys = new Set(flattenKeys(frData));

  let failed = false;

  // --- 1. Locale parity (blocking) ---
  const missingInFr = [...enKeys].filter((key) => !frKeys.has(key));
  const extraInFr = [...frKeys].filter((key) => !enKeys.has(key));

  if (missingInFr.length > 0) {
    failed = true;
    console.error("\nError: Keys missing in French locale:");
    missingInFr.slice(0, 20).forEach((key) => console.error(`  - ${key}`));
    if (missingInFr.length > 20) {
      console.error(`  ... and ${missingInFr.length - 20} more`);
    }
  }

  if (extraInFr.length > 0) {
    failed = true;
    console.error("\nError: Keys in French but not in English:");
    extraInFr.slice(0, 20).forEach((key) => console.error(`  - ${key}`));
    if (extraInFr.length > 20) {
      console.error(`  ... and ${extraInFr.length - 20} more`);
    }
  }

  // --- 2. Code-referenced keys must exist in EN ---
  // Pre-existing misses are baselined in i18n-known-missing.json (warn-only,
  // tracked for burn-down); anything NOT in the baseline blocks the commit.
  const baselinePath = join(__dirname, "i18n-known-missing.json");
  const baseline = new Set(
    existsSync(baselinePath)
      ? JSON.parse(readFileSync(baselinePath, "utf-8"))
      : [],
  );

  const sourceFiles = collectSourceFiles(SRC_DIR);
  const referenced = collectReferencedKeys(sourceFiles);
  const missingRefs = [...referenced.entries()].filter(
    ([key]) => !keyExists(enData, key),
  );
  const newMissing = missingRefs.filter(([key]) => !baseline.has(key));
  const knownMissing = missingRefs.filter(([key]) => baseline.has(key));

  if (knownMissing.length > 0) {
    console.warn(
      `\nWarning: ${knownMissing.length} baselined missing i18n key(s) still unresolved ` +
        "(see scripts/pre-commit/i18n-known-missing.json)",
    );
  }

  if (newMissing.length > 0) {
    failed = true;
    console.error(
      "\nError: i18n keys referenced in code but missing from EN locale",
    );
    console.error("(these render as raw key strings in the UI):");
    newMissing.forEach(([key, file]) => {
      console.error(`  - ${key}  (${file.replace(SRC_DIR, "frontend/src")})`);
    });
  }

  // --- 3. Spaces ---
  const spaceProblems = checkSpaces(enData);
  if (spaceProblems.length > 0) {
    failed = true;
    console.error("\nError: Space strings:");
    spaceProblems.forEach((p) => console.error(`  - ${p}`));
  }

  if (failed) {
    process.exit(1);
  }

  if (knownMissing.length === 0) {
    console.log(
      `✓ i18n keys synchronized (EN↔FR) and all ${referenced.size} statically-referenced keys resolve`,
    );
  } else {
    console.log(
      `✓ i18n keys synchronized (EN↔FR); no NEW missing keys (${knownMissing.length} baselined)`,
    );
  }
  process.exit(0);
}

main();
