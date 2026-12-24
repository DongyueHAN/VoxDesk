#!/usr/bin/env node
// SPDX-License-Identifier: GPL-3.0-only
// No installation/extraction. Stream bounded downloads and accept only pinned bytes.
import { createHash, randomUUID } from 'node:crypto';
import fs from 'node:fs';
import { resolve, join } from 'node:path';

const releases = 'https://github.com/k2-fsa/sherpa-onnx/releases/download/';
const voice = 'https://raw.githubusercontent.com/DongyueHAN/vox-assistant-plugin/00cf91dfeaf7419e1b2f0fc19965a831906ced17/assets/macos-voice/';
const assets = [
  ['sherpa_onnx_core-2.0.3-py3-none-win_amd64.whl', 'https://files.pythonhosted.org/packages/86/60/267823e104a5856b38601784ae6ca388cd00f219b49c8e78de380ceb63b0/sherpa_onnx_core-2.0.3-py3-none-win_amd64.whl', '798ba3803b6461bac9eca5a7f3927f04e7a54173155e3f0479e6abd89bb4bc59', 20000000],
  ['onnxruntime-win-x64-1.28.2.zip', 'https://github.com/microsoft/onnxruntime/releases/download/v1.28.2/onnxruntime-win-x64-1.28.2.zip', 'c4eedd29489d5feca21866d054638416f3655bf6b18851b3b6b85c8313e95c35', 78620837],
  ['sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8-2024-07-17.tar.bz2', releases + 'asr-models/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8-2024-07-17.tar.bz2', '7d1efa2138a65b0b488df37f8b89e3d91a60676e416f515b952358d83dfd347e', 163002883],
  ['sherpa-onnx-zipvoice-distill-int8-zh-en-emilia.tar.bz2', releases + 'tts-models/sherpa-onnx-zipvoice-distill-int8-zh-en-emilia.tar.bz2', '77219c8b40f4ee8d73a7f902305ff6c1128ef9b54461c41b4ca6ed890b6c2803', 109162785],
  ['vocos_24khz.onnx', releases + 'vocoder-models/vocos_24khz.onnx', 'bcb3b970e384161c4d634f0bb9e999ff1c471b34c9bc0b1049a5014065ed3cc0', 54157409],
  ['reference.wav', voice + 'reference.wav', '55cdd36babcb641c99840f9ddfe44aeb5f8b9eaf8834dfb6570d67642690887b', 234284],
  ['reference.txt', voice + 'reference.txt', 'ab910f239b2cd3c6d99a4c0a1623ca507583fe0589f8ed72660419e2d670610d', 75],
  ['profile.json', voice + 'profile.json', '03b3d640354f83b76b758b0cf8e5d28464598bb7b218bfac358a146336acc046', 107],
];
const hosts = new Set(['github.com', 'release-assets.githubusercontent.com', 'objects.githubusercontent.com',
  'raw.githubusercontent.com', 'files.pythonhosted.org']);
const [mode, cache = '', ...options] = process.argv.slice(2);
const only = options.filter((option) => option.startsWith('--only='));
const allowLicensed = options.includes('--accept-noncommercial');
if (only.length > 1 || options.some((option) => !option.startsWith('--only=') && option !== '--accept-noncommercial')) {
  throw Error('Unknown options');
}
const selected = only.length
  ? assets.filter(([name]) => name === only[0].slice('--only='.length))
  : assets;
if (!selected.length || !['plan', 'verify', 'fetch'].includes(mode) || (mode !== 'plan' && !cache)) {
  throw Error('Usage: node fetch-win-inputs.mjs <plan|verify|fetch> [cache-dir] [--only=exact-filename] [--accept-noncommercial]');
}
if (mode === 'plan') {
  for (const [name, url, hash, maxBytes] of selected) console.log(name, hash, maxBytes, url);
} else {
  const directory = resolve(cache);
  if (mode === 'fetch') fs.mkdirSync(directory, { recursive: true });
  if (!fs.lstatSync(directory).isDirectory() || fs.realpathSync(directory) !== directory) throw Error('Use a direct cache directory');
  for (const [name, url, hash, maximum] of selected) {
    const file = join(directory, name);
    if (mode === 'fetch' && !fs.existsSync(file)) {
      if (name.includes('zipvoice-distill') && !allowLicensed) {
        throw Error('Review the ZipVoice CC BY-NC model terms first; acknowledge noncommercial scope explicitly.');
      }
      await download(url, file, hash, maximum);
    }
    await verify(file, hash, maximum);
    console.log('PASS', name);
  }
}
async function verify(file, pin, maximum) {
  const stat = fs.lstatSync(file);
  if (!stat.isFile() || stat.nlink !== 1 || stat.size < 1 || stat.size > maximum) throw Error('Unexpected file size or type: ' + file);
  const sum = createHash('sha256');
  for await (const bytes of fs.createReadStream(file)) sum.update(bytes);
  if (sum.digest('hex') !== pin) throw Error('SHA-256 mismatch: ' + file);
}
async function download(uri, target, hash, max) {
  let url = new URL(uri);
  const temp = target + '.partial-' + randomUUID();
  const t = AbortSignal.timeout(300000);
  let fd;
  let created = false;
  try {
    let res;
    for (let i = 0; i < 6; i++) {
      if (url.protocol !== 'https:' || url.username || url.password || (url.port && url.port !== '443') || !hosts.has(url.hostname)) {
        throw Error('Unapproved distribution host');
      }
      res = await fetch(url, { redirect: 'manual', signal: t });
      if (res.status >= 300 && res.status < 400) {
        const location = res.headers.get('location');
        await res.body?.cancel();
        if (!location) throw Error('Redirect without Location');
        url = new URL(location, url);
        res = null;
        continue;
      }
      break;
    }
    if (!res?.ok || !res.body) throw Error('Fetch failed: ' + (res?.status ?? 'redirect limit'));
    fd = fs.openSync(temp, 'wx');
    created = true;
    const sum = createHash('sha256');
    let size = 0;
    for await (const bytes of res.body) {
      size += bytes.length;
      if (size > max) throw Error('Download exceeds bound');
      sum.update(bytes);
      for (let i = 0; i < bytes.length;) i += fs.writeSync(fd, bytes, i, bytes.length - i);
    }
    fs.closeSync(fd);
    fd = undefined;
    if (size < 1 || sum.digest('hex') !== hash) throw Error('Downloaded asset SHA-256 mismatch');
    fs.linkSync(temp, target); // no overwrite, same cache volume
  } finally {
    if (fd !== undefined) fs.closeSync(fd);
    if (created) fs.unlinkSync(temp);
  }
}
