// Build only the native ABI bridge. Keep headers and import libraries outside Git.
use std::{env, path::PathBuf, process::Command};

fn dir(name: &str) -> PathBuf {
    let path = env::var_os(name).unwrap_or_else(|| panic!("set {name}"));
    let path = env::current_dir().unwrap().join(path);
    assert!(path.is_dir(), "provide a directory in {name}");
    path
}

fn tracked(file: PathBuf) -> PathBuf {
    assert!(file.is_file(), "missing {}", file.display());
    println!("cargo:rerun-if-changed={}", file.display());
    file
}

fn main() {
    assert_eq!(env::var("TARGET").unwrap(), "x86_64-pc-windows-msvc");
    for name in ["SHERPA_ROOT", "ORT_INCLUDE", "ORT_LIB_DIR", "XIAOZI_CC"] {
        println!("cargo:rerun-if-env-changed={name}");
    }
    println!("cargo:rerun-if-changed=bridge.c");
    let sdk = dir("SHERPA_ROOT");
    tracked(sdk.join("include/sherpa-onnx/c-api/c-api.h"));
    let sherpa = tracked(sdk.join("lib/sherpa-onnx-c-api.lib"));
    let obj = PathBuf::from(env::var_os("OUT_DIR").unwrap()).join("bridge.obj");
    let mut cl = Command::new(env::var_os("XIAOZI_CC").unwrap_or_else(|| "cl.exe".into()));
    cl.args([
        "/nologo", "/TC", "/std:c11", "/utf-8", "/O2", "/MD", "/W3", "/WX",
        "/DSHERPA_ONNX_BUILD_SHARED_LIBS", "/c", "bridge.c", "/I",
    ])
    .arg(sdk.join("include"))
    .arg(format!("/Fo{}", obj.display()));
    if env::var_os("CARGO_FEATURE_EARS").is_some() {
        let inc = dir("ORT_INCLUDE");
        tracked(inc.join("onnxruntime_c_api.h"));
        let ort = tracked(dir("ORT_LIB_DIR").join("onnxruntime.lib"));
        cl.args(["/DXZ_EARS", "/I"]).arg(inc);
        println!("cargo:rustc-link-arg={}", ort.display());
    }
    let status = cl.status().expect("run in an x64 MSVC developer shell");
    assert!(status.success(), "cl.exe failed while compiling bridge.c");
    println!("cargo:rustc-link-arg={}", obj.display());
    println!("cargo:rustc-link-arg={}", sherpa.display());
}
