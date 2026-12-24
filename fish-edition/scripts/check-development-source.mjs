import { mkdtempSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { spawnSync } from 'node:child_process';

const root = fileURLToPath(new URL('../', import.meta.url));
const opt = process.argv.slice(2);
const platform = opt.length === 0 ? 'all' : opt[0]?.match(/^--platform=(all|macos|windows)$/)?.[1];
if (!platform || opt.length > 1) {
  console.error('Usage: node scripts/check-development-source.mjs [--platform=all|macos|windows]');
  process.exit(2);
}
if (process.versions.node !== '24.14.0') {
  console.error('Use Node 24.14.0 for this pinned source check.');
  process.exit(2);
}

const scratch = mkdtempSync(join(tmpdir(), 'vox-source-check-'));
const isolatedEnv = Object.fromEntries(Object.entries(process.env).filter(([k]) => !/^(?:XIAOZI_|NODE_OPTIONS$|NODE_PATH$|DYLD_|LD_PRELOAD$|LD_LIBRARY_PATH$)/i.test(k)));
Object.assign(isolatedEnv, { TMPDIR: scratch, TMP: scratch, TEMP: scratch });
function run(args, cwd = root, extra = {}) {
  const result = spawnSync(process.execPath, args, {
    cwd, env: { ...isolatedEnv, ...extra }, shell: false, stdio: 'inherit', timeout: 60_000,
  });
  if (result.status !== 0) {
    throw new Error(`Source check failed: ${args[0]} (${result.error?.code ?? result.status ?? result.signal})`);
  }
}
try {
  run(['scripts/check-public-contract.mjs']);
  if (platform === 'all' || platform === 'macos') {
    const mac = join(root, 'platforms/macos/arch');
    for (const test of ['05-sentence-test.mjs', '06-hot-journal-test.mjs', '12-cue-fence-test.mjs']) {
      run([`tests/${test}`], mac);
    }
    const output = join(scratch, 'macos-preview.js');
    const render = { XIAOZI_ARCH_CLIENT_OUT: output };
    run(['build-client.mjs'], mac, render);
    run(['build-client.mjs', '--check'], mac, render);
    run(['--check', output]);
  }
  if (platform === 'all' || platform === 'windows') {
    run(['tests/windows-voice-dictionary.fixture.mjs']);
    const output = join(scratch, 'windows-preview.js');
    run(['tools/windows/render-neutral.mjs', 'platforms/windows/arch', output]);
    run(['--check', output]);
    run(['tools/windows/fetch-win-inputs.mjs', 'plan']);
  }
  console.log(`Source check passed: ${platform}. No model was fetched, DSH was not launched, and audio was not tested.`);
} catch (cause) {
  console.error(cause.message);
  process.exitCode = 1;
} finally {
  rmSync(scratch, { recursive: true, force: true });
}
