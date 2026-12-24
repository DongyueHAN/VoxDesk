#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-only
"""Synthetic cache/assembly primitives: no downloaded files, installed plugin, or programs."""
import hashlib, importlib.util, io, tarfile, tempfile, unittest
from pathlib import Path
TOOLS=Path(__file__).resolve().parent
def load(name,file):
    s=importlib.util.spec_from_file_location(name,TOOLS/file)
    m=importlib.util.module_from_spec(s)
    s.loader.exec_module(m)
    return m
prep=load('prepare_inputs','prepare-win-inputs.py')
build=load('portable_build','build-win-offline.py')
assemble=load('win_offline_assembly','assemble-win-offline.py')

def pack(path,items):
    with tarfile.open(path,'w:gz') as a:
        for name,data in items:
            i=tarfile.TarInfo(name);i.size=len(data)
            a.addfile(i,io.BytesIO(data))
def h(b):return hashlib.sha256(b).hexdigest()
class TestOfflineInputs(unittest.TestCase):
    def test_ws_exact_content(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d); bundle=root/'source.tgz'; blob=b'export const hello = 1;'
            pack(bundle,[('package/index.js',blob),('package/extra.txt',b'not selected')])
            prep.extract_ws(bundle,root/'out',{'vendor/ws/index.js':h(blob)})
            self.assertEqual((root/'out/vendor/ws/index.js').read_bytes(),blob)
            self.assertFalse((root/'out/vendor/ws/extra.txt').exists())
    def test_ws_wrong_digest_does_not_write(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);bundle=root/'source.tgz'
            pack(bundle,[('package/index.js',b'different ordinary content')])
            with self.assertRaises(ValueError):
                prep.extract_ws(bundle,root/'out',{'vendor/ws/index.js':h(b'wanted')})
            self.assertFalse((root/'out').exists())
    def test_offline_crate_digest_and_checkout(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d); arch=root/'demo-1.0.0.crate'; lock=root/'Cargo.lock'
            data=b'pub fn sample() {}'
            pack(arch,[('demo-1.0.0/src/lib.rs',data)])
            lock.write_text('[[package]]\nname = "demo"\nversion = "1.0.0"\nsource = "registry+https://github.com/rust-lang/crates.io-index"\nchecksum = "'+h(arch.read_bytes())+'"\n',encoding='utf8')
            self.assertEqual(build.cargo_vendor(lock,root,root/'vendor'),1)
            self.assertEqual((root/'vendor/demo-1.0.0/src/lib.rs').read_bytes(),data)
    def test_product_default_wake_bytes(self):
        tokens=''.join(f'{token} {i}\n' for i, token in enumerate('n ǐ h ǎo d à f éi y ú'.split()))
        self.assertEqual(assemble.wake_keyword_bytes(tokens),'n ǐ h ǎo d à f éi y ú @小紫小紫\n'.encode())
        with self.assertRaises(ValueError):assemble.wake_keyword_bytes('x 0\n')
    def test_unverified_dependency_is_rejected(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);blob=root/'x'
            blob.write_bytes(b'input')
            with self.assertRaises(ValueError):
                prep.file_checked(blob,h(b'other'))
if __name__=='__main__':unittest.main()
