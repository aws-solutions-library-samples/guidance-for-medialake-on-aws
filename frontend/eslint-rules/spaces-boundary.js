/**
 * Spaces boundary: a customer Space reaches the application only through the Spaces SDK.
 *
 * A file under `src/spaces/<id>/` (the sync step's copy of a Space folder) may import:
 *   - the five SDK entry points, `@medialake/spaces-sdk/{ui,media,data,shell,agents}`;
 *   - `react` and `react/jsx-runtime`;
 *   - a relative path that stays inside its own Space folder.
 * Everything else is reported: `@/...`, any other package, a path that climbs out of the
 * folder, a computed `import()`, `require`, and `import.meta.glob`.
 *
 * The rule has no list of first-party Spaces. `eslint.config.js` switches it on for
 * `src/spaces/**` and exempts the ids in `extensions/spaces/first-party.yaml`, so the same
 * import passes in a first-party Space and fails in a customer one.
 */
import path from 'node:path';

export const SDK_ENTRY_POINTS = ['ui', 'media', 'data', 'shell', 'agents'];

const ALLOWED_PACKAGES = new Set([
  'react',
  'react/jsx-runtime',
  ...SDK_ENTRY_POINTS.map((name) => `@medialake/spaces-sdk/${name}`),
]);

const posix = (p) => p.split(path.sep).join('/').replace(/\/+$/, '');

/**
 * The Space folder that owns `filename`: `<project root>/src/spaces/<id>`, or null when the
 * file is not inside one. The project root is the lint run's cwd or the config's own folder,
 * never found by searching the absolute path: a checkout may itself sit under a folder named
 * `.../src/spaces/<x>/`, and the first match in the path would then be that outer folder.
 */
function spaceFolder(filename, roots) {
  const normal = posix(filename);
  for (const root of roots) {
    const prefix = `${posix(root)}/src/spaces/`;
    if (!normal.startsWith(prefix)) continue;
    const id = /^([^/]+)\//.exec(normal.slice(prefix.length))?.[1];
    if (id) return `${prefix}${id}`;
  }
  return null;
}

function isAllowed(specifier, filename, folder) {
  if (ALLOWED_PACKAGES.has(specifier)) return true;
  if (!specifier.startsWith('./') && !specifier.startsWith('../')) return false;
  const target = path.posix.normalize(
    path.posix.join(path.posix.dirname(filename.split(path.sep).join('/')), specifier)
  );
  return target.startsWith(`${folder}/`);
}

const rule = {
  meta: {
    type: 'problem',
    schema: [
      {
        type: 'object',
        properties: { root: { type: 'string' } },
        additionalProperties: false,
      },
    ],
    messages: {
      outside:
        "A customer Space may import only '@medialake/spaces-sdk/{ui,media,data,shell,agents}', 'react' and files inside its own folder, not '{{specifier}}'.",
      computed: 'A customer Space may not load a module by a computed name.',
      glob: 'A customer Space may not use import.meta.glob.',
      meta: 'A customer Space may read import.meta only as import.meta.<name>, written out: not by a computed key, an alias, a destructuring or an argument.',
      url: 'A customer Space may build a URL from import.meta.url only with a relative path written out as a string.',
      pragma:
        'A customer Space may not name a JSX import source or factory in a comment (@jsx, @jsxFrag, @jsxImportSource, @jsxRuntime).',
    },
  },
  create(context) {
    const filename = context.filename ?? context.getFilename();
    const roots = [context.cwd, context.options[0]?.root].filter(Boolean);
    const folder = spaceFolder(filename, roots);
    if (!folder) return {};

    const check = (node, specifier) => {
      if (typeof specifier !== 'string') {
        context.report({ node, messageId: 'computed' });
      } else if (!isAllowed(specifier, filename, folder)) {
        context.report({ node, messageId: 'outside', data: { specifier } });
      }
    };
    const literal = (node) => (node && node.type === 'Literal' ? node.value : undefined);
    const fromSource = (node) => node.source && check(node, literal(node.source));

    return {
      ImportDeclaration: fromSource,
      ExportNamedDeclaration: fromSource,
      ExportAllDeclaration: fromSource,
      ImportExpression(node) {
        const arg = node.source;
        const text =
          arg.type === 'TemplateLiteral' && arg.expressions.length === 0
            ? arg.quasis[0].value.cooked
            : literal(arg);
        check(node, text);
      },
      TSImportType(node) {
        const arg = node.argument?.literal ?? node.parameter?.literal;
        check(node, literal(arg));
      },
      TSExternalModuleReference(node) {
        check(node, literal(node.expression));
      },
      CallExpression(node) {
        const { callee } = node;
        if (callee.type === 'Identifier' && callee.name === 'require') {
          check(node, literal(node.arguments[0]));
        }
      },
      NewExpression(node) {
        // `new URL(path, import.meta.url)` is how the bundler finds a worker or an asset.
        const [first, second] = node.arguments;
        const meta =
          second?.type === 'MemberExpression' &&
          second.object.type === 'MetaProperty' &&
          second.property.name === 'url';
        if (!meta || node.callee.type !== 'Identifier' || node.callee.name !== 'URL') return;
        const text =
          first?.type === 'TemplateLiteral' && first.expressions.length === 0
            ? first.quasis[0].value.cooked
            : literal(first);
        if (typeof text !== 'string') context.report({ node, messageId: 'url' });
        else if (/^\.\.?\//.test(text) && !isAllowed(text, filename, folder))
          context.report({ node, messageId: 'outside', data: { specifier: text } });
      },
      MetaProperty(node) {
        if (node.meta.name !== 'import' || node.property.name !== 'meta') return;
        const parent = node.parent;
        const direct =
          parent?.type === 'MemberExpression' &&
          parent.object === node &&
          !parent.computed &&
          parent.property.type === 'Identifier';
        if (!direct) context.report({ node, messageId: 'meta' });
        else if (/^glob(Eager)?$/.test(parent.property.name))
          context.report({ node, messageId: 'glob' });
      },
      Program() {
        // A pragma comment can point the JSX transform at a module of the application.
        for (const comment of context.sourceCode.getAllComments()) {
          if (/@jsx(?:ImportSource|Runtime|Frag)?(?![A-Za-z])/.test(comment.value))
            context.report({ loc: comment.loc, messageId: 'pragma' });
        }
      },
    };
  },
};

export default { rules: { 'sdk-only': rule } };
