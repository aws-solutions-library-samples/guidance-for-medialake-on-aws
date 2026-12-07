#!/usr/bin/env node

/**
 * Extract hardcoded strings from ESLint output and suggest translation keys
 * Usage: npm run lint 2>&1 | node scripts/extract-i18n-strings.js
 */

const readline = require('readline');

const rl = readline.createInterface({
  input: process.stdin,
  output: process.stdout,
  terminal: false,
});

const violations = [];
let currentFile = '';

rl.on('line', (line) => {
  // Match file paths
  if (line.match(/^\/.*\.tsx?$/)) {
    currentFile = line.replace(/^.*\/frontend\//, '');
  }

  // Match i18n violations with string content
  const match = line.match(/disallow literal string: (.+?)\s+i18next\/no-literal-string/);
  if (match && currentFile) {
    const content = match[1];
    // Extract text from JSX
    const textMatch = content.match(/>([^<]+)</);
    if (textMatch) {
      violations.push({
        file: currentFile,
        text: textMatch[1].trim(),
        context: content,
      });
    }
  }
});

rl.on('close', () => {
  console.log('\n📝 Extracted i18n Violations\n');
  console.log('=' .repeat(80));

  // Group by file
  const byFile = violations.reduce((acc, v) => {
    if (!acc[v.file]) acc[v.file] = [];
    acc[v.file].push(v);
    return acc;
  }, {});

  // Generate suggestions
  Object.entries(byFile).forEach(([file, items]) => {
    console.log(`\n📄 ${file}`);
    console.log('-'.repeat(80));

    items.slice(0, 5).forEach((item) => {
      const key = generateKey(item.text, file);
      console.log(`\n  Text: "${item.text}"`);
      console.log(`  Suggested key: ${key}`);
      console.log(`  Replace with: {t('${key}')}`);
    });

    if (items.length > 5) {
      console.log(`\n  ... and ${items.length - 5} more violations`);
    }
  });

  console.log('\n' + '='.repeat(80));
  console.log(`\nTotal violations: ${violations.length}`);
  console.log(`Files affected: ${Object.keys(byFile).length}`);
  console.log('\n💡 Add these keys to src/i18n/locales/en/*.json');
  console.log('   Then mirror to src/i18n/locales/fr/*.json\n');
});

function generateKey(text, file) {
  // Determine namespace from file path
  let namespace = 'COMMON';
  if (file.includes('/assets/')) namespace = 'ASSETS';
  else if (file.includes('/collections/')) namespace = 'COLLECTIONS';
  else if (file.includes('/dashboard/')) namespace = 'DASHBOARD';
  else if (file.includes('/settings/')) namespace = 'SETTINGS';
  else if (file.includes('/workflows/')) namespace = 'WORKFLOWS';
  else if (file.includes('/search/')) namespace = 'SEARCH';
  else if (file.includes('/chat/')) namespace = 'CHAT';
  else if (file.includes('/notifications/')) namespace = 'NOTIFICATIONS';

  // Generate key from text
  const keyPart = text
    .toUpperCase()
    .replace(/[^A-Z0-9\s]/g, '')
    .replace(/\s+/g, '_')
    .substring(0, 40);

  // Categorize
  let category = 'LABELS';
  if (text.match(/^(Save|Delete|Cancel|Edit|Create|Update|Add|Remove)/i)) {
    category = 'ACTIONS';
  } else if (text.match(/(empty|no |not found|nothing)/i)) {
    category = 'EMPTY_STATES';
  } else if (text.match(/(error|failed|invalid)/i)) {
    category = 'ERRORS';
  } else if (text.match(/(success|complete|done)/i)) {
    category = 'SUCCESS';
  }

  return `${namespace}.${category}.${keyPart}`;
}
