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
 *
 * Exit codes:
 * - 0: All checks passed
 * - 1: Locale parity violation or code-referenced key missing from EN
 */

import { readdirSync, readFileSync, existsSync, statSync } from "node:fs";
import { join, dirname } from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = dirname(fileURLToPath(import.meta.url));
const LOCALES_DIR = join(__dirname, "../../frontend/src/i18n/locales");
const SRC_DIR = join(__dirname, "../../frontend/src");

/**
 * Flatten nested object keys into dot-notation strings
 * @param {Record<string, unknown>} obj
 * @param {string} prefix
 * @returns {string[]}
 */
function flattenKeys(obj, prefix = "") {
  const keys = [];
  for (const key in obj) {
    const fullKey = prefix ? `${prefix}.${key}` : key;
    if (typeof obj[key] === "object" && obj[key] !== null) {
      keys.push(...flattenKeys(obj[key], fullKey));
    } else {
      keys.push(fullKey);
    }
  }
  return keys;
}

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
 * Recursively collect .ts/.tsx source files (skipping tests and generated code)
 * @param {string} dir
 * @returns {string[]}
 */
function collectSourceFiles(dir) {
  const out = [];
  for (const entry of readdirSync(dir)) {
    if (entry === "__tests__" || entry === "node_modules") continue;
    const full = join(dir, entry);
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
