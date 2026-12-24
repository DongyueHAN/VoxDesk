#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-only
"""Assemble only verified source and runtime inputs, with optional new local native build outputs.
No audio, host, models, or installed programs are executed. Work only in caller-selected new directory."""
import argparse, hashlib, json, shutil, subprocess, tarfile
from pathlib import Path, PurePosixPath

PIN = {
  "vendor/ws/browser.js": "010da44addea1d88b2b732540c3f1fd0cbcb28926b96623d4c64222e0ead2d0e",
  "vendor/ws/index.js": "924564d5be26d59b9682c4263f68320e48dde7240bd2d1ad17ec305537429dd2",
  "vendor/ws/lib/buffer-util.js": "623dc330f5b5893ce08d37a373a8c2009fa8bb287ded91fdd64e435457e0fcca",
  "vendor/ws/lib/constants.js": "391e823142b8b370e55a2fd32b022deaf03b8415c56000009674ebc86a0b4f86",
  "vendor/ws/lib/event-target.js": "c45d3c6e12d170c860c0c3f1a050aa0f864d9806632b609a1e607d675aba128c",
  "vendor/ws/lib/extension.js": "852564f0f6b460287043803eae732666fb5610f676874354fc89f06aa4e986ed",
  "vendor/ws/lib/limiter.js": "e0469d4b83f6ba764b15f80e1766b75c136fbff68f048f4c050f0b1c7f065f69",
  "vendor/ws/lib/permessage-deflate.js": "56057597671f9f9062602604d4fcc83a44e61aac319d16660c18f2809aa94431",
  "vendor/ws/lib/receiver.js": "f649de29a73c072f9e4d1c283b14e874a2528f357cf1ba921803da41893093b0",
  "vendor/ws/lib/sender.js": "b343e24310aeb924e713767fb7cd445bccf4f3cc3504ceb2c56ce76b89c1cf45",
  "vendor/ws/lib/stream.js": "a56fcb6e2b152097ee820b6f5410b1f71e59819b45d08d9f8bda588fe39070ec",
  "vendor/ws/lib/subprotocol.js": "be3f6323d6f549568577dcba9004c1479d95c65a7abb0fe0c582875b9fac0b7c",
  "vendor/ws/lib/validation.js": "ccf4c146401e00fa0e5d46ededf256e53a2b5ace832880933566f9a26d22e62e",
  "vendor/ws/lib/websocket-server.js": "b2beb104dd570adbf6b93c5d927b6e7c0dd4726008ec4015280b2e0f407a0c1b",
  "vendor/ws/lib/websocket.js": "cf4c7fffcbd2d1301d02422deb4afcbdcfeeaa9d92b1c54aa5d8da19fffd8f16",
  "vendor/ws/LICENSE": "2b29dcfe0d6471f7e8c92c5fb38c9f93edee10330937055440192f1832b1ecef",
  "vendor/ws/package.json": "b18a49c9e102ad02a167a0b9ab99e653c2e3880c749f5e96dc90a349cd836fc8",
  "vendor/ws/README.md": "9fee727f0a8c7fbebca126ba23e7449ffaf6b7cfb871b7bf80a19018fe8218f4",
  "vendor/ws/wrapper.mjs": "fe154662301fd558f935f9c217fccbe7a7dac02ff39e648a000589403ff27c7f",
  "voice/asr/LICENSE": "221c6df10b0931a5629adad671ea48fb7747e034c414b6d2bfa275bc3dd4ea17",
  "voice/asr/model.int8.onnx": "c71f0ce00bec95b07744e116345e33d8cbbe08cef896382cf907bf4b51a2cd51",
  "voice/asr/README.md": "763991a00edaea534ab36bf1b7cf89e61e911666dcfabbba71f91f9f7c593a63",
  "voice/asr/tokens.txt": "f449eb28dc567533d7fa59be34e2abca8784f771850c78a47fb731a31429a1dc",
  "voice/kws-wenetspeech/decoder.int8.onnx": "fe53b8d6a07bc5373d1770649025a5a985c8fb3dab70323386a1b73aacba0546",
  "voice/kws-wenetspeech/encoder.int8.onnx": "017af32f2c0138f931d05fbc009ee864295e910aff304f77d2f563815fc834fb",
  "voice/kws-wenetspeech/joiner.int8.onnx": "431de10b554f134ef8af320feea2db337e641290449a3d3f6cb6e5f5fd2c9c3d",
  "voice/kws-wenetspeech/tokens.txt": "72316508d9119696145abc6f1f8cdc46287535c34e5ce7e595f845cb1499cf2e",
  "voice/native/onnxruntime.dll": "7f66f939a881baf4f46a2216496798edf4a1429878b646d12674aa62f27d8a25",
  "voice/native/sherpa-onnx-c-api.dll": "7e68a48e07aec932f19193e9a6e11edf3b7de6ee80b5275c61ae2e1a59df99f6",
  "voice/silero_vad.onnx": "f6f4407b41e05e277e7f5cfd9b9ae957b1dfe763c6076a934734c0b448e09b31",
  "voice/studio/profile.json": "03b3d640354f83b76b758b0cf8e5d28464598bb7b218bfac358a146336acc046",
  "voice/studio/reference.txt": "ab910f239b2cd3c6d99a4c0a1623ca507583fe0589f8ed72660419e2d670610d",
  "voice/studio/reference.wav": "55cdd36babcb641c99840f9ddfe44aeb5f8b9eaf8834dfb6570d67642690887b",
  "voice/studio/zipvoice/CMUdict-LICENSE.txt": "bd4ce8e44170a5f9f481310ca85c51de3c4f851a65e679b40e603b143bd3542a",
  "voice/studio/zipvoice/decoder.int8.onnx": "3cc2e08a96610d7ea1b227398e97cdbbe0414499741d3aec0b8113db2a2ab251",
  "voice/studio/zipvoice/encoder.int8.onnx": "f2de9a761a85e5ddd125dee6e05bad1c7ee92c11b83b4d775dab216a6aa41379",
  "voice/studio/zipvoice/english-words.txt": "86b32ddc7453ce3bac6e0ec9c02535d09c2fb7f06ff3ace37ec472e87a7c6a31",
  "voice/studio/zipvoice/lexicon.txt": "dbfb9e22c3ce4d523c23321130bd1984ee09e952d91891d38193173b4a57d7e1",
  "voice/studio/zipvoice/tokens.txt": "ce98c1afc5f7a20c2484dffdd68a1fff0a4a2cc707328833750c4476c37cdbda",
  "voice/studio/zipvoice/vocos_24khz.onnx": "bcb3b970e384161c4d634f0bb9e999ff1c471b34c9bc0b1049a5014065ed3cc0"
}
PINB = {
    'sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8-2024-07-17.tar.bz2':'7d1efa2138a65b0b488df37f8b89e3d91a60676e416f515b952358d83dfd347e',
    'sherpa-onnx-zipvoice-distill-int8-zh-en-emilia.tar.bz2':'77219c8b40f4ee8d73a7f902305ff6c1128ef9b54461c41b4ca6ed890b6c2803',
    'cmu-cmudict.dict':'81917843c7f44ce2b094ac63873c2c7a4cf802040792c455ba3ca406891c3d22',
    'cmu-LICENSE':'bd4ce8e44170a5f9f481310ca85c51de3c4f851a65e679b40e603b143bd3542a',
    'voice/kws-wenetspeech/LICENSE':'cfc7749b96f63bd31c3c42b5c471bf756814053e847c10f3eb003417bc523d30',
}
VOICE_JS = 'dsh-route english-context filename-speech history-v1 history journal-availability journal model numeric-speech pending-intent process provider-settings safe-journal sense-ledger service settings text-budget wire-contract work-intent'.split()
HOST_SRC = ['cordis.patch.yml','demo/media-config.mjs','lib/index.js','lib/bridge.mjs','package.json','voice/input.js'] + ['voice/'+name+'.mjs' for name in VOICE_JS]
# Native xz_hit compares this internal label. Only the preceding phones are spoken.
DEFAULT_WAKE = 'n ǐ h ǎo d à f éi y ú @小紫小紫\n'
ARCHIVES = [
 ('sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8-2024-07-17.tar.bz2','voice/asr', ['LICENSE','README.md','tokens.txt','model.int8.onnx']),
 ('sherpa-onnx-zipvoice-distill-int8-zh-en-emilia.tar.bz2','zip-base', ['encoder.int8.onnx','decoder.int8.onnx','tokens.txt','lexicon.txt']),
]

