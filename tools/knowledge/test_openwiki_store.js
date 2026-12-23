#!/usr/bin/env node
// The claims check finds OpenWiki's store module through the `openwiki` program that is run,
// and never reports "0 stale" when it could not run its page-version check.
import assert from 'node:assert';
import { spawnSync } from 'node:child_process';
import { chmodSync, mkdirSync, mkdtempSync, realpathSync, rmSync, symlinkSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { locateStoreModule } from './openwiki_store.mjs';

const here = dirname(fileURLToPath(import.meta.url));
const tmp = realpathSync(mkdtempSync(join(tmpdir(), 'openwiki-store-test-')));

// A fake global install: <prefix>/lib/node_modules/openwiki, bin symlinked from <prefix>/bin,
// like `npm install -g`. The program answers just enough MCP for the claims check.
function fakeInstall(name, { withStore }) {
    const prefix = join(tmp, name);
    const pkg = join(prefix, 'lib/node_modules/openwiki');
    mkdirSync(join(pkg, 'dist/cli'), { recursive: true });
    mkdirSync(join(prefix, 'bin'), { recursive: true });
    writeFileSync(join(pkg, 'package.json'), JSON.stringify({ name: 'openwiki', version: '0.0.0' }));
    writeFileSync(
        join(pkg, 'dist/cli/cli.js'),
        `#!/usr/bin/env node
process.stdin.setEncoding('utf8');
let buf = '';
process.stdin.on('data', (d) => {
  buf += d;
  let i;
  while ((i = buf.indexOf('\\n')) >= 0) {
    const m = JSON.parse(buf.slice(0, i));
    buf = buf.slice(i + 1);
    if (m.id == null) continue;
    const result = m.method === 'initialize' ? {} : { content: [{ type: 'text', text: JSON.stringify({ status: 'noop', claimIssues: [] }) }] };
    process.stdout.write(JSON.stringify({ jsonrpc: '2.0', id: m.id, result }) + '\\n');
  }
});
`,
    );
    chmodSync(join(pkg, 'dist/cli/cli.js'), 0o755);
    if (withStore) {
        mkdirSync(join(pkg, 'dist/claims/brains/code'), { recursive: true });
        writeFileSync(
            join(pkg, 'dist/claims/brains/code/store.js'),
            'export class ClaimsStore { async discoverPages() { return []; } }\n',
        );
    }
    symlinkSync(join(pkg, 'dist/cli/cli.js'), join(prefix, 'bin/openwiki'));
    return { bin: join(prefix, 'bin/openwiki'), pkg };
}

function runCheck(bin, ...flags) {
    return spawnSync('node', [join(here, 'openwiki_claims_check.mjs'), ...flags], {
        env: { ...process.env, OPENWIKI_BIN: bin },
        encoding: 'utf8',
    });
}

try {
    // Found through the symlinked program, with an `npm` that knows nothing about it first on PATH.
    const good = fakeInstall('good', { withStore: true });
    const located = locateStoreModule(good.bin);
    assert.equal(located.path, join(good.pkg, 'dist/claims/brains/code/store.js'));
    const byName = locateStoreModule('openwiki', `${join(tmp, 'elsewhere')}:${dirname(good.bin)}`);
    assert.equal(byName.path, located.path, 'a bare name is looked up on PATH');

    assert.match(locateStoreModule('no-such-openwiki', '').reason, /not found on PATH/);
    const bare = fakeInstall('bare', { withStore: false });
    assert.match(locateStoreModule(bare.bin).reason, /does not exist/);

    // End to end: the module is found, so the page-version check runs and nothing is reported.
    const ok = runCheck(good.bin);
    assert.equal(ok.status, 0, ok.stdout + ok.stderr);
    assert.match(ok.stdout, /0 stale/);
    assert.doesNotMatch(ok.stderr, /could NOT run/);

    // Not loadable: one clear line, non-zero, never "0 stale".
    const bad = runCheck(bare.bin);
    assert.equal(bad.status, 1, bad.stdout + bad.stderr);
    assert.match(bad.stderr, /page-version check could NOT run/);
    assert.doesNotMatch(bad.stdout, /0 stale/);
    assert.equal(bad.stderr.trim().split('\n').length, 1, 'exactly one line');

    // --warn keeps the same line and still fails: the pipeline runs with --warn, and a check
    // that could not run must not pass there.
    const warn = runCheck(bare.bin, '--warn');
    assert.equal(warn.status, 1, warn.stdout + warn.stderr);
    assert.match(warn.stderr, /could NOT run/);

    console.log('openwiki_store test passed');
} finally {
    rmSync(tmp, { recursive: true, force: true });
}
