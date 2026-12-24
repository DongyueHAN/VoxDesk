#!/usr/bin/env node
// SPDX-License-Identifier: GPL-3.0-only
// Non-executing verification of versioned third-party and authorized voice inputs.
import fs from 'node:fs';
import { resolve, join } from 'node:path';
import { createHash } from 'node:crypto';
const input = process.argv[2];
if (!input || process.argv.length !== 3) throw Error('Usage: node verify-win-layout.mjs <stage/plugin>');
const root = resolve(input);
const slots = [
  [
    "vendor/ws/browser.js",
    "010da44addea1d88b2b732540c3f1fd0cbcb28926b96623d4c64222e0ead2d0e"
  ],
  [
    "vendor/ws/index.js",
    "924564d5be26d59b9682c4263f68320e48dde7240bd2d1ad17ec305537429dd2"
  ],
  [
    "vendor/ws/lib/buffer-util.js",
    "623dc330f5b5893ce08d37a373a8c2009fa8bb287ded91fdd64e435457e0fcca"
  ],
  [
    "vendor/ws/lib/constants.js",
    "391e823142b8b370e55a2fd32b022deaf03b8415c56000009674ebc86a0b4f86"
  ],
  [
    "vendor/ws/lib/event-target.js",
    "c45d3c6e12d170c860c0c3f1a050aa0f864d9806632b609a1e607d675aba128c"
  ],
  [
    "vendor/ws/lib/extension.js",
    "852564f0f6b460287043803eae732666fb5610f676874354fc89f06aa4e986ed"
  ],
  [
    "vendor/ws/lib/limiter.js",
    "e0469d4b83f6ba764b15f80e1766b75c136fbff68f048f4c050f0b1c7f065f69"
  ],
  [
    "vendor/ws/lib/permessage-deflate.js",
    "56057597671f9f9062602604d4fcc83a44e61aac319d16660c18f2809aa94431"
  ],
  [
    "vendor/ws/lib/receiver.js",
    "f649de29a73c072f9e4d1c283b14e874a2528f357cf1ba921803da41893093b0"
  ],
  [
    "vendor/ws/lib/sender.js",
    "b343e24310aeb924e713767fb7cd445bccf4f3cc3504ceb2c56ce76b89c1cf45"
  ],
  [
    "vendor/ws/lib/stream.js",
    "a56fcb6e2b152097ee820b6f5410b1f71e59819b45d08d9f8bda588fe39070ec"
  ],
  [
    "vendor/ws/lib/subprotocol.js",
    "be3f6323d6f549568577dcba9004c1479d95c65a7abb0fe0c582875b9fac0b7c"
  ],
  [
    "vendor/ws/lib/validation.js",
    "ccf4c146401e00fa0e5d46ededf256e53a2b5ace832880933566f9a26d22e62e"
  ],
  [
    "vendor/ws/lib/websocket-server.js",
    "b2beb104dd570adbf6b93c5d927b6e7c0dd4726008ec4015280b2e0f407a0c1b"
  ],
  [
    "vendor/ws/lib/websocket.js",
    "cf4c7fffcbd2d1301d02422deb4afcbdcfeeaa9d92b1c54aa5d8da19fffd8f16"
  ],
  [
    "vendor/ws/LICENSE",
    "2b29dcfe0d6471f7e8c92c5fb38c9f93edee10330937055440192f1832b1ecef"
  ],
  [
    "vendor/ws/package.json",
    "b18a49c9e102ad02a167a0b9ab99e653c2e3880c749f5e96dc90a349cd836fc8"
  ],
  [
    "vendor/ws/README.md",
    "9fee727f0a8c7fbebca126ba23e7449ffaf6b7cfb871b7bf80a19018fe8218f4"
  ],
  [
    "vendor/ws/wrapper.mjs",
    "fe154662301fd558f935f9c217fccbe7a7dac02ff39e648a000589403ff27c7f"
  ],
  [
    "voice/asr/LICENSE",
    "221c6df10b0931a5629adad671ea48fb7747e034c414b6d2bfa275bc3dd4ea17"
  ],
  [
    "voice/asr/model.int8.onnx",
    "c71f0ce00bec95b07744e116345e33d8cbbe08cef896382cf907bf4b51a2cd51"
  ],
  [
    "voice/asr/README.md",
    "763991a00edaea534ab36bf1b7cf89e61e911666dcfabbba71f91f9f7c593a63"
  ],
  [
    "voice/asr/tokens.txt",
    "f449eb28dc567533d7fa59be34e2abca8784f771850c78a47fb731a31429a1dc"
  ],
  [
    "voice/kws-wenetspeech/decoder.int8.onnx",
    "fe53b8d6a07bc5373d1770649025a5a985c8fb3dab70323386a1b73aacba0546"
  ],
  [
    "voice/kws-wenetspeech/encoder.int8.onnx",
    "017af32f2c0138f931d05fbc009ee864295e910aff304f77d2f563815fc834fb"
  ],
  [
    "voice/kws-wenetspeech/joiner.int8.onnx",
    "431de10b554f134ef8af320feea2db337e641290449a3d3f6cb6e5f5fd2c9c3d"
  ],
  [
    "voice/kws-wenetspeech/tokens.txt",
    "72316508d9119696145abc6f1f8cdc46287535c34e5ce7e595f845cb1499cf2e"
  ],
  [
    "voice/native/onnxruntime.dll",
    "7f66f939a881baf4f46a2216496798edf4a1429878b646d12674aa62f27d8a25"
  ],
  [
    "voice/native/sherpa-onnx-c-api.dll",
    "7e68a48e07aec932f19193e9a6e11edf3b7de6ee80b5275c61ae2e1a59df99f6"
  ],
  [
    "voice/silero_vad.onnx",
    "f6f4407b41e05e277e7f5cfd9b9ae957b1dfe763c6076a934734c0b448e09b31"
  ],
  [
    "voice/studio/profile.json",
    "03b3d640354f83b76b758b0cf8e5d28464598bb7b218bfac358a146336acc046"
  ],
  [
    "voice/studio/reference.txt",
    "ab910f239b2cd3c6d99a4c0a1623ca507583fe0589f8ed72660419e2d670610d"
  ],
  [
    "voice/studio/reference.wav",
    "55cdd36babcb641c99840f9ddfe44aeb5f8b9eaf8834dfb6570d67642690887b"
  ],
  [
    "voice/studio/zipvoice/CMUdict-LICENSE.txt",
    "bd4ce8e44170a5f9f481310ca85c51de3c4f851a65e679b40e603b143bd3542a"
  ],
  [
    "voice/studio/zipvoice/decoder.int8.onnx",
    "3cc2e08a96610d7ea1b227398e97cdbbe0414499741d3aec0b8113db2a2ab251"
  ],
  [
    "voice/studio/zipvoice/encoder.int8.onnx",
    "f2de9a761a85e5ddd125dee6e05bad1c7ee92c11b83b4d775dab216a6aa41379"
  ],
  [
    "voice/studio/zipvoice/english-words.txt",
    "86b32ddc7453ce3bac6e0ec9c02535d09c2fb7f06ff3ace37ec472e87a7c6a31"
  ],
  [
    "voice/studio/zipvoice/lexicon.txt",
    "dbfb9e22c3ce4d523c23321130bd1984ee09e952d91891d38193173b4a57d7e1"
  ],
  [
    "voice/studio/zipvoice/tokens.txt",
    "ce98c1afc5f7a20c2484dffdd68a1fff0a4a2cc707328833750c4476c37cdbda"
  ],
  [
    "voice/studio/zipvoice/vocos_24khz.onnx",
    "bcb3b970e384161c4d634f0bb9e999ff1c471b34c9bc0b1049a5014065ed3cc0"
  ]
];
let errors = 0;
for (const [slot, pin] of slots) {
  const p = join(root, ...slot.split('/'));
  try {
    const s = fs.lstatSync(p);
    if (!s.isFile() || s.nlink !== 1) throw Error('not a regular single-link file');
    const h = createHash('sha256');
    for await (const chunk of fs.createReadStream(p)) h.update(chunk);
    if (h.digest('hex') !== pin) throw Error('SHA-256 mismatch');
  } catch {
    errors++;
    console.error('MISSING OR MISMATCH', slot);
  }
}
if (errors) throw Error(errors + ' of ' + slots.length + ' inputs missing or different');
console.log('PASS', slots.length, 'third-party/runtime/reference components. No executables, code, installation, or audio were tested.');