def check(p,sha):
    if not p.is_file() or p.is_symlink() or sha is None: raise ValueError('Unverified input: '+p.name)
    with p.open('rb') as f: actual=hashlib.file_digest(f,'sha256').hexdigest()
    if actual!=sha: raise ValueError('Digest mismatch: '+p.name)
    return actual

def copy(src, dst, sha=None):
    if not src.is_file() or src.is_symlink(): raise ValueError('Invalid input: '+src.name)
    if sha is not None: check(src,sha)
    dst.parent.mkdir(parents=True,exist_ok=True)
    with src.open('rb') as s, dst.open('xb') as d: shutil.copyfileobj(s,d,1024*1024)

def unpack_selected(archive, dst, names):
    """Read only explicitly listed regular members; never unpack link paths or an entire archive."""
    check(archive,PINB[archive.name])
    seen=set()
    prefix=archive.name.removesuffix('.tar.bz2')
    map_={prefix+'/'+n:n for n in names}
    dst.mkdir(parents=True,exist_ok=True)
    with tarfile.open(archive,'r|bz2') as tar:
        for entry in tar:
            name=PurePosixPath(entry.name).as_posix()
            if name not in map_: continue
            if (not entry.isfile()) or (name in seen): raise ValueError('Unexpected archive duplicate/type')
            with tar.extractfile(entry) as s, (dst/map_[name]).open('xb') as d: shutil.copyfileobj(s,d,1024*1024)
            seen.add(name)
    if seen!=set(map_): raise ValueError('Archive member mismatch: '+archive.name)

