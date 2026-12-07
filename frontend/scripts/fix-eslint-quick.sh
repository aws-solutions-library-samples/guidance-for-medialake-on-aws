#!/bin/bash

# Quick ESLint Fixes Script
# Handles automated fixes for common violations

set -e

echo "🔧 Starting automated ESLint fixes..."

# Step 1: Exempt test files from i18n
echo "📝 Exempting test files from i18n..."
find src -name "*.test.ts" -o -name "*.test.tsx" | while read file; do
  if ! grep -q "eslint-disable i18next/no-literal-string" "$file"; then
    echo "/* eslint-disable i18next/no-literal-string */" | cat - "$file" > temp && mv temp "$file"
    echo "  ✓ $file"
  fi
done

# Step 2: Exempt Storybook files from i18n
echo "📚 Exempting Storybook files from i18n..."
find src -name "*.stories.tsx" -o -name "*.stories.ts" | while read file; do
  if ! grep -q "eslint-disable i18next/no-literal-string" "$file"; then
    echo "/* eslint-disable i18next/no-literal-string */" | cat - "$file" > temp && mv temp "$file"
    echo "  ✓ $file"
  fi
done

# Step 3: Exempt setup and config files
echo "⚙️  Exempting test setup files..."
for file in "src/test/setup.ts" "src/test/utils.tsx" ".storybook/main.ts"; do
  if [ -f "$file" ] && ! grep -q "eslint-disable" "$file"; then
    echo "/* eslint-disable i18next/no-literal-string, no-console, no-undef */" | cat - "$file" > temp && mv temp "$file"
    echo "  ✓ $file"
  fi
done

# Step 4: Run ESLint autofix for simple issues
echo "🔨 Running ESLint autofix..."
npm run lint:fix || true

# Step 5: Report remaining issues
echo ""
echo "📊 Remaining violations:"
npm run lint 2>&1 | grep -E "error|warning" | awk '{print $NF}' | sort | uniq -c | sort -rn | head -10

echo ""
echo "✅ Automated fixes complete!"
echo "📖 See ESLINT_FIXES.md for manual fix instructions"
echo ""
echo "Remaining work:"
echo "  - i18n violations in production code (requires translation keys)"
echo "  - console.log → logger migrations"
echo "  - Component structure issues"
