// SPDX-License-Identifier: GPL-3.0-only
import {createHash} from 'node:crypto';
import {lstat, mkdir, readFile, realpath, writeFile} from 'node:fs/promises';
import {basename, dirname, join, resolve} from 'node:path';
import {fileURLToPath} from 'node:url';

const revision = 'cd8f353b36d73528e64e1f0098ae630be52c2798';
const publicRoot = new URL(`https://raw.githubusercontent.com/DongyueHAN/vox-assistant-plugin/${revision}/assets/ui-media/`);
const files = {
  "portrait.webp": [
    "portrait.webp",
    36010,
    "bddd7fca4a36307eef592b8d9ee437f37a580011b9228c58b35ae47b944a2def"
  ],
  "mark.webp": [
    "mark.webp",
    45922,
    "b4420b2d163e36f76426b43d474003b060725d42d4e25e8b884e54d679b0707c"
  ],
  "wake-1.pcm": [
    "windows/wake-1.pcm",
    32256,
    "2f3162156ecac2d23b5794156e060310ebb4cb50a3a9ef409ae757a4e7590aac"
  ],
  "wake-2.pcm": [
    "windows/wake-2.pcm",
    32256,
    "11ceeae5011eed749b7c2cc086ced209fd934c891632431bd17f203b58a7170d"
  ],
  "wake-3.pcm": [
    "windows/wake-3.pcm",
    50176,
    "b4daf8934a50e8b91f7e04bf7f91401f1d0fa6ccf56253b5fc7e07002b82daad"
  ]
};
const mediaProfiles = {
  windows: ['portrait.webp','mark.webp','wake-1.pcm','wake-2.pcm','wake-3.pcm'],
  'shared-art': ['portrait.webp','mark.webp'],
};

async function verified(name, offlineRoot) {
  const [source, size, pin] = files[name];
  let raw;
  if (offlineRoot) {
    const path = join(offlineRoot, source);
    const st = await lstat(path);
    if (!st.isFile() || st.size !== size) throw Error(`Invalid asset file: ${name}`);
    raw = await readFile(path);
  } else {
    const response = await fetch(new URL(source, publicRoot), {redirect:'error',signal:AbortSignal.timeout(20_000)});
    if (!response.ok || !response.body) throw Error(`Approved asset unavailable: ${name} (HTTP ${response.status})`);
    let bytes = 0;
    const chunks = [];
    for await (const chunk of response.body) {
      bytes += chunk.byteLength;
      if (bytes > size) throw Error(`Approved asset exceeds its pinned size: ${name}`);
      chunks.push(chunk);
    }
    raw = Buffer.concat(chunks, bytes);
  }
  if (raw.length !== size || createHash('sha256').update(raw).digest('hex') !== pin) throw Error(`Approved asset SHA-256 mismatch: ${name}`);
  return [name, raw, pin];
}

/** Materializes only the separately approved original files, never a client, host, or model. */
export async function prepareUiMedia(profile, output, offlineRoot) {
  if (!Object.hasOwn(mediaProfiles, profile)) throw Error('Expected windows or shared-art. Mac must not substitute Win cues.');
  const files = await Promise.all(mediaProfiles[profile].map((name)=>verified(name, offlineRoot)));
  const target = join(await realpath(dirname(resolve(output))),basename(resolve(output)));
  await mkdir(target,{mode:0o700});
  for (const [name,raw] of files) await writeFile(join(target,name),raw,{flag:'wx',mode:0o600});
  await writeFile(join(target,'manifest.json'),JSON.stringify(Object.fromEntries(files.map(([name,,pin])=>[name,pin])),null,2)+'\n',{flag:'wx',mode:0o600});
  return files.length;
}

if (process.argv[1] && resolve(process.argv[1])===fileURLToPath(import.meta.url)) {
  const [profile,output,flag,offline,...extra]=process.argv.slice(2);
  try {
    if (!profile || !output || (flag !== undefined && (flag !== '--offline-from' || !offline)) || extra.length) {
      throw Error('Usage: node tools/shared/prepare-ui-media.mjs <windows|shared-art> <new output dir> [--offline-from <asset checkout /assets/ui-media>]');
    }
    const count=await prepareUiMedia(profile,output,offline?resolve(offline):null);
    console.log(`Prepared ${count} approved ${profile} UI files and their pinned build manifest.`);
  } catch (error) { console.error(error.message);process.exitCode=1; }
}