def wake_keyword_bytes(token_text, text=DEFAULT_WAKE):
    labels=text.split()
    if labels!=DEFAULT_WAKE.split():
        raise ValueError('Expected Fish Edition wake phones and native event label')
    model_tokens={r.rsplit(maxsplit=1)[0] for r in token_text.splitlines() if r.strip()}
    if not set(labels[:-1])<=model_tokens:
        raise ValueError('Wake template contains tokens missing from the pinned model')
    return (' '.join(labels)+'\n').encode('utf8')

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    for flag in ('sources','renderer','archives','vendor-layout','out'):
        parser.add_argument('--'+flag,type=Path,required=True)
    parser.add_argument('--native-out',type=Path,help='new clean-build output, not a previous installation')
    parser.add_argument('--kws-keywords',type=Path,help='separately authored/authorized local wake-word file')
    cfg=parser.parse_args()
    src,root,cache,assets=(cfg.sources.resolve(),cfg.out.resolve(),cfg.archives.resolve(),cfg.vendor_layout.resolve())
    root.mkdir(exist_ok=False)
    plug=root/'plugin'
    source=src/'platforms/windows/arch/plugin'
    for rel in HOST_SRC: copy(source/rel,plug/rel)
    for name in ('controller.mjs','continuation.mjs','interruption.mjs','worker.mjs',
                 'worker.py','inference.py','natural.py'):
        rel='voice/duplex/'+name
        copy(source/rel,plug/rel)
    copy(src/'LICENSE',plug/'LICENSE')
    copy(cfg.renderer,plug/'lib/client.js')
    for name,target,members in ARCHIVES: unpack_selected(cache/name,(root if target=='zip-base' else plug)/target,members)
    for rel,pin in PIN.items():
        if rel.startswith('voice/asr/') or rel.startswith('voice/studio/zipvoice/'): continue
        copy(assets/rel,plug/rel,pin)
    for rel,pin in PINB.items():
        if rel.startswith('voice/kws-wenetspeech/'): copy(assets/rel,plug/rel,pin)
    zipdir=plug/'voice/studio/zipvoice'
    for n in ('encoder.int8.onnx','decoder.int8.onnx','tokens.txt'):
        copy(root/'zip-base'/n,zipdir/n,PIN['voice/studio/zipvoice/'+n])
    copy(cache/'vocos_24khz.onnx',zipdir/'vocos_24khz.onnx',PIN['voice/studio/zipvoice/vocos_24khz.onnx'])
    d,l=cache/'cmu-cmudict.dict',cache/'cmu-LICENSE'
    check(d,PINB[d.name]);check(l,PINB[l.name])
    subprocess.run(['node',str(src/'platforms/windows/build-english.mjs'),str(d),str(l),str(root/'zip-base'),str(zipdir)],check=True)
    for rel,hash_ in PIN.items():check(plug/rel,hash_)
    verified_count=len(PIN)
    pending=[]
    if cfg.native_out:
        for name in ('xiaozitts.exe','xiaoziears.exe'): copy(cfg.native_out/name,plug/'voice/native'/name)
    else:
        pending.append('two new offline-built Rust workers')
    token_file=plug/'voice/kws-wenetspeech/tokens.txt'
    kw_text=cfg.kws_keywords.read_text(encoding='utf8') if cfg.kws_keywords else DEFAULT_WAKE
    with (plug/'voice/kws-wenetspeech/keywords.txt').open('xb') as f:
        f.write(wake_keyword_bytes(token_file.read_text(encoding='utf8'),kw_text))
    copy(source/'THIRD-PARTY.md',plug/'THIRD-PARTY.md')
    receipt={'verifiedVendorAndVoiceSlots':verified_count,'newNativeWorkersSupplied':cfg.native_out is not None,'wakeKeywordSource':'explicit' if cfg.kws_keywords else 'project-default','pending':pending,'hostTested':False,'packagePrepared':not pending,'installed':False}
    (root/'ASSEMBLY-NOT-AN-INSTALLATION.json').write_text(json.dumps(receipt,indent=2),encoding='utf8')
    print(json.dumps(receipt))

if __name__=='__main__':main()
