// SPDX-License-Identifier: GPL-3.0-only
// Restore the exact upstream MIT ws bundle into a new staging directory.
import { createHash } from 'node:crypto';
import {
  constants, copyFileSync, existsSync, lstatSync, mkdirSync, mkdtempSync, readFileSync,
  realpathSync, rmSync, writeFileSync,
} from 'node:fs';
import { tmpdir } from 'node:os';
import { basename, dirname, join, resolve } from 'node:path';
import { spawnSync } from 'node:child_process';

const expectedSRI = 'k8Zc7HsqpROHbKpQHKLrwhmxCjtQjinQaM0+9KTmMvwl+kKvLKS3DZWvJYcBVcc1bRX0lo9T0zgVwmmclQ9V7g==';
const allowed = [
  'LICENSE', 'README.md', 'browser.js', 'index.js', 'package.json', 'wrapper.mjs',
  ...[
    'buffer-util', 'constants', 'event-target', 'extension', 'limiter', 'permessage-deflate', 'receiver',
    'sender', 'stream', 'subprotocol', 'validation', 'websocket-server', 'websocket',
  ].map((name) => `lib/${name}.js`),
].sort();

function tar(args) {
  const result = spawnSync('tar', args, {
    encoding: 'utf8', maxBuffer: 128 * 1024, shell: false, timeout: 15_000,
  });
  if (result.status !== 0) throw Error('Could not read the verified archive with system tar.');
  return result.stdout;
}

function main() {
  if (process.argv.length !== 4) throw Error('Usage: node tools/shared/restore-ws.mjs <ws-8.23.2.tgz> <new vendor/ws directory>');
  const [input, output] = process.argv.slice(2).map((p) => resolve(p));
  const from = lstatSync(input);
  if (!from.isFile() || from.size < 1 || from.size > 1_000_000) throw Error('Expected a bounded, regular .tgz file.');
  if (basename(output) !== 'ws' || !lstatSync(dirname(output)).isDirectory()) throw Error('Use a new ws directory under an existing staging vendor directory.');
  const target = join(realpathSync(dirname(output)), 'ws');
  if (existsSync(target)) throw Error('Refusing to overwrite an existing ws directory.');
  const data = readFileSync(input);
  if (data.byteLength !== from.size || createHash('sha512').update(data).digest('base64') !== expectedSRI) {
    throw Error('Official ws 8.23.2 integrity check failed.');
  }

  const scratch = mkdtempSync(join(tmpdir(), 'vox-verified-ws-'));
  try {
    const archive = join(scratch, 'verified.tgz');
    writeFileSync(archive, data, { flag: 'wx', mode: 0o600 });
    const entries = tar(['-tzf', archive]).split(/\r?\n/u).filter(Boolean)
      .filter((entry) => entry !== 'package/' && entry !== 'package/lib/').sort();
    if (entries.length !== allowed.length || entries.some((entry, i) => entry !== `package/${allowed[i]}`)) {
      throw Error('Unexpected upstream archive members.');
    }
    tar(['-xzf', archive, '-C', scratch]);
    const packagePath = join(scratch, 'package');
    if (!lstatSync(packagePath).isDirectory() || !lstatSync(join(packagePath, 'lib')).isDirectory()) throw Error('Unexpected archive layout.');
    if (allowed.some((path) => !lstatSync(join(packagePath, path)).isFile())) throw Error('Unexpected upstream file type.');
    if (JSON.parse(readFileSync(join(packagePath, 'package.json'), 'utf8')).version !== '8.23.2') throw Error('Unexpected ws version.');

    mkdirSync(target);
    mkdirSync(join(target, 'lib'));
    for (const name of allowed) copyFileSync(join(packagePath, name), join(target, name), constants.COPYFILE_EXCL);
    console.log(`Restored ws 8.23.2: ${allowed.length} files, including the original MIT LICENSE. No scripts ran.`);
  } finally {
    rmSync(scratch, { recursive: true, force: true });
  }
}

try {
  main();
} catch (error) {
  console.error(error.message);
  process.exitCode = 1;
}
