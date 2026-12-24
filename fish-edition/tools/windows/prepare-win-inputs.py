#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-only
"""Recreate only needed vendor inputs from a caller-fetched, pinned downloads folder. No host discovery."""
import argparse, hashlib, json, tarfile, zipfile
from pathlib import Path, PurePosixPath

WHEEL = 'sherpa_onnx_core-2.0.3-py3-none-win_amd64.whl'
ORT = 'onnxruntime-win-x64-1.28.2.zip'
WS = 'ws-8.23.2.tgz'
TOOL_PINS = {
 WHEEL: '798ba3803b6461bac9eca5a7f3927f04e7a54173155e3f0479e6abd89bb4bc59',
 ORT: 'c4eedd29489d5feca21866d054638416f3655bf6b18851b3b6b85c8313e95c35',
 'voice/silero_vad.onnx':'f6f4407b41e05e277e7f5cfd9b9ae957b1dfe763c6076a934734c0b448e09b31',
 'voice/kws-wenetspeech/LICENSE':'cfc7749b96f63bd31c3c42b5c471bf756814053e847c10f3eb003417bc523d30',
 'include/sherpa-onnx/c-api/c-api.h':'eb381cae3813f7eed54fef71f853eacaf214b84682e445519f3853500747bb6d',
 'lib/sherpa-onnx-c-api.lib':'7b3e0575f50b6fe6da74bc71ec96d763314c77218fc8d9e9c064f5cb0010af7b',
}
SYS = ['lib/onnxruntime.dll','lib/sherpa-onnx-c-api.dll','include/sherpa-onnx/c-api/c-api.h','lib/sherpa-onnx-c-api.lib']

def digest(data):
    return hashlib.sha256(data).hexdigest()

def digest_file(path):
    if not path.is_file() or path.is_symlink(): raise ValueError('Missing or non-regular input: '+path.name)
    with path.open('rb') as f:return hashlib.file_digest(f,'sha256').hexdigest()

def checked_contents(path, maximum, pin):
    if not path.is_file() or path.is_symlink() or path.stat().st_size>maximum:
        raise ValueError('Missing or oversized fixed input: '+path.name)
    data=path.read_bytes()
    if digest(data)!=pin:raise ValueError('Digest mismatch: '+path.name)
    return data

def file_checked(path,hash_):
    if digest_file(path)!=hash_: raise ValueError('Digest mismatch: '+path.name)

def write_at(root, rel, data, pin=None):
    n=PurePosixPath(rel)
    if n.is_absolute() or '..' in n.parts or '\\' in rel:raise ValueError('Invalid output name')
    if pin and digest(data)!=pin: raise ValueError('Member digest mismatch: '+n.name)
    path=root.joinpath(*n.parts)
    path.parent.mkdir(parents=True,exist_ok=True)
    with path.open('xb') as f:f.write(data)

def zip_slot(z, name, limit):
    info=z.getinfo(name)
    if info.is_dir() or info.file_size>limit or ((info.external_attr>>16)&0o170000)==0o120000:
        raise ValueError('Unsupported or oversized ZIP member')
    return z.read(info)

def extract_ws(path,root,pins):
    if not path.is_file() or path.is_symlink() or path.stat().st_size>2*1024*1024:raise ValueError('Missing or oversized ws tarball')
    expected={k.removeprefix('vendor/ws/'):v for k,v in pins.items() if k.startswith('vendor/ws/')}
    selected={}
    with tarfile.open(path,'r|gz') as tar:
        for m in tar:
            name=PurePosixPath(m.name).as_posix().removeprefix('package/')
            if name not in expected:continue
            if (not m.isfile()) or name in selected or m.size>524288:
                raise ValueError('Invalid ws archive member')
            with tar.extractfile(m) as f: data=f.read()
            if digest(data)!=expected[name]:raise ValueError('Unpinned ws entry: '+name)
            selected[name]=data
    if set(selected)!=set(expected):raise ValueError('Wrong ws archive membership')
    for rel,data in selected.items():write_at(root,'vendor/ws/'+rel,data)

def prepare(download, out, pins, supplemental):
    for archive in (WHEEL,ORT):file_checked(download/archive,TOOL_PINS[archive])
    out.mkdir(exist_ok=False)
    asset=out/'layout'
    sdk=out/'sdk'
    with zipfile.ZipFile(download/WHEEL) as z:
        for entry in SYS:
            out_slot='voice/native/'+PurePosixPath(entry).name
            pin=pins.get(out_slot,TOOL_PINS.get(entry))
            if not pin:raise ValueError('No SDK member pin')
            data=zip_slot(z,'sherpa_onnx/'+entry,25*1024*1024)
            write_at(sdk/'sherpa',entry,data,pin)
            if entry.endswith('.dll'):write_at(asset,out_slot,data,pin)
    with zipfile.ZipFile(download/ORT) as z:
        prefix=ORT.removesuffix('.zip')+'/'
        entries=[n for n in z.namelist() if n.startswith(prefix+'include/') and n.endswith('.h')]
        if not any(n.endswith('/onnxruntime_c_api.h') for n in entries):raise ValueError('Missing ORT API header')
        for name in entries+[prefix+'lib/onnxruntime.lib']:
            write_at(sdk/'ort',name.removeprefix(prefix),zip_slot(z,name,10*1024*1024))
    for row in supplemental['kws']['files']:
        n=row['original']; slot=row['slot']
        write_at(asset,slot,checked_contents(download/n,row['bytes'],pins[slot]))
    for n,slot in [('kws-LICENSE','voice/kws-wenetspeech/LICENSE'),('silero_vad.onnx','voice/silero_vad.onnx')]:
        write_at(asset,slot,checked_contents(download/n,2204103,TOOL_PINS[slot]))
    for n, size in (('reference.wav',234284),('reference.txt',75),('profile.json',107)):
        slot='voice/studio/'+n
        write_at(asset,slot,checked_contents(download/n,size,pins[slot]))
    extract_ws(download/WS,asset,pins)
    print('PASS: external SDK and runtime-input layout prepared without reading any previous installation')

def main():
    from importlib.util import spec_from_file_location, module_from_spec
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('downloads',type=Path);p.add_argument('new_vendor_dir',type=Path)
    g=p.parse_args()
    base=Path(__file__).resolve().parent
    manifest=json.loads((base/'win-source-input-pins.json').read_text(encoding='utf8'))
    spec=spec_from_file_location('win_offline_assembly',base/'assemble-win-offline.py')
    m=module_from_spec(spec);spec.loader.exec_module(m)
    prepare(g.downloads.resolve(),g.new_vendor_dir.resolve(),m.PIN,manifest)
if __name__=='__main__':main()
