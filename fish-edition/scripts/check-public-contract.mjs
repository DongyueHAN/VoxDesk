import { spawnSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';

const expectedNode = '24.14.0';
if (process.versions.node !== expectedNode) {
  console.error(`Shared clean-checkout smoke requires Node ${expectedNode}, found ${process.versions.node}.`);
  process.exit(1);
}

const result = spawnSync(process.execPath, ['--test', 'tests/speech-contract.test.mjs'], {
  cwd: fileURLToPath(new URL('../', import.meta.url)),
  stdio: 'inherit',
  shell: false,
});
if (result.error) {
  console.error('Could not start the Node test runner:', result.error.code);
  process.exit(1);
}
process.exitCode = result.status ?? 1;
