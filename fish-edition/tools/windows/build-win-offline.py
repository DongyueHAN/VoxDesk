#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-only
"""Build the Windows reviewed source in a new directory; no network, no installation."""
import argparse, hashlib, json, os, re, subprocess, sys, tarfile, tomllib
from pathlib import Path, PurePosixPath

BASE=Path(__file__).resolve().parent
SRC=BASE.parent.parent
NATIVE=SRC/'platforms/windows/native'
TARGET='x86_64-pc-windows-msvc'

def checksum_file(path):
    if not path.is_file() or path.is_symlink():raise ValueError('Missing or invalid file: '+path.name)
    with path.open('rb') as f:return hashlib.file_digest(f,'sha256').hexdigest()

def set_new(root,relative,data):
    n=PurePosixPath(relative)
    if n.is_absolute() or '..' in n.parts or '\\' in relative:raise ValueError('Invalid path')
    p=root.joinpath(*n.parts)
    p.parent.mkdir(parents=True,exist_ok=True)
    with p.open('xb') as f:f.write(data)

def cargo_vendor(lock,crate_cache,vendor_dir):
    package_list=tomllib.loads(lock.read_text(encoding='utf8'))['package']
    count=0
    for pkg in package_list:
        if 'source' not in pkg:continue
        if pkg['source']!='registry+https://github.com/rust-lang/crates.io-index':
            raise ValueError('Build only accepts registry dependencies listed in Cargo.lock')
        package=pkg['name']+'-'+pkg['version']
        if re.fullmatch(r'[a-zA-Z0-9._-]+',package) is None:raise ValueError('Invalid crate name')
        archive=crate_cache/(package+'.crate')
        if checksum_file(archive)!=pkg['checksum']:raise ValueError('Crate digest mismatch: '+package)
        entries={}
        with tarfile.open(archive,'r|gz') as tar:
            for m in tar:
                if m.isdir():continue
                name=PurePosixPath(m.name).as_posix()
                if not m.isfile() or not name.startswith(package+'/'):raise ValueError('Unexpected crate member')
                rel=name.removeprefix(package+'/')
                if rel in entries or rel=='.cargo-checksum.json':raise ValueError('Duplicate/unexpected crate input')
                with tar.extractfile(m) as f: data=f.read()
                set_new(vendor_dir,name,data)
                entries[rel]=hashlib.sha256(data).hexdigest()
        set_new(vendor_dir,package+'/.cargo-checksum.json',json.dumps({'package':pkg['checksum'],'files':entries},sort_keys=True).encode())
        count+=1
    return count

def go(args,env=None):
    subprocess.run([str(a) for a in args],cwd=SRC,check=True,env=env)

def run(downloads,crate_cache,work,sources_only):
    work.mkdir(exist_ok=False)
    source=SRC/'platforms/windows/arch'
    stage=work/'vendor-input'
    client=work/'client-neutral.js'
    go([sys.executable,BASE/'prepare-win-inputs.py',downloads,stage])
    go(['node',BASE/'render-neutral.mjs',source,client])
    final_native=None
    if not sources_only:
        if sys.platform!='win32':raise ValueError('Native compile requires Windows x64 MSVC shell')
        rust=subprocess.check_output(['rustc','--version','--verbose'],text=True,cwd=SRC)
        cargo=subprocess.check_output(['cargo','--version'],text=True,cwd=SRC)
        if 'release: 1.100.1' not in rust or ('host: '+TARGET) not in rust or not cargo.startswith('cargo 1.100.1 '):
            raise ValueError('Run with Rust/Cargo 1.100.1-x86_64-pc-windows-msvc')
        if os.environ.get('VCToolsVersion','').rstrip('\\/')!='14.44.35207' or os.environ.get('WindowsSDKVersion','').rstrip('\\/')!='10.0.22621.0':
            raise ValueError('Expected MSVC toolset 14.44.35207 and SDK 10.0.22621.0 in the x64 developer shell')
        vendor=work/'cargo-vendor'
        count=cargo_vendor(NATIVE/'Cargo.lock',crate_cache,vendor)
        set_new(work,'cargo-config.toml',('[source.crates-io]\nreplace-with="verified-vendor"\n[source.verified-vendor]\ndirectory='+json.dumps(str(vendor))+'\n[net]\noffline=true\n').encode())
        for name in ('cargo-home','target','process-temp'):(work/name).mkdir(exist_ok=False)
        env={**os.environ,
            'CARGO_HOME':str(work/'cargo-home'),'CARGO_TARGET_DIR':str(work/'target'),
            'TEMP':str(work/'process-temp'),'TMP':str(work/'process-temp'),
            'CARGO_BUILD_JOBS':'2','CARGO_NET_OFFLINE':'true',
            'SHERPA_ROOT':str(stage/'sdk/sherpa'),'ORT_INCLUDE':str(stage/'sdk/ort/include'),
            'ORT_LIB_DIR':str(stage/'sdk/ort/lib')}
        print('Verified library crates: '+str(count),flush=True)
        go(['cargo','--config',work/'cargo-config.toml','build','--release','--locked','--offline','--bins',
            '--target',TARGET,'--manifest-path',NATIVE/'Cargo.toml'],env)
        final_native=work/'target'/TARGET/'release'
    out=work/'assembly'
    cmd=[sys.executable,BASE/'assemble-win-offline.py','--sources',SRC,'--renderer',client,'--archives',downloads,
         '--vendor-layout',stage/'layout','--out',out]
    if final_native:cmd += ['--native-out',final_native]
    go(cmd)
    go(['node',BASE/'verify-win-layout.mjs',out/'plugin'])

def cli():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--downloads',type=Path,required=True);p.add_argument('--crate-cache',type=Path)
    p.add_argument('--new-work',type=Path,required=True);p.add_argument('--sources-only',action='store_true')
    a=p.parse_args()
    if not a.sources_only and a.crate_cache is None:p.error('offline native compilation needs --crate-cache')
    w=a.new_work.resolve()
    if w.is_relative_to(SRC):p.error('work directory must be outside the source tree')
    run(a.downloads.resolve(),a.crate_cache.resolve() if a.crate_cache else None,w,a.sources_only)
if __name__=='__main__':cli()
